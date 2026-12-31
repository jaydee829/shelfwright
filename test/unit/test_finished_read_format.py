"""A finished read through the Librarian is logged at once; with no format the reader named, it has none (GH #429).

The owner's decision (30 Dec 2026, on PR #439): when a reader says in chat that they finished a book, or asks to add
a book they read, and names no format, the read is stored at once with no format. No question is asked, no format is
invented, no read is lost. The format written inside a chat turn is the one the reader's latest message names
(`format_match.mentions_format`, through `server._reader_format` as for a start), else the format on the reader's
To Read entry for the book (chosen at Start reading, which since PR #430 asks once when the reader named none), else
none. The work's single stored edition never counts: it is in most cases the ebook the chat itself catalogued the
book as. Outside a turn (the CLI, scripts) everything is as on main.

The tools are measured over the counting manager of test_edition_fill.py with `add_read_event` recorded; then
`add_read_event` itself is measured: how a read with no format is stored, that the To Read entry and the pick are
still resolved, the duplicate check with and without a format, adding the format later to the same read, and the
lock that keeps two calls from writing two rows.
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from unittest.mock import DEFAULT, MagicMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.db.models import Edition, ReadingHistory
from agentic_librarian.enrichment import edition_fill, two_phase
from agentic_librarian.mcp import server
from agentic_librarian.toread import format_asks
from test.unit.test_edition_fill import AUTHOR, ENTRY_ID, ME, TITLE, WORK_ID, _CountingManager, _Timeline
from test.unit.test_start_reading_format import MARKED, _Start

FINISHED = f"Successfully updated status for '{TITLE}' to read."
ASSUMED = " (completion date assumed today — ask the user when they read it if it matters)"
TODAY = date(2026, 12, 30)
DONE_ON = "2026-12-23"
DONE = date(2026, 12, 23)
NO_FORMAT_YET = f"Error: nothing was logged for '{TITLE}'. {server.ASK_FORMAT_REPLY}"
ALREADY = f"'{TITLE}' is already logged as completed {DONE_ON}. No new entry written."


@pytest.fixture(autouse=True)
def _no_asks_remembered():
    format_asks.clear()
    yield
    format_asks.clear()


def _said(message: str | None, conversation: UUID | None = None):
    return as_turn(conversation or uuid4(), uuid4(), reader_message=message, today=TODAY)


def _finish(fmt: str | None, *, date_completed: str | None = DONE_ON) -> str:
    return server.update_reading_status(TITLE, AUTHOR, "read", date_completed=date_completed, format=fmt)


def _logged(start: _Start, *reads: tuple[str | None, date, bool]) -> None:
    """Exactly these reads were logged (format, date, whether a format-less read of that date may be filled), and
    nothing was started, saved, looked up or queued by the tool itself."""
    assert [(r["work_id"], r["fmt"], r["completed"], r.get("fill_format", False)) for r in start.history] == [
        (WORK_ID, fmt, done, fill) for fmt, done, fill in reads
    ]
    # A read with no format is asked for explicitly (`no_format`), never by a bare None.
    assert [r.get("no_format", False) for r in start.history] == [fmt is None for fmt, _done, _fill in reads]
    start.to_read.save.assert_not_called()
    start.to_read.start.assert_not_called()
    assert start.lookups == []
    assert start.queued == []


def _asked_about(conversation: UUID) -> bool:
    """Whether an ask for the book is remembered for the conversation (seen from a later turn)."""
    return format_asks.asked_before(user_id=ME, conversation_id=conversation, turn_id=uuid4(), work_id=WORK_ID)


def _answers(start: _Start, monkeypatch, **event) -> None:
    """`add_read_event` answers with `event` (over its usual first-read answer) and still records the call."""

    def _log_read(work_id, **kwargs):
        start.history.append({"work_id": work_id, **kwargs})
        return {"already_logged": False, "read_number": 1, "title": TITLE, **event}

    monkeypatch.setattr(server.two_phase, "add_read_event", _log_read)


# --- update_reading_status (read) ------------------------------------------------------------------


@pytest.mark.parametrize("passed", [None, "audiobook", "ebook"])
def test_a_finished_read_whose_message_names_no_format_is_logged_at_once_with_none(monkeypatch, passed):
    """A format the model passed that the reader did not name is not written; nothing is asked."""
    start = _Start(monkeypatch)
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        reply = _finish(passed)

    assert reply == FINISHED + server.NO_FORMAT_NOTE
    _logged(start, (None, DONE, True))
    assert not _asked_about(conversation)


def test_the_note_says_the_read_is_logged_without_a_format_and_how_to_add_one():
    note = server.NO_FORMAT_NOTE
    # True however the format came to be left out: it says what the tool did, not why.
    assert note.startswith(" The tool did not write a format for this read: it is logged without one.")
    assert "did not name" not in note and "only when" not in note
    assert "Do not ask" in note
    assert "History page" in note
    assert "same date" in note
    for fmt in ("ebook", "audiobook", "paperback", "hardcover"):
        assert fmt in note


@pytest.mark.parametrize("passed", [None, "ebook"])
@pytest.mark.parametrize("state", ["reading", "saved"])
def test_the_entrys_format_is_logged_when_the_message_names_none(monkeypatch, passed, state):
    """The commonest flow: started as an audiobook on the To Read page, then "finished it" in chat. A format the
    model passed that the reader did not name does not beat the entry's."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state=state, format="audiobook"))
    conversation = uuid4()

    with _said("I finished it last week", conversation):
        reply = _finish(passed)

    assert reply == FINISHED
    _logged(start, ("audiobook", DONE, True))
    assert not _asked_about(conversation)


