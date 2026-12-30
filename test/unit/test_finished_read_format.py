"""A finished read through the Librarian: a format the reader said nothing about is set aside, at most once per
book in a conversation (GH #429, the two neighbours of the start).

`update_reading_status` (read) and `add_book_to_history` take the same rule as a start
(`test_start_reading_format.py`): inside a chat turn whose reader message names no format, a format the model
passed (or `add_book_to_history`'s default "ebook") is not logged on the first call; the reader is asked once and
the next turn's call is taken. Every case asserts what a read writes (the read event, and with it the To Read
entry finished, the pick resolved and the edition made: all inside `add_read_event`, which writes either all or
nothing), what the tool replies, and what is remembered for the conversation.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.mcp import server
from agentic_librarian.toread import format_asks
from test.unit.test_edition_fill import AUTHOR, ENTRY_ID, ME, TITLE, WORK_ID
from test.unit.test_start_reading_format import MARKED, _Start

FINISHED = f"Successfully updated status for '{TITLE}' to read."
ASSUMED = " (completion date assumed today — ask the user when they read it if it matters)"
TODAY = date(2026, 12, 30)
DONE_ON = "2026-12-23"
NO_FORMAT_YET = f"Error: nothing was logged for '{TITLE}'. {server.ASK_FORMAT_REPLY}"


@pytest.fixture(autouse=True)
def _no_asks_remembered():
    format_asks.clear()
    yield
    format_asks.clear()


def _said(message: str | None, conversation: UUID | None = None):
    return as_turn(conversation or uuid4(), uuid4(), reader_message=message, today=TODAY)


def _finish(fmt: str | None, *, date_completed: str | None = DONE_ON) -> str:
    return server.update_reading_status(TITLE, AUTHOR, "read", date_completed=date_completed, format=fmt)


def _logged(start: _Start, *reads: tuple[str, date]) -> None:
    """Exactly these reads were logged, and nothing was started."""
    assert [(read["work_id"], read["fmt"], read["completed"]) for read in start.history] == [
        (WORK_ID, fmt, done) for fmt, done in reads
    ]
    start.to_read.save.assert_not_called()
    start.to_read.start.assert_not_called()


def _asked_about(conversation: UUID) -> bool:
    """Whether an ask for the book is remembered for the conversation (seen from a later turn)."""
    return format_asks.asked_before(user_id=ME, conversation_id=conversation, turn_id=uuid4(), work_id=WORK_ID)


# --- update_reading_status (read) ------------------------------------------------------------------


def test_a_finished_read_in_a_format_the_reader_said_nothing_about_is_not_logged_and_is_asked(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        reply = _finish("audiobook")

    assert reply == server.SET_ASIDE_READ_FORMAT_REPLY
    assert "do not offer a guess" in reply
    start.assert_nothing_written()
    assert _asked_about(conversation)


@pytest.mark.parametrize("answer", ["the audiobook", "yes", "Hörbuch", "the one you said"])
def test_after_one_ask_the_finished_read_is_logged_in_the_format_passed(monkeypatch, answer):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I finished it last week", conversation):
        assert _finish("ebook") == server.SET_ASIDE_READ_FORMAT_REPLY

    with _said(answer, conversation):
        reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", date(2026, 12, 23)))
    assert not _asked_about(conversation)  # forgotten once logged


def test_a_retry_of_a_finished_read_in_the_same_turn_is_not_an_answer(monkeypatch):
    start = _Start(monkeypatch)

    with _said("Done with it!"):
        assert _finish("ebook") == server.SET_ASIDE_READ_FORMAT_REPLY
        assert _finish("ebook") == server.SET_ASIDE_READ_FORMAT_REPLY

    start.assert_nothing_written()


@pytest.mark.parametrize(
    "message",
    [
        "I finished the audiobook last week",
        "Done! Listened to it on my commute",
        "finished it, not on Kindle this time",
    ],
)
def test_a_message_that_speaks_of_a_format_lets_the_models_reading_of_a_finished_read_stand(monkeypatch, message):
    """The newly named format wins over an older one on the reader's list entry, as today."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook"))

    with _said(message):
        reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", date(2026, 12, 23)))


def test_a_finished_read_whose_format_equals_the_entrys_is_logged_at_once(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="audiobook"))

    with _said("I finished it last week"):
        reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", date(2026, 12, 23)))


