"""The per-turn context (GH #163) must reach a tool body the same way the user id does:
through make_async_tool's asyncio.to_thread, which copies the calling context."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
from datetime import date, timedelta
from uuid import uuid4

from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import FoundBook, as_turn, get_turn


def test_get_turn_outside_a_turn_is_none_and_never_raises():
    assert get_turn() == (None, None)


def test_as_turn_sets_and_restores():
    conversation, turn = uuid4(), uuid4()
    with as_turn(conversation, turn):
        assert get_turn() == (conversation, turn)
        inner = uuid4()
        with as_turn(conversation, inner):
            assert get_turn() == (conversation, inner)
        assert get_turn() == (conversation, turn)
    assert get_turn() == (None, None)


def test_as_turn_restores_after_an_exception():
    try:
        with as_turn(uuid4(), uuid4()):
            raise ValueError("boom")
    except ValueError:
        pass
    assert get_turn() == (None, None)


def test_a_thread_started_in_a_turn_learns_that_it_is_over_however_it_ends():
    """A reader closes the page: the turn's task ends, and a tool's thread has to find out by itself."""
    threads = []
    for ending in (None, RuntimeError("failed"), asyncio.CancelledError()):
        with contextlib.suppress(RuntimeError, asyncio.CancelledError), as_turn(uuid4(), uuid4()):
            threads.append(contextvars.copy_context())
            assert threads[-1].run(turn_context.is_turn_over) is False
            if ending is not None:
                raise ending
    assert [thread.run(turn_context.is_turn_over) for thread in threads] == [True, True, True]
    assert turn_context.turn_over() is None and turn_context.is_turn_over() is False


def test_the_date_of_a_turn_stays_its_own_and_outside_one_it_is_the_clocks(monkeypatch):
    """A turn that runs past midnight tells every agent one date; the command line has no turn, and
    a process that lives for days must not go on telling the day it started."""

    class Clock(date):
        now = date(2026, 12, 31)

        @classmethod
        def today(cls):
            return cls.now

    monkeypatch.setattr(turn_context, "date", Clock)
    with as_turn(uuid4(), uuid4(), today=turn_context.get_today()):
        Clock.now += timedelta(days=1)
        assert turn_context.get_today() == date(2026, 12, 31)
        with as_turn(uuid4(), uuid4()):
            assert turn_context.get_today() == date(2027, 1, 1)
        assert turn_context.get_today() == date(2026, 12, 31)
    assert turn_context.get_today() == date(2027, 1, 1)
    Clock.now += timedelta(days=1)
    assert turn_context.get_today() == date(2027, 1, 2)


def test_turn_context_reaches_to_thread():
    conversation, turn = uuid4(), uuid4()
    tool = make_async_tool(turn_context.get_turn)

    async def _inside():
        with as_turn(conversation, turn):
            return await tool()

    assert asyncio.run(_inside()) == (conversation, turn)
    assert asyncio.run(tool()) == (None, None)


def test_concurrent_turns_do_not_see_each_other():
    """Two chat turns on one event loop: each task's tools see only its own turn."""
    tool = make_async_tool(turn_context.get_turn)
    turns = [(uuid4(), uuid4()) for _ in range(5)]

    async def _one(conversation, turn):
        with as_turn(conversation, turn):
            await asyncio.sleep(0)
            return await tool()

    async def _all():
        return await asyncio.gather(*(_one(c, t) for c, t in turns))

    assert asyncio.run(_all()) == turns


# GH #282: the reader's own text of the running turn, for the reader_asked check. It is not
# stored until after the reply, so the tools cannot read it from the transcript.


def test_reader_message_outside_a_turn_is_none():
    assert turn_context.get_reader_message() is None


def test_as_turn_carries_the_readers_message_and_restores_it():
    with as_turn(uuid4(), uuid4(), reader_message="Tell me about Brass Meridian again"):
        assert turn_context.get_reader_message() == "Tell me about Brass Meridian again"
        with as_turn(uuid4(), uuid4()):
            assert turn_context.get_reader_message() is None
        assert turn_context.get_reader_message() == "Tell me about Brass Meridian again"
    assert turn_context.get_reader_message() is None


def test_reader_message_reaches_to_thread():
    tool = make_async_tool(turn_context.get_reader_message)

    async def _inside():
        with as_turn(uuid4(), uuid4(), reader_message="the one with the clockwork city"):
            return await tool()

    assert asyncio.run(_inside()) == "the one with the clockwork city"


