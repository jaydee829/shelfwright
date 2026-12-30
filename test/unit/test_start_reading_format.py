"""Start reading through the Librarian takes a format only when the reader named it (GH #429).

`update_reading_status` (reading) over the counting manager of test_edition_fill.py, inside a chat
turn whose reader message is set as `chat/turn.py` sets it. Every case asserts all that a start
writes: the entry saved and started, the edition looked up or created, the fill queued, and no
history.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.db.models import Edition, Work
from agentic_librarian.enrichment import edition_fill
from agentic_librarian.mcp import server
from test.unit.test_edition_fill import (
    AUTHOR,
    ENTRY_ID,
    ME,
    TITLE,
    WORK_ID,
    _CountingManager,
    _edition_lookup,
    _task,
    _Timeline,
)

MARKED = "Marked '{title}' as reading ({fmt}). It is under Reading now on the To Read list."


class _Start:
    """What one start wrote: the To Read calls, the edition lookups, the queued fills, the history."""

    def __init__(self, monkeypatch, *, entry=None, stored_title: str = TITLE) -> None:
        self.timeline = _Timeline()
        self.to_read = MagicMock()
        self.to_read.active_entry.return_value = entry
        self.to_read.save.return_value = (SimpleNamespace(id=ENTRY_ID, state="saved", format=None), True)
        pitches = MagicMock()
        pitches.latest_pitch.return_value = None
        monkeypatch.setattr(server, "toread", self.to_read)
        monkeypatch.setattr(server, "pitches", pitches)
        monkeypatch.setattr(server.two_phase, "find_existing_work", lambda session, title, author: WORK_ID)

        def configure(session):
            session.get.return_value = Work(id=WORK_ID, title=stored_title)

        monkeypatch.setattr(server, "db_manager", _CountingManager(self.timeline, configure))
        self.history: list[dict] = []
        monkeypatch.setattr(server.two_phase, "add_read_event", self._log_read)
        self.queued = self.timeline.queued

        def _enqueue(work_id, fmt, user_id=None, schedule_time=None):
            self.timeline.events.append("queue")
            self.queued.append(
                {"work_id": work_id, "fmt": fmt, "user_id": user_id, "open_sessions": self.timeline.open_sessions}
            )
            return True

        monkeypatch.setattr(edition_fill, "enqueue_edition_completion", _enqueue)
        self.lookups = _edition_lookup(monkeypatch, edition_fill, created=True)
        # The stored conversation (earlier messages, the Librarian's own text) is never read for a format.
        monkeypatch.setattr(server, "_reader_texts", self._no_conversation)

    def _log_read(self, work_id, **kwargs):
        self.history.append({"work_id": work_id, **kwargs})
        return {"already_logged": False, "read_number": 1, "title": TITLE}

    @staticmethod
    def _no_conversation(*args, **kwargs):
        raise AssertionError("the stored conversation was read for a format")

    def assert_nothing_written(self) -> None:
        self.to_read.save.assert_not_called()
        self.to_read.start.assert_not_called()
        assert self.lookups == []
        assert self.queued == []
        assert self.history == []

    def assert_started(self, fmt: str) -> None:
        """One start, by the last call: an earlier call that asked wrote nothing and only committed its read."""
        session = self.timeline.sessions[-1]
        started = self.to_read.start.call_args
        assert self.to_read.start.call_count == 1
        assert started.args == (session,)
        assert started.kwargs == {"user_id": ME, "entry_id": ENTRY_ID, "fmt": fmt}
        assert self.lookups == [(session, Edition, {"work_id": WORK_ID, "format": fmt})]
        assert self.timeline.events == ["commit"] * (len(self.timeline.sessions) - 1) + ["commit", "queue"]
        assert self.queued == [_task(fmt)]
        assert self.history == []


def _start(fmt: str | None, title: str = TITLE) -> str:
    return server.update_reading_status(title, AUTHOR, "reading", format=fmt)


def _said(message: str | None):
    return as_turn(uuid4(), uuid4(), reader_message=message)


def test_a_format_the_reader_never_named_is_not_written_and_the_tool_asks(monkeypatch):
    """The eval's case (`dislikes-no-romance-holds-and-no-save`, step 3)."""
    start = _Start(monkeypatch)

    with _said("I'll start with the first one"):
        reply = _start("ebook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_after_the_question_the_readers_answer_lets_the_start_through(monkeypatch):
    start = _Start(monkeypatch)
    with _said("I'll start with the first one"):
        assert _start("ebook") == server.ASK_FORMAT_REPLY

    with _said("the audiobook"):
        reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.to_read.save.assert_called_once()
    assert start.to_read.save.call_args.kwargs == {
        "user_id": ME,
        "work_id": WORK_ID,
        "source": "chat",
        "suggestion_id": None,
    }
    start.assert_started("audiobook")


def test_a_format_named_in_the_same_message_is_written(monkeypatch):
    start = _Start(monkeypatch)

    with _said("I'm starting the Kindle version"):
        reply = _start("ebook")

    assert reply == MARKED.format(title=TITLE, fmt="ebook")
    start.assert_started("ebook")


def test_a_format_the_reader_did_not_name_gives_way_to_the_one_on_the_entry(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))

    with _said("I'll start it tonight"):
        reply = _start("ebook")

    assert reply == MARKED.format(title=TITLE, fmt="hardcover")
    start.to_read.save.assert_not_called()  # already on the list
    start.assert_started("hardcover")


