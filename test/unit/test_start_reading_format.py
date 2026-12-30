"""Start reading through the Librarian: a format the reader said nothing about is set aside, at most once per
book in a conversation (GH #429).

`update_reading_status` (reading) over the counting manager of test_edition_fill.py, inside chat turns whose
reader message is set as `chat/turn.py` sets it. Every case asserts all that a start writes: the entry saved
and started, the edition looked up or created, the fill queued, and no history.
"""

from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from google.adk.tools import FunctionTool

from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.models import Edition, Work
from agentic_librarian.enrichment import edition_fill
from agentic_librarian.mcp import server
from agentic_librarian.toread import format_asks
from test.unit.test_edition_fill import (
    AUTHOR,
    ENTRY_ID,
    ME,
    TITLE,
    WORK_ID,
    _CountingManager,
    _edition_lookup,
    _Timeline,
)

MARKED = "Marked '{title}' as reading ({fmt}). It is under Reading now on the To Read list."
SECOND_TITLE, SECOND_WORK = "The Lantern Archive", uuid4()


@pytest.fixture(autouse=True)
def _no_asks_remembered():
    format_asks.clear()
    yield
    format_asks.clear()


class _Start:
    """What the starts wrote: the To Read calls, the edition lookups, the queued fills, the history."""

    def __init__(self, monkeypatch, *, entry=None, stored_title: str = TITLE) -> None:
        self.timeline = _Timeline()
        self.to_read = MagicMock()
        self.to_read.active_entry.return_value = entry
        self.to_read.save.return_value = (SimpleNamespace(id=ENTRY_ID, state="saved", format=None), True)
        pitches = MagicMock()
        pitches.latest_pitch.return_value = None
        monkeypatch.setattr(server, "toread", self.to_read)
        monkeypatch.setattr(server, "pitches", pitches)
        works = {SECOND_TITLE: SECOND_WORK}
        titles = {WORK_ID: stored_title, SECOND_WORK: SECOND_TITLE}
        monkeypatch.setattr(
            server.two_phase, "find_existing_work", lambda session, title, author: works.get(title, WORK_ID)
        )

        def configure(session):
            session.get.side_effect = lambda model, work_id: Work(id=work_id, title=titles[work_id])

        monkeypatch.setattr(server, "db_manager", _CountingManager(self.timeline, configure))
        self.history: list[dict] = []
        monkeypatch.setattr(server.two_phase, "add_read_event", self._log_read)
        self.queued = self.timeline.queued

        def _enqueue(work_id, fmt, user_id=None, schedule_time=None):
            self.timeline.events.append("queue")
            self.queued.append({"work_id": work_id, "fmt": fmt, "user_id": user_id})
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

    def assert_started(self, *starts: tuple[UUID, str], user_id: UUID = ME) -> None:
        """Exactly these starts, in order, each with its edition and its fill, and no history."""
        assert [call.kwargs for call in self.to_read.start.call_args_list] == [
            {"user_id": user_id, "entry_id": ENTRY_ID, "fmt": fmt} for _work, fmt in starts
        ]
        assert [(model, keys) for _session, model, keys in self.lookups] == [
            (Edition, {"work_id": work, "format": fmt}) for work, fmt in starts
        ]
        assert self.queued == [{"work_id": str(work), "fmt": fmt, "user_id": str(user_id)} for work, fmt in starts]
        assert self.history == []


def _start(fmt: str | None, title: str = TITLE) -> str:
    return server.update_reading_status(title, AUTHOR, "reading", format=fmt)


def _said(message: str | None, conversation: UUID | None = None):
    """One new turn of `conversation` (a new one when not given) in which the reader wrote `message`."""
    return as_turn(conversation or uuid4(), uuid4(), reader_message=message)


EVAL_CASE = "I'll start with the first one"