def test_a_format_the_message_names_beats_the_entrys(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="audiobook"))

    with _said("finished the paperback last week"):
        reply = _finish("paperback")

    assert reply == FINISHED
    _logged(start, ("paperback", DONE, True))


@pytest.mark.parametrize("passed", [None, "ebook"])
def test_an_entry_with_no_format_gives_none(monkeypatch, passed):
    """An imported currently-reading book, or a book only saved: the entry has no format."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format=None), editions=("ebook",))

    with _said("I finished it last week"):
        reply = _finish(passed)

    assert reply == FINISHED + server.NO_FORMAT_NOTE
    _logged(start, (None, DONE, True))


@pytest.mark.parametrize("passed", [None, "ebook"])
def test_the_works_single_edition_is_not_taken_for_the_readers(monkeypatch, passed):
    """The review's fault in the first version: the work's one stored edition (an ebook, for most books the chat
    added) was logged as the reader's format."""
    start = _Start(monkeypatch, editions=("ebook",))

    with _said("I finished it last week"):
        reply = _finish(passed)

    assert reply == FINISHED + server.NO_FORMAT_NOTE
    _logged(start, (None, DONE, True))


@pytest.mark.parametrize(
    "message",
    [
        "I finished the audiobook last week",
        "Done! Listened to it on my commute",
        "finished it, not on Kindle this time",
    ],
)
def test_a_message_that_speaks_of_a_format_lets_the_models_reading_of_a_finished_read_stand(monkeypatch, message):
    """The newly named format wins over an older one on the reader's list entry, as on main."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook"))

    with _said(message):
        reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", DONE, True))


def test_an_ask_at_the_start_of_a_book_lets_the_next_turns_format_through_for_its_finished_read(monkeypatch):
    """The start's one ask (PR #430) is answered in any wording; the read takes the answer like the start would."""
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I'll start it", conversation):
        assert server.update_reading_status(TITLE, AUTHOR, "reading", format="ebook") == server.SET_ASIDE_FORMAT_REPLY

    with _said("actually I already finished it", conversation):
        reply = _finish("ebook")

    assert reply == FINISHED
    _logged(start, ("ebook", DONE, True))