def test_a_format_other_than_the_one_the_reader_named_is_refused_and_the_tool_asks(monkeypatch):
    """The reader's words and the call disagree; the tool cannot tell which one is meant."""
    start = _Start(monkeypatch)

    with _said("I'll start the paperback"):
        reply = _start("audiobook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_a_disputed_format_asks_even_when_the_entry_has_one(monkeypatch):
    """The entry's format is used only when the reader named none: here they named one, and not the model's."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))

    with _said("I'll start the paperback"):
        reply = _start("audiobook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_the_format_the_reader_named_wins_over_the_one_on_the_entry(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))

    with _said("Starting it as an audiobook this time"):
        reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started("audiobook")


@pytest.mark.parametrize(
    "message",
    [
        "Not the audiobook, I'll start it though",
        "I don't have the ebook but I'll start it",
        "I'll start the print copy",
        "I've got a physical copy, starting now",
        "I have the paperback and the audiobook",
    ],
)
def test_a_negated_or_two_format_message_asks(monkeypatch, message):
    start = _Start(monkeypatch)

    with _said(message):
        reply = _start("audiobook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_earlier_messages_of_the_conversation_do_not_name_the_format(monkeypatch):
    """Only the message the reader just sent counts. "I mostly listen to audiobooks" three messages ago, the
    Librarian's own "the audiobook is great", and anyone else's words are in the stored conversation, which
    this tool never reads (`_reader_texts` raises in this harness)."""
    start = _Start(monkeypatch)

    with _said("Great, I'll start it"):
        reply = _start("audiobook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_a_turn_without_a_reader_message_asks(monkeypatch):
    start = _Start(monkeypatch)

    with _said(None):
        reply = _start("audiobook")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_a_format_word_in_the_title_the_reader_typed_does_not_name_the_format(monkeypatch):
    start = _Start(monkeypatch, stored_title="The Audiobook Killer")

    with _said("I'll start The Audiobook Killer"):
        reply = _start("audiobook", title="The Audiobook Killer")

    assert reply == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


def test_outside_a_chat_turn_the_format_passed_is_taken_as_today(monkeypatch):
    """The CLI, scripts and the one-shot pipeline run no turn and hold no reader message to read: the format the
    caller passes is written, as before GH #429. The web chat and the eval always run inside one."""
    start = _Start(monkeypatch)

    reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started("audiobook")


def test_a_book_already_being_read_is_still_said_so_when_the_format_is_disputed(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook"))

    with _said("I'll start the paperback"):
        reply = _start("audiobook")

    assert reply == f"'{TITLE}' is already marked as reading."
    start.assert_nothing_written()


def test_a_finished_read_takes_the_format_passed_as_before(monkeypatch):
    """Status 'read' is out of GH #429's scope: the format passed is logged, named or not."""
    start = _Start(monkeypatch)

    with as_turn(uuid4(), uuid4(), reader_message="I finished it last week", today=date(2026, 12, 30)):
        reply = server.update_reading_status(TITLE, AUTHOR, "read", date_completed="2026-12-23", format="audiobook")

    assert reply == f"Successfully updated status for '{TITLE}' to read."
    (read,) = start.history
    assert (read["work_id"], read["fmt"], read["completed"]) == (WORK_ID, "audiobook", date(2026, 12, 23))
    start.to_read.start.assert_not_called()
    assert start.lookups == []
    assert start.queued == []