def test_an_entry_format_other_than_the_one_passed_asks_once_then_takes_the_answer(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="hardcover"))
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        assert _finish("ebook") == server.SET_ASIDE_READ_FORMAT_REPLY
    start.assert_nothing_written()

    with _said("yes", conversation):
        reply = _finish("ebook")

    assert reply == FINISHED
    _logged(start, ("ebook", date(2026, 12, 23)))


def test_the_works_one_edition_equal_to_the_format_passed_is_logged_at_once(monkeypatch):
    start = _Start(monkeypatch, editions=("paperback",))

    with _said("I finished it last week"):
        reply = _finish("paperback")

    assert reply == FINISHED
    _logged(start, ("paperback", date(2026, 12, 23)))


def test_the_works_one_edition_in_another_format_asks(monkeypatch):
    start = _Start(monkeypatch, editions=("paperback",))

    with _said("I finished it last week"):
        reply = _finish("ebook")

    assert reply == server.SET_ASIDE_READ_FORMAT_REPLY
    start.assert_nothing_written()


@pytest.mark.parametrize(
    ("entry", "editions", "fmt"),
    [
        (SimpleNamespace(id=ENTRY_ID, state="reading", format="hardcover"), (), "hardcover"),
        (None, ("paperback",), "paperback"),
    ],
)
def test_with_no_format_passed_a_known_format_is_logged_as_today(monkeypatch, entry, editions, fmt):
    start = _Start(monkeypatch, entry=entry, editions=editions)
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        reply = _finish(None)

    assert reply == FINISHED
    _logged(start, (fmt, date(2026, 12, 23)))
    assert not _asked_about(conversation)


def test_with_no_format_known_the_question_counts_as_the_one_ask(monkeypatch):
    """Today's question (GH #81) stays; the format passed in the next turn is taken without a second ask."""
    start = _Start(monkeypatch, editions=("paperback", "ebook"))
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        assert _finish(None) == NO_FORMAT_YET
    start.assert_nothing_written()

    with _said("a library copy, the big one", conversation):
        reply = _finish("hardcover")

    assert reply == FINISHED
    _logged(start, ("hardcover", date(2026, 12, 23)))