def test_a_format_the_reader_said_nothing_about_is_set_aside_and_the_tool_asks_an_open_question(monkeypatch):
    """The eval's case (`dislikes-no-romance-holds-and-no-save`, step 3)."""
    start = _Start(monkeypatch)

    with _said(EVAL_CASE):
        reply = _start("ebook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    assert "do not offer a guess" in reply
    start.assert_nothing_written()


def test_a_call_with_no_format_keeps_the_known_question(monkeypatch):
    start = _Start(monkeypatch)

    with _said(EVAL_CASE):
        assert _start(None) == server.ASK_FORMAT_REPLY
    start.assert_nothing_written()


@pytest.mark.parametrize("answer", ["the audiobook", "yes", "Hörbuch", "AUDIOBOOKS", "the first one you said"])
def test_after_one_ask_the_answer_is_taken_in_any_wording(monkeypatch, answer):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said(EVAL_CASE, conversation):
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY

    with _said(answer, conversation):
        reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    assert start.to_read.save.call_args.kwargs == {
        "user_id": ME,
        "work_id": WORK_ID,
        "source": "chat",
        "suggestion_id": None,
    }
    start.assert_started((WORK_ID, "audiobook"))


def test_a_retry_in_the_same_turn_is_not_an_answer(monkeypatch):
    """The reader has not written since the ask: the model calling again at once is still its own guess."""
    start = _Start(monkeypatch)

    with _said(EVAL_CASE):
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY

    start.assert_nothing_written()


def test_the_tool_never_asks_twice_for_one_book_in_a_conversation(monkeypatch):
    """Three turns: asked once (no format passed), then whatever the model passes goes through, then the book is
    under Reading. No second question at any point."""
    start = _Start(monkeypatch)
    conversation = uuid4()
    replies = []
    with _said(EVAL_CASE, conversation):
        replies.append(_start(None))
    with _said("hmm, let me think", conversation):
        replies.append(_start("ebook"))
    start.to_read.active_entry.return_value = SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook")
    with _said("great, thanks", conversation):
        replies.append(_start("paperback"))

    assert replies == [
        server.ASK_FORMAT_REPLY,
        MARKED.format(title=TITLE, fmt="ebook"),
        f"'{TITLE}' is already marked as reading.",
    ]
    start.assert_started((WORK_ID, "ebook"))


def test_a_second_book_in_the_same_conversation_gets_its_own_single_ask(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said(EVAL_CASE, conversation):
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY
    with _said("yes, and I'll start the Lantern one too", conversation):
        first = _start("ebook")
        second = _start("ebook", title=SECOND_TITLE)
    with _said("yes", conversation):
        third = _start("audiobook", title=SECOND_TITLE)

    assert first == MARKED.format(title=TITLE, fmt="ebook")
    assert second == server.SET_ASIDE_FORMAT_REPLY
    assert third == MARKED.format(title=SECOND_TITLE, fmt="audiobook")
    start.assert_started((WORK_ID, "ebook"), (SECOND_WORK, "audiobook"))


def test_an_ask_in_another_conversation_never_counts(monkeypatch):
    start = _Start(monkeypatch)
    with _said(EVAL_CASE):
        _start("ebook")

    with _said("yes"):
        reply = _start("audiobook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()


def test_an_ask_of_another_reader_never_counts(monkeypatch):
    start = _Start(monkeypatch)
    conversation = uuid4()
    with as_user(uuid4()), _said(EVAL_CASE, conversation):
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY

    with _said("yes", conversation):
        reply = _start("audiobook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()


@pytest.mark.parametrize(
    "message",
    [
        "Starting it again, but not on Kindle this time, I'll listen",
        "Restarting it - no more Kindle, audiobook this time",
        "I read it on Kindle before, this time the audiobook",
        "Giving it another go, the audiobook this time instead of the ebook",
        "Back to it, audiobooks this time",
        "No, the audiobook this time",
    ],
)
def test_a_message_that_speaks_of_a_format_lets_the_models_reading_stand(monkeypatch, message):
    """The review's regression: with the entry at ebook these were written as ebook. The model read them right."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="ebook"))

    with _said(message):
        reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.to_read.save.assert_not_called()  # already on the list
    start.assert_started((WORK_ID, "audiobook"))


def test_an_entry_format_other_than_the_one_set_aside_asks_once(monkeypatch):
    """No format word and no ask yet: the entry's hardcover does not beat the model's ebook, nor the other way
    round. The reader is asked once; the next turn's call is taken."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))
    conversation = uuid4()

    with _said("I'll start it tonight", conversation):
        asked = _start("ebook")
    assert asked == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()

    with _said("yes", conversation):
        reply = _start("ebook")

    assert reply == MARKED.format(title=TITLE, fmt="ebook")
    start.to_read.save.assert_not_called()
    start.assert_started((WORK_ID, "ebook"))


def test_an_entry_format_equal_to_the_one_set_aside_is_written_at_once(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))

    with _said("I'll start it tonight"):
        reply = _start("hardcover")

    assert reply == MARKED.format(title=TITLE, fmt="hardcover")
    start.to_read.save.assert_not_called()
    start.assert_started((WORK_ID, "hardcover"))


def test_with_no_format_passed_the_entrys_format_is_used(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="hardcover"))

    with _said("I'll start it tonight"):
        reply = _start(None)

    assert reply == MARKED.format(title=TITLE, fmt="hardcover")
    start.assert_started((WORK_ID, "hardcover"))


@pytest.mark.parametrize("answer", ["the audiobook", "yes"])
def test_an_old_format_on_the_entry_never_beats_the_one_the_reader_gave(monkeypatch, answer):
    """The recheck's fault: the entry holds ebook from an earlier start; "restart it, as an audiobook this time",
    "Shall I mark it as reading?", "Yes please" (no format word) with the model passing audiobook. That was written
    as ebook, and a second call said "already marked as reading". Now the tool asks once and takes the answer."""
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="saved", format="ebook"))
    conversation = uuid4()

    with _said("Yes please", conversation):
        asked = _start("audiobook")
    assert asked == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()

    with _said(answer, conversation):
        reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started((WORK_ID, "audiobook"))