def test_in_turn_is_true_only_inside_a_turn_and_reaches_to_thread():
    """GH #429: a start in a turn takes a format only from the reader's message; outside one there is none."""
    tool = make_async_tool(turn_context.in_turn)

    async def _inside():
        with as_turn(None, None):
            return await tool()

    assert turn_context.in_turn() is False
    assert asyncio.run(_inside()) is True
    assert turn_context.in_turn() is False


# GH #293: the rows a turn re-pitched stay under the reply that shows them until this turn's
# own reply is stored. The turn keeps the moves it owes; nothing else knows them.


def test_pending_moves_outside_a_turn_is_none():
    assert turn_context.pending_moves() is None


def test_each_turn_has_its_own_pending_moves_and_they_end_with_it():
    with as_turn(uuid4(), uuid4()):
        outer = turn_context.pending_moves()
        assert outer == {}
        outer[uuid4()] = 0
        with as_turn(uuid4(), uuid4()):
            assert turn_context.pending_moves() == {}
        assert turn_context.pending_moves() is outer
    assert turn_context.pending_moves() is None


def test_a_move_noted_inside_a_tool_thread_is_the_turns_own():
    """A tool runs in asyncio.to_thread, which copies the context. The copy must hold the
    turn's own dict, not a copy of it: a move the turn cannot see is never made."""
    pitch_id = uuid4()

    def _tool() -> None:
        turn_context.pending_moves()[pitch_id] = 3

    async def _inside():
        with as_turn(uuid4(), uuid4()):
            await make_async_tool(_tool)()
            return dict(turn_context.pending_moves())

    assert asyncio.run(_inside()) == {pitch_id: 3}


def test_concurrent_turns_keep_their_own_pending_moves():
    tool = make_async_tool(lambda pitch_id: turn_context.pending_moves().__setitem__(pitch_id, 0))
    pitch_ids = [uuid4() for _ in range(5)]

    async def _one(pitch_id):
        with as_turn(uuid4(), uuid4()):
            await asyncio.sleep(0)
            await tool(pitch_id)
            return dict(turn_context.pending_moves())

    async def _all():
        return await asyncio.gather(*(_one(p) for p in pitch_ids))

    assert asyncio.run(_all()) == [{p: 0} for p in pitch_ids]


# GH #182: the books the turn's searches found, so that one of them can be opened by its title.


def _book(title: str) -> FoundBook:
    return FoundBook(work_id=str(uuid4()), title=title, authors=("Someone",))


def test_found_books_outside_a_turn_is_none():
    assert turn_context.found_books() is None


def test_each_turn_has_its_own_found_books_and_they_end_with_it():
    book = _book("The Return")
    with as_turn(uuid4(), uuid4()):
        outer = turn_context.found_books()
        assert outer == []
        outer.append(book)
        with as_turn(uuid4(), uuid4()):
            assert turn_context.found_books() == []
        assert turn_context.found_books() is outer
        assert outer == [book]
    assert turn_context.found_books() is None
    with as_turn(uuid4(), uuid4()):
        assert turn_context.found_books() == []


def test_found_books_end_with_a_turn_that_fails():
    try:
        with as_turn(uuid4(), uuid4()):
            turn_context.found_books().append(_book("The Return"))
            raise ValueError("boom")
    except ValueError:
        pass
    assert turn_context.found_books() is None


def test_a_book_noted_in_one_tool_thread_is_seen_by_a_later_one_and_by_another_task():
    """The Librarian's search runs in one thread, the Critic's look-up in another, inside a
    nested run with a context of its own: both must hold the turn's own list."""
    book = _book("The Return")
    note = make_async_tool(lambda: turn_context.found_books().append(book))
    read = make_async_tool(lambda: list(turn_context.found_books()))

    async def _inside():
        with as_turn(uuid4(), uuid4()):
            await asyncio.create_task(note())
            return await asyncio.create_task(read())

    assert asyncio.run(_inside()) == [book]


def test_concurrent_turns_keep_their_own_found_books():
    books = [_book(f"Book {n}") for n in range(5)]
    note = make_async_tool(lambda book: turn_context.found_books().append(book))
    all_noted = asyncio.Barrier(len(books))

    async def _one(book):
        with as_turn(uuid4(), uuid4()):
            await note(book)
            await all_noted.wait()  # every turn has written before any of them reads
            return await make_async_tool(lambda: list(turn_context.found_books()))()

    async def _all():
        return await asyncio.gather(*(_one(book) for book in books))

    assert asyncio.run(_all()) == [[book] for book in books]