def test_a_finished_read_remembers_no_ask_so_a_later_start_of_the_book_still_asks(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I finished it last week", conversation):
        assert _finish("ebook") == FINISHED + server.NO_FORMAT_NOTE

    with _said("I'm going to read it again", conversation):
        reply = server.update_reading_status(TITLE, AUTHOR, "reading", format="ebook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.to_read.start.assert_not_called()


def test_the_assumed_date_note_stays_beside_the_no_format_note(monkeypatch):
    start = _Start(monkeypatch)

    with _said("I finished it"):
        reply = _finish(None, date_completed=None)

    assert reply == FINISHED + ASSUMED + server.NO_FORMAT_NOTE
    _logged(start, (None, TODAY, True))


@pytest.mark.parametrize("passed", [None, "paperback"])
def test_a_read_already_logged_on_that_date_is_reported_so(monkeypatch, passed):
    start = _Start(monkeypatch)
    _answers(start, monkeypatch, already_logged=True)

    with _said("I finished it last week" if passed is None else "finished the paperback last week"):
        reply = _finish(passed)

    assert reply == ALREADY
    _logged(start, (passed, DONE, True))


def test_the_format_named_later_is_added_to_the_read_logged_without_one(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said("I finished it last week", conversation):
        assert _finish(None) == FINISHED + server.NO_FORMAT_NOTE

    _answers(start, monkeypatch, already_logged=True, format_added=True)
    with _said("it was the audiobook", conversation):
        reply = _finish("audiobook")

    assert reply == server.FORMAT_ADDED_REPLY.format(title=TITLE, date=DONE_ON, fmt="audiobook")
    _logged(start, (None, DONE, True), ("audiobook", DONE, True))


def test_notes_sent_with_a_format_added_later_through_update_reading_status_are_said_not_saved(monkeypatch):
    start = _Start(monkeypatch)
    _answers(start, monkeypatch, already_logged=True, format_added=True)

    with _said("it was the audiobook"):
        reply = server.update_reading_status(
            TITLE, AUTHOR, "read", date_completed=DONE_ON, format="audiobook", notes="great narrator"
        )

    assert reply == server.FORMAT_ADDED_REPLY.format(title=TITLE, date=DONE_ON, fmt="audiobook") + (
        " The notes sent with this call were NOT saved: only the existing read's format was changed; the reader can set"
        " them on their History page."
    )


def test_outside_a_chat_turn_a_finished_read_takes_the_format_passed_as_on_main(monkeypatch):
    start = _Start(monkeypatch)

    reply = _finish("audiobook")

    assert reply == FINISHED
    _logged(start, ("audiobook", DONE, False))


@pytest.mark.parametrize(
    ("entry", "editions", "fmt"),
    [
        (SimpleNamespace(id=ENTRY_ID, state="reading", format="hardcover"), (), "hardcover"),
        (None, ("paperback",), "paperback"),
    ],
)
def test_outside_a_chat_turn_with_no_format_passed_a_known_format_is_logged_as_on_main(
    monkeypatch, entry, editions, fmt
):
    start = _Start(monkeypatch, entry=entry, editions=editions)

    reply = _finish(None)

    assert reply == FINISHED
    _logged(start, (fmt, DONE, False))


def test_outside_a_chat_turn_with_no_format_known_the_tool_asks_as_on_main(monkeypatch):
    start = _Start(monkeypatch, editions=("paperback", "ebook"))

    assert _finish(None) == NO_FORMAT_YET
    start.assert_nothing_written()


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
    def history(self) -> list[tuple]:
        assert [r["no_format"] for r in self.start.history] == [r["fmt"] is None for r in self.start.history]
        return [(r["work_id"], r["fmt"], r["completed"], r["fill_format"]) for r in self.start.history]


def _add(**kwargs) -> str:
    return server.add_book_to_history(TITLE, AUTHOR, date_completed=DONE_ON, **kwargs)


ADDED = f"Added '{TITLE}' to your reading history (work {WORK_ID}, read #1)."


@pytest.mark.parametrize("kwargs", [{}, {"format": "ebook"}, {"format": "audiobook"}, {"format": None}])
def test_an_added_read_whose_message_names_no_format_is_logged_at_once_with_none(monkeypatch, kwargs):
    """No format passed is no format; one the model passed is not the reader's either. A new book is still
    catalogued with the catalog's default first edition (ebook), never in the model's guess."""
    add = _Add(monkeypatch)
    conversation = uuid4()

    with _said("I read The Salt Cartographer last week", conversation):
        reply = _add(**kwargs)

    assert reply == ADDED + server.NO_FORMAT_NOTE
    assert add.history == [(WORK_ID, None, DONE, True)]
    assert add.lookups == [(TITLE, AUTHOR, "ebook")]
    assert add.enqueued == []
    assert not _asked_about(conversation)


def test_an_added_read_whose_message_names_a_format_is_logged_in_it(monkeypatch):
    add = _Add(monkeypatch)

    with _said("I listened to The Salt Cartographer last week"):
        reply = _add(format="audiobook", rating=4)

    assert reply == ADDED
    assert add.history == [(WORK_ID, "audiobook", DONE, True)]
    assert [(r["rating"], r["notes"]) for r in add.start.history] == [(4, None)]
    assert add.lookups == [(TITLE, AUTHOR, "audiobook")]


def test_a_new_book_added_without_a_format_still_says_it_is_being_analysed(monkeypatch):
    add = _Add(monkeypatch, created=True)

    with _said("I read The Salt Cartographer last week"):
        reply = _add()

    assert reply.startswith(ADDED)
    assert add.ANALYSING in reply
    assert reply.endswith(server.NO_FORMAT_NOTE)
    assert add.enqueued == [str(WORK_ID)]
    assert add.history == [(WORK_ID, None, DONE, True)]


def test_an_added_read_already_logged_on_that_date_is_reported_so(monkeypatch):
    add = _Add(monkeypatch)
    _answers(add.start, monkeypatch, already_logged=True)

    with _said("I read The Salt Cartographer last week"):
        reply = _add()

    assert reply == ALREADY
    assert add.history == [(WORK_ID, None, DONE, True)]


def test_the_format_named_later_is_added_through_add_book_to_history_too(monkeypatch):
    add = _Add(monkeypatch)
    _answers(add.start, monkeypatch, already_logged=True, format_added=True)

    with _said("oh, and it was the paperback"):
        reply = _add(format="paperback")

    assert reply == server.FORMAT_ADDED_REPLY.format(title=TITLE, date=DONE_ON, fmt="paperback")
    assert "NOT saved" not in reply
    assert add.history == [(WORK_ID, "paperback", DONE, True)]


@pytest.mark.parametrize(
    ("kwargs", "unsaved"),
    [
        ({"rating": 4}, "The rating sent with this call was NOT saved"),
        ({"notes": "loved it"}, "The notes sent with this call were NOT saved"),
        ({"rating": 4, "notes": "loved it"}, "The rating and notes sent with this call were NOT saved"),
    ],
)
def test_a_rating_or_notes_sent_with_a_format_added_later_are_said_not_saved(monkeypatch, kwargs, unsaved):
    """Only the format of the existing read changes; the model must not tell the reader the rest was saved."""
    add = _Add(monkeypatch)
    _answers(add.start, monkeypatch, already_logged=True, format_added=True)

    with _said("it was the paperback"):
        reply = _add(format="paperback", **kwargs)

    added = server.FORMAT_ADDED_REPLY.format(title=TITLE, date=DONE_ON, fmt="paperback")
    assert reply.startswith(added)
    pronoun = "it" if set(kwargs) == {"rating"} else "them"
    assert unsaved in reply and reply.endswith(f"the reader can set {pronoun} on their History page.")
    assert add.history == [(WORK_ID, "paperback", DONE, True)]


@pytest.mark.parametrize(
    ("entry_format", "message", "kwargs", "fmt"),
    [
        ("audiobook", "I read The Salt Cartographer last week", {}, "audiobook"),
        ("audiobook", "I read The Salt Cartographer last week", {"format": "ebook"}, "audiobook"),
        ("audiobook", "I read it in paperback last week", {"format": "paperback"}, "paperback"),
        (None, "I read The Salt Cartographer last week", {"format": "ebook"}, None),
    ],
)
def test_an_added_read_takes_the_entrys_format_in_the_same_order(monkeypatch, entry_format, message, kwargs, fmt):
    """A book on the reader's list (started on the To Read page) added to history in chat."""
    add = _Add(monkeypatch)
    add.start.to_read.active_entry.return_value = SimpleNamespace(id=ENTRY_ID, state="reading", format=entry_format)

    with _said(message):
        reply = _add(**kwargs)

    assert reply == ADDED + ("" if fmt else server.NO_FORMAT_NOTE)
    assert add.history == [(WORK_ID, fmt, DONE, True)]
    looked_up = [c.kwargs for c in add.start.to_read.active_entry.call_args_list]
    # The entry is consulted only when the message names no format.
    assert looked_up == ([] if "paperback" in message else [{"user_id": ME, "work_id": WORK_ID}])


@pytest.mark.parametrize(
    ("kwargs", "fmt"), [({}, "ebook"), ({"format": None}, "ebook"), ({"format": "audiobook"}, "audiobook")]
)
def test_outside_a_chat_turn_an_added_read_is_as_on_main(monkeypatch, kwargs, fmt):
    """The CLI's `add` passes its own default; scripts may pass none, which is "ebook" as before."""
    add = _Add(monkeypatch)

    reply = _add(**kwargs)

    assert reply == ADDED
    assert add.history == [(WORK_ID, fmt, DONE, False)]
    assert add.lookups == [(TITLE, AUTHOR, fmt)]


def test_an_unknown_format_is_still_refused_before_anything(monkeypatch):
    add = _Add(monkeypatch)

    with _said("I read it on vinyl"):
        reply = _add(format="vinyl")

    assert reply.startswith("Error: format must be one of")
    assert (add.lookups, add.history, add.enqueued) == ([], [], [])


# --- add_read_event: how a read with no format is stored ----------------------------------------------


class _Reads:
    """add_read_event over the counting manager: the reader's prior reads of the work, the edition lookup, the
    To Read entry and the pick it resolves, and the fills it queues."""

    def __init__(self, monkeypatch, *, prior_reads=(), created: bool = True, dialect: str = "sqlite") -> None:
        self.timeline = _Timeline()
        self.finished: list[dict] = []
        self.picks: list[dict] = []
        self.lookups: list[dict] = []
        self.queued: list[tuple] = []
        self.edition = SimpleNamespace(id="new-edition", format=None)
        self.order: list[str] = []  # every step that touches the database, in order

        def _touch(step):
            def _record(*args, **kwargs):
                self.order.append(step)
                return DEFAULT

            return _record

        def configure(session):
            session.get_bind.return_value.dialect.name = dialect
            session.query.return_value.join.return_value.filter.return_value.all.return_value = list(prior_reads)
            session.execute.return_value.scalar.return_value = TITLE
            session.query.side_effect = _touch("query")
            session.execute.side_effect = _touch("execute")
            session.add.side_effect = _touch("add")
            session.flush.side_effect = _touch("flush")

        def _mark_finished(session, **kwargs):
            self.order.append("entry")
            self.finished.append(kwargs)
            return True

        def _resolve_pick(session, **kwargs):
            self.order.append("pick")
            self.picks.append(kwargs)
            return True

        real_lock = two_phase.advisory_xact_lock

        def _lock(session, namespace, key):
            self.order.append("lock")
            return real_lock(session, namespace, key)

        def _get_or_create(session, model, **keys):
            assert model is Edition
            self.lookups.append(keys)
            self.edition.format = keys["format"]
            return self.edition, created

        monkeypatch.setattr(two_phase, "db_manager", _CountingManager(self.timeline, configure))
        monkeypatch.setattr(two_phase.toread, "mark_finished", _mark_finished)
        monkeypatch.setattr(two_phase, "_resolve_active_pick", _resolve_pick)
        monkeypatch.setattr(two_phase, "get_or_create", _get_or_create)
        monkeypatch.setattr(two_phase, "advisory_xact_lock", _lock)
        monkeypatch.setattr(
            edition_fill, "request", lambda work_id, fmt, user_id=None: self.queued.append((work_id, fmt))
        )

    def log(self, fmt: str | None, **kwargs) -> dict:
        return two_phase.add_read_event(WORK_ID, completed=DONE, rating=4, notes="on the ferry", fmt=fmt, **kwargs)

    @property
    def session(self) -> MagicMock:
        (session,) = self.timeline.sessions
        return session

    def added(self) -> list:
        return [call.args[0] for call in self.session.add.call_args_list]

    def assert_resolved(self) -> None:
        """The To Read entry leaves the list and the pick is resolved, on every branch."""
        assert self.finished == [{"user_id": ME, "work_id": WORK_ID}]
        assert self.picks == [{"work_id": WORK_ID, "user_id": ME}]


def _prior(fmt: str | None, on: date = DONE) -> SimpleNamespace:
    return SimpleNamespace(date_completed=on, edition=SimpleNamespace(id=f"edition-{fmt}", format=fmt))


def test_a_read_with_no_format_is_logged_on_the_works_format_less_edition_and_nothing_is_queued(monkeypatch):
    reads = _Reads(monkeypatch)

    event = reads.log(None, no_format=True)

    assert event == {
        "read_number": 1,
        "already_logged": False,
        "pick_resolved": True,
        "to_read_resolved": True,
        "title": TITLE,
    }
    assert reads.lookups == [{"work_id": WORK_ID, "format": None}]
    (read,) = reads.added()
    assert isinstance(read, ReadingHistory)
    assert (read.edition_id, read.user_id, read.date_completed, read.user_rating, read.user_notes) == (
        "new-edition",
        ME,
        DONE,
        4,
        "on the ferry",
    )
    assert reads.queued == []  # no paid edition look-up for a format nobody named
    reads.assert_resolved()
    assert reads.timeline.events == ["commit"]


@pytest.mark.parametrize("fmt", [None, "audiobook"])
@pytest.mark.parametrize("prior", [None, "ebook"])
def test_a_read_already_logged_on_that_date_is_reported_with_and_without_a_format(monkeypatch, fmt, prior):
    reads = _Reads(monkeypatch, prior_reads=[_prior(prior)])

    event = reads.log(fmt, no_format=fmt is None)

    assert event == {
        "read_number": 1,
        "already_logged": True,
        "pick_resolved": True,
        "to_read_resolved": True,
        "title": TITLE,
    }
    assert reads.lookups == []
    assert reads.added() == []
    assert reads.queued == []
    reads.assert_resolved()


@pytest.mark.parametrize("created", [True, False])
def test_the_format_named_later_moves_the_format_less_read_to_that_formats_edition(monkeypatch, created):
    old = _prior(None)
    reads = _Reads(monkeypatch, prior_reads=[old, _prior("ebook", on=date(2025, 1, 1))], created=created)

    event = reads.log("audiobook", fill_format=True)

    assert event == {
        "read_number": 2,
        "already_logged": True,
        "format_added": True,
        "pick_resolved": True,
        "to_read_resolved": True,
        "title": TITLE,
    }
    assert reads.lookups == [{"work_id": WORK_ID, "format": "audiobook"}]
    assert old.edition is reads.edition  # the same read, now on the audiobook edition
    assert reads.added() == []  # no second row
    reads.session.flush.assert_called()
    assert reads.queued == ([(WORK_ID, "audiobook")] if created else [])
    reads.assert_resolved()


@pytest.mark.parametrize(
    ("prior_reads", "kwargs"),
    [
        ([_prior(None)], {}),  # the other paths (POST /books, the import, To Read) never fill
        ([_prior("ebook")], {"fill_format": True}),  # a read with a format keeps it
        ([_prior(None), _prior("audiobook")], {"fill_format": True}),  # that format is already logged that day
    ],
)
def test_a_format_is_added_only_to_a_format_less_read_and_only_when_asked(monkeypatch, prior_reads, kwargs):
    reads = _Reads(monkeypatch, prior_reads=prior_reads)
    before = [r.edition for r in prior_reads]

    event = reads.log("audiobook", **kwargs)

    assert event["already_logged"] is True
    assert "format_added" not in event
    assert [r.edition for r in prior_reads] == before
    assert reads.lookups == []
    assert reads.added() == []
    assert reads.queued == []


def test_a_format_less_read_given_no_format_again_is_already_logged(monkeypatch):
    old = _prior(None)
    reads = _Reads(monkeypatch, prior_reads=[old])

    event = reads.log(None, no_format=True, fill_format=True)

    assert (event["already_logged"], "format_added" in event) == (True, False)
    assert old.edition.format is None
    assert reads.lookups == []


def test_reads_of_one_book_by_one_reader_are_serialised_on_postgres(monkeypatch):
    """Two calls in one turn (a model may send them in parallel) must not write two rows for one read: the check
    and the insert run under a transaction lock on (reader, work), in a lock class of its own, taken before the
    entry's row lock."""
    reads = _Reads(monkeypatch, dialect="postgresql")

    reads.log(None, no_format=True)

    first = reads.session.execute.call_args_list[0]
    sql = str(first.args[0].compile(dialect=postgresql.dialect()))
    assert sql == "SELECT pg_advisory_xact_lock(%(namespace)s, hashtext(%(key)s))"
    assert first.args[1] == {"namespace": two_phase.READ_LOCK_NAMESPACE, "key": f"{ME}:{WORK_ID}"}


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
def test_the_read_lock_is_the_first_thing_that_touches_the_database(monkeypatch, dialect):
    """The order is what keeps two parallel reads of one book from deadlocking: `mark_finished` locks the To Read row
    and the pick's update locks the suggestion row. Were the read lock taken after them, read A could hold the
    entry's row while waiting for the read lock that read B holds, and B, holding the read lock, wait for the entry's
    row: a deadlock. Taken first, the second read waits before it holds anything."""
    reads = _Reads(monkeypatch, dialect=dialect)

    reads.log(None, no_format=True)

    assert reads.order[0] == "lock"
    assert reads.order.index("entry") < reads.order.index("pick") < reads.order.index("query")
    if dialect == "postgresql":
        assert reads.order[:2] == ["lock", "execute"]  # the lock statement itself, before anything else


def test_a_bare_none_is_still_refused_before_any_session(monkeypatch):
    """GH #81's guard stands for every caller (POST /books, the To Read finish, the import, the CLI) but the chat
    tools' explicit request (`no_format=True`)."""
    from agentic_librarian.core.formats import UnknownFormatError

    reads = _Reads(monkeypatch)

    with pytest.raises(UnknownFormatError):
        reads.log(None)

    assert (reads.timeline.sessions, reads.order, reads.finished, reads.picks) == ([], [], [], [])


@pytest.mark.parametrize("fmt", ["audiobook", "ebook", "vinyl"])
def test_no_format_with_a_format_is_refused_before_any_session(monkeypatch, fmt):
    reads = _Reads(monkeypatch)

    with pytest.raises(ValueError, match="no_format=True with a format"):
        reads.log(fmt, no_format=True)

    assert (reads.timeline.sessions, reads.order, reads.queued) == ([], [], [])


def test_the_read_lock_class_is_its_own():
    """Every advisory lock class in the code is a distinct number (`db/get_or_create.py`)."""
    import re
    from pathlib import Path

    src = Path(two_phase.__file__).resolve().parents[1]
    numbers = [
        int(m)
        for path in src.rglob("*.py")
        for m in re.findall(r"^[A-Z_]*LOCK_NAMESPACE\s*=\s*(\d+)", path.read_text(encoding="utf-8"), re.MULTILINE)
    ]
    assert numbers.count(two_phase.READ_LOCK_NAMESPACE) == 1


def test_no_lock_is_taken_off_postgres(monkeypatch):
    reads = _Reads(monkeypatch)

    reads.log(None, no_format=True)

    assert all("advisory" not in str(c.args[0]) for c in reads.session.execute.call_args_list)


# --- the deep pass beside a format-less edition --------------------------------------------------------


@pytest.mark.parametrize(
    ("formats", "asked"),
    [((None,), "ebook"), ((None, "audiobook"), "audiobook"), (("paperback", None), "paperback")],
)
def test_the_deep_pass_never_asks_the_scouts_in_the_format_less_editions_format(monkeypatch, formats, asked):
    """A None format reached `format.lower()` in the scouts (the pass failed and was retried for ever), and
    persist would have written what they found into the format-less edition."""
    author = MagicMock(role="Author")
    author.author.name = AUTHOR
    work = MagicMock(id=WORK_ID, title=TITLE, contributors=[author], editions=[Edition(format=f) for f in formats])
    manager = MagicMock()
    manager.get_session.return_value.__enter__.return_value.get.return_value = work
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(two_phase, "create_deep_scout_manager", lambda: "deep-scouts")
    seen: list[str] = []
    monkeypatch.setattr(two_phase, "_run_scouts", lambda scouts, **kwargs: seen.append(kwargs["fmt"]))

    assert two_phase.enrich_deep(WORK_ID) == "empty"

    assert seen == [asked]