def test_a_call_without_a_format_in_the_answering_turn_does_not_cost_a_second_ask(monkeypatch):
    """Codex P2: in the turn that answers, the model first calls with no format and is told to ask; its
    corrected call in that same turn is still the answer to the earlier ask."""
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said(EVAL_CASE, conversation):
        assert _start("ebook") == server.SET_ASIDE_FORMAT_REPLY

    with _said("yes", conversation):
        first = _start(None)
        second = _start("audiobook")

    assert first == server.ASK_FORMAT_REPLY
    assert second == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started((WORK_ID, "audiobook"))


def test_a_book_put_back_and_started_again_is_asked_again(monkeypatch):
    """A start forgets the ask: started, put back, then a start with a format the reader said nothing of, in a
    later turn of the same conversation and within the time limit, asks again instead of taking it."""
    start = _Start(monkeypatch)
    conversation = uuid4()
    with _said(EVAL_CASE, conversation):
        assert _start("audiobook") == server.SET_ASIDE_FORMAT_REPLY
    with _said("yes", conversation):
        assert _start("audiobook") == MARKED.format(title=TITLE, fmt="audiobook")
    start.to_read.active_entry.return_value = SimpleNamespace(id=ENTRY_ID, state="saved", format="audiobook")

    with _said("starting it again", conversation):
        reply = _start("ebook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_started((WORK_ID, "audiobook"))  # the first start only


def test_earlier_messages_of_the_conversation_do_not_speak_for_this_message(monkeypatch):
    """Only the message the reader just sent is read. Earlier ones, the Librarian's own text and anyone else's
    words are in the stored conversation, which this tool never reads (`_reader_texts` raises in this harness)."""
    start = _Start(monkeypatch)

    with _said("Great, I'll start it"):
        reply = _start("audiobook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()


def test_a_turn_without_a_reader_message_sets_the_format_aside(monkeypatch):
    start = _Start(monkeypatch)

    with _said(None):
        reply = _start("audiobook")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()


def test_a_format_word_in_the_title_the_model_sent_does_not_count(monkeypatch):
    """The catalog spells the title apart from the model ("Audio Book" / "Audiobook"): the model's title, as the
    reader typed it, still blanks itself."""
    start = _Start(monkeypatch, stored_title="The Audio Book Killer")

    with _said("I'll start The Audiobook Killer"):
        reply = _start("audiobook", title="The Audiobook Killer")

    assert reply == server.SET_ASIDE_FORMAT_REPLY
    start.assert_nothing_written()


def test_outside_a_chat_turn_the_format_passed_is_taken_as_today(monkeypatch):
    """The CLI, scripts and the one-shot pipeline run no turn and hold no reader message: the format the caller
    passes is written, as before GH #429. The web chat and the eval always run inside one."""
    start = _Start(monkeypatch)

    reply = _start("audiobook")

    assert reply == MARKED.format(title=TITLE, fmt="audiobook")
    start.assert_started((WORK_ID, "audiobook"))


def test_a_book_already_being_read_is_said_so(monkeypatch):
    start = _Start(monkeypatch, entry=SimpleNamespace(id=ENTRY_ID, state="reading", format="ebook"))

    with _said(EVAL_CASE):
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


def test_through_the_adk_tool_wrapper_the_tool_runs_inside_the_turn(monkeypatch):
    """The Librarian's tool as ADK runs it (`FunctionTool(make_async_tool(...))`, agents/services.py): in a thread,
    in a copy of the turn's context. The guard sees the turn and its message, so the eval's case asks."""
    start = _Start(monkeypatch)
    seen: list[bool] = []
    real = server._reader_format

    def _spy(*args, **kwargs):
        seen.append(turn_context.in_turn())
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "_reader_format", _spy)
    tool = FunctionTool(make_async_tool(server.update_reading_status))
    args = {"title": TITLE, "author": AUTHOR, "status": "reading", "format": "ebook"}

    async def _turn():
        with _said(EVAL_CASE):
            return await tool.run_async(args=args, tool_context=MagicMock())

    assert asyncio.run(_turn()) == server.SET_ASIDE_FORMAT_REPLY
    assert seen == [True]
    start.assert_nothing_written()


def test_turns_of_two_readers_at_once_keep_their_asks_apart(monkeypatch):
    """Two readers' turns run their tools in threads at once (`make_async_tool`). Each is asked once and each
    answer starts that reader's book only."""
    start = _Start(monkeypatch)
    tool = make_async_tool(server.update_reading_status)
    readers = {uuid4(): uuid4() for _ in range(2)}  # reader -> conversation

    async def _turn(reader: UUID, conversation: UUID, message: str, fmt: str) -> str:
        with as_user(reader), _said(message, conversation):
            return await tool(TITLE, AUTHOR, "reading", format=fmt)

    async def _both(message: str, fmt: str) -> list[str]:
        return await asyncio.gather(*(_turn(r, c, message, fmt) for r, c in readers.items()))

    assert asyncio.run(_both(EVAL_CASE, "ebook")) == [server.SET_ASIDE_FORMAT_REPLY] * 2
    start.assert_nothing_written()
    assert asyncio.run(_both("yes", "paperback")) == [MARKED.format(title=TITLE, fmt="paperback")] * 2
    assert sorted(str(call.kwargs["user_id"]) for call in start.to_read.start.call_args_list) == sorted(
        str(reader) for reader in readers
    )