def test_a_book_logged_and_finished_again_later_is_asked_again(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I finished it last week", conversation):
        assert _finish("audiobook") == server.SET_ASIDE_READ_FORMAT_REPLY
    with _said("yes", conversation):
        assert _finish("audiobook") == FINISHED

    with _said("and I read it again this month", conversation):
        reply = _finish("ebook", date_completed="2026-12-29")

    assert reply == server.SET_ASIDE_READ_FORMAT_REPLY
    _logged(start, ("audiobook", date(2026, 12, 23)))


def test_an_ask_at_the_start_of_a_book_counts_for_its_finished_read(monkeypatch):
    """One ask per book: asked when it was started, the reader then says they finished it instead."""
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I'll start it", conversation):
        assert server.update_reading_status(TITLE, AUTHOR, "reading", format="ebook") == server.SET_ASIDE_FORMAT_REPLY

    with _said("actually I already finished it", conversation):
        reply = _finish("ebook")

    assert reply == FINISHED
    _logged(start, ("ebook", date(2026, 12, 23)))


def test_the_assumed_date_note_stays_on_a_finished_read_logged_after_the_ask(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I finished it", conversation):
        assert _finish("paperback", date_completed=None) == server.SET_ASIDE_READ_FORMAT_REPLY

    with _said("paperback", conversation):
        reply = _finish("paperback", date_completed=None)

    assert reply == FINISHED + ASSUMED
    _logged(start, ("paperback", TODAY))


def test_outside_a_chat_turn_a_finished_read_takes_the_format_passed_as_today(monkeypatch):
    start = _Start(monkeypatch)

    reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", date(2026, 12, 23)))


def test_a_start_still_reads_as_before_beside_a_finished_read(monkeypatch):
    """The start's own path is untouched: a format the reader named starts the book at once."""
    start = _Start(monkeypatch)

    with _said("starting the audiobook tonight"):
        reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started((WORK_ID, "audiobook"))


# --- add_book_to_history -----------------------------------------------------------------------------


class _Add:
    """add_book_to_history's collaborators: the catalog lookup, the deep-analysis queue, the read log."""

    ANALYSING = "I'm still analyzing this book in the background"

    def __init__(self, monkeypatch, *, created: bool = False) -> None:
        self.start = _Start(monkeypatch)
        self.created = created
        self.lookups: list[tuple[str, str, str]] = []
        self.enqueued: list[str] = []

        def _enrich_fast(title, author, fmt="ebook", **kwargs):
            self.lookups.append((title, author, fmt))
            made, self.created = self.created, False  # a second lookup finds the work the first one stored
            return WORK_ID, made

        def _enqueue(work_id, user_id=None):
            self.enqueued.append(work_id)
            return True

        monkeypatch.setattr(server.two_phase, "enrich_fast", _enrich_fast)
        monkeypatch.setattr(server, "enqueue_enrichment", _enqueue)

    @property
    def history(self) -> list[dict]:
        return self.start.history


def _add(**kwargs) -> str:
    return server.add_book_to_history(TITLE, AUTHOR, date_completed=DONE_ON, **kwargs)


ADDED = f"Added '{TITLE}' to your reading history (work {WORK_ID}, read #1)."


@pytest.mark.parametrize("kwargs", [{}, {"format": "ebook"}, {"format": "audiobook"}])
def test_an_added_read_in_a_format_the_reader_said_nothing_about_is_not_logged_and_is_asked(monkeypatch, kwargs):
    """No format passed means the default "ebook": nobody named it either."""
    add = _Add(monkeypatch)
    conversation = uuid4()

    with _said("I read The Salt Cartographer last week", conversation):
        reply = _add(**kwargs)

    assert reply == server.SET_ASIDE_READ_FORMAT_REPLY
    assert add.history == []
    assert len(add.lookups) == 1  # the book is looked up (and stored if new) to know which one to ask about
    assert add.enqueued == []
    assert _asked_about(conversation)


@pytest.mark.parametrize("answer", ["audiobook", "yes", "Hörbuch"])
def test_after_one_ask_the_added_read_is_logged_in_the_format_passed(monkeypatch, answer):
    add = _Add(monkeypatch)
    conversation = uuid4()
    with _said("I read The Salt Cartographer last week", conversation):
        assert _add() == server.SET_ASIDE_READ_FORMAT_REPLY

    with _said(answer, conversation):
        reply = _add(format="audiobook")

    assert reply == ADDED
    assert [(read["work_id"], read["fmt"], read["completed"]) for read in add.history] == [
        (WORK_ID, "audiobook", date(2026, 12, 23))
    ]
    assert add.lookups[-1] == (TITLE, AUTHOR, "audiobook")
    assert not _asked_about(conversation)


def test_an_added_read_whose_message_names_a_format_is_logged_at_once(monkeypatch):
    add = _Add(monkeypatch)

    with _said("I listened to The Salt Cartographer last week"):
        reply = _add(format="audiobook")

    assert reply == ADDED
    assert [(read["fmt"], read["rating"], read["notes"]) for read in add.history] == [("audiobook", None, None)]
    assert add.lookups == [(TITLE, AUTHOR, "audiobook")]


def test_a_new_book_asked_about_still_says_it_is_being_analysed(monkeypatch):
    """The work is stored and its analysis queued on the first call; the reply that asks still tells the model,
    since the answering call finds the work already there and would not say it."""
    add = _Add(monkeypatch, created=True)
    conversation = uuid4()

    with _said("I read The Salt Cartographer last week", conversation):
        asked = _add()
    with _said("paperback", conversation):
        logged = _add(format="paperback")

    assert asked.startswith(server.SET_ASIDE_READ_FORMAT_REPLY)
    assert add.ANALYSING in asked
    assert add.enqueued == [str(WORK_ID)]
    assert logged == ADDED
    assert [read["fmt"] for read in add.history] == ["paperback"]


def test_outside_a_chat_turn_an_added_read_defaults_to_ebook_as_today(monkeypatch):
    """The CLI's `add` passes its own default; scripts may pass none."""
    add = _Add(monkeypatch)

    reply = _add()

    assert reply == ADDED
    assert [read["fmt"] for read in add.history] == ["ebook"]
    assert add.lookups == [(TITLE, AUTHOR, "ebook")]


def test_an_unknown_format_is_still_refused_before_anything(monkeypatch):
    add = _Add(monkeypatch)
    conversation = uuid4()

    with _said("I read it on vinyl", conversation):
        reply = _add(format="vinyl")

    assert reply.startswith("Error: format must be one of")
    assert (add.lookups, add.history, add.enqueued) == ([], [], [])
    assert not _asked_about(conversation)
