"""Per-turn chat context (GH #163): which conversation and which turn a tool call belongs to.

Set by trusted code only, beside the user id (chat/turn.py enters `as_turn` in the same
frame as `as_user`), and read by the Librarian's tools so a pitch can be tied to the reply
it was made in. Like the user id it is never a tool parameter: the model cannot supply or
forge it.

Unlike the user id it is optional. The CLI (whichever backend it drives) and the one-shot
pipeline run tools with no turn, and `get_turn` then returns `(None, None)` instead of
raising: a pitch recorded there simply has no chat row. The web chat and the eval run every
turn through `chat/turn.py`, on either backend, so their tools always run inside one
(`in_turn`).

The turn also carries the reader's own text of this turn (GH #282): it is stored only after
the reply, and present_recommendations needs it to check that the reader named a book.

And it carries the moves it owes (GH #293). A book pitched again keeps its one row, which
sits under the earlier reply that showed it. The tool commits before the reply is stored, so
it must not move the row: a turn that then fails would leave the card under no reply at all.
The tool notes the move here instead, and chat/transcript.py makes it in the transaction
that stores the reply. The note lives only as long as the turn; a turn that dies takes it
along, which is the point. The book rows themselves still come from the database alone
(ADR-071): this holds where a row will go, never what is shown.

And it carries the books its searches found (GH #182). The Librarian often names a book to the
Critic by its title alone, and get_work_details may then open the one book of this turn that
has it. Only this turn's: a book from the web that the catalog lacks can share its title with
one the catalog holds.

And, with CHAT_AGENT_BRIEF on, it carries the turn's brief (GH #182, chat/brief.py): what the
helper agents are told by code. None in every other turn.

And, with CHAT_IDEAS on, it carries what the app's own search for books keeps in one turn (GH #347,
ideas/turn_state.py): the books offered before, how often it ran, how many new books it brought in.

And it carries the turn's date, the reader's own when their browser named its time zone
(core/reader_date.py): the Explorer is told the day the Librarian was told, and the history tools
go by it, also in a turn that runs past midnight.

And it says when the turn is over. A tool runs in a thread, and nothing can stop a thread from
outside: when a reader goes away, the turn's task is cancelled and its tool's thread goes on. So
work that takes long looks at `turn_over` and stops by itself.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

if TYPE_CHECKING:
    from agentic_librarian.chat.brief import Brief
    from agentic_librarian.ideas.turn_state import TurnState

current_conversation_id: ContextVar[UUID | None] = ContextVar("current_conversation_id", default=None)
current_turn_id: ContextVar[UUID | None] = ContextVar("current_turn_id", default=None)
current_reader_message: ContextVar[str | None] = ContextVar("current_reader_message", default=None)
# {pitch id: position under this turn's reply}. One dict per turn, shared by reference with
# every context copied from the turn's frame (asyncio.to_thread, tasks), so a tool thread
# writes where the turn reads.
current_pending_moves: ContextVar[dict[UUID, int | None] | None] = ContextVar("current_pending_moves", default=None)


class FoundBook(NamedTuple):
    """A book the running turn met: one a search returned, or one looked up by its title.

    `work_id` is None for a title that was looked up and got no id, or has none yet. No book can
    be opened from that, but it says that a book of this title and author was meant, so the title
    alone no longer means a found book by somebody else.
    """

    work_id: str | None
    title: str
    authors: tuple[str, ...]


# Shared by reference as the moves are. A list, only ever appended to, because calls of one turn
# can overlap: reading it while another thread adds a book is safe, which it is not for a dict.
current_found_books: ContextVar[list[FoundBook] | None] = ContextVar("current_found_books", default=None)
# Shared by reference as well: the Librarian's tools and callbacks fill it, the Critic's read it.
current_brief: ContextVar[Brief | None] = ContextVar("current_brief", default=None)
current_today: ContextVar[date | None] = ContextVar("current_today", default=None)
current_search_state: ContextVar[TurnState | None] = ContextVar("current_search_state", default=None)
# A future and not an event, so that a thread can wait for "the answer or the end of the turn" at once.
current_turn_over: ContextVar[Future[None] | None] = ContextVar("current_turn_over", default=None)


@contextmanager
def as_turn(
    conversation_id: UUID | None,
    turn_id: UUID | None,
    reader_message: str | None = None,
    brief: Brief | None = None,
    today: date | None = None,
    search_state: TurnState | None = None,
) -> Iterator[None]:
    """Run a block as one chat turn of one conversation.

    Args:
        conversation_id: The conversation the turn belongs to.
        turn_id: The turn's id.
        reader_message: The reader's own text of this turn, without the app note.
        brief: The turn's brief; None when the turn keeps none.
        today: The turn's date; None leaves `get_today` to the clock.
        search_state: What `find_books` keeps in the turn; None when the turn has no such tool.
    """
    conversation_token = current_conversation_id.set(conversation_id)
    turn_token = current_turn_id.set(turn_id)
    message_token = current_reader_message.set(reader_message)
    moves_token = current_pending_moves.set({})
    found_token = current_found_books.set([])
    brief_token = current_brief.set(brief)
    today_token = current_today.set(today)
    state_token = current_search_state.set(search_state)
    over: Future[None] = Future()
    over_token = current_turn_over.set(over)
    try:
        yield
    finally:
        over.set_result(None)  # however the turn ends: the reader left, it failed, or it is done
        current_turn_over.reset(over_token)
        current_search_state.reset(state_token)
        current_today.reset(today_token)
        current_brief.reset(brief_token)
        current_found_books.reset(found_token)
        current_pending_moves.reset(moves_token)
        current_reader_message.reset(message_token)
        current_turn_id.reset(turn_token)
        current_conversation_id.reset(conversation_token)


def get_turn() -> tuple[UUID | None, UUID | None]:
    """(conversation_id, turn_id) of the running turn; `(None, None)` outside one."""
    return current_conversation_id.get(), current_turn_id.get()


def get_reader_message() -> str | None:
    """The reader's own text of the running turn; None outside a turn or when not given."""
    return current_reader_message.get()


def get_today() -> date:
    """What "today" is to the agents and to the history tools: the running turn's date, or the
    server's outside a turn (in production the UTC one).

    One function for both, so that the tools never call the day the Librarian was told the future.
    """
    return current_today.get() or date.today()


def turn_over() -> Future[None] | None:
    """Done when the running turn has ended, however it ended; None outside a turn."""
    return current_turn_over.get()


def in_turn() -> bool:
    """Whether this code runs inside a chat turn (`as_turn`), the web chat's and the eval's; the CLI,
    scripts and the one-shot pipeline run outside one."""
    return turn_over() is not None


def is_turn_over() -> bool:
    """Whether the turn this code was started in has ended. Outside a turn, never."""
    over = turn_over()
    return over is not None and over.done()


def search_state() -> TurnState | None:
    """What `find_books` keeps in the running turn; None outside a turn or with CHAT_IDEAS off."""
    return current_search_state.get()


def pending_moves() -> dict[UUID, int | None] | None:
    """The moves the running turn owes: `{pitch id: position under this turn's reply}` for
    the rows it pitched again that still sit under an earlier reply (GH #293).

    Returns:
        The turn's own dict, to read and to write; None outside a turn.
    """
    return current_pending_moves.get()


def found_books() -> list[FoundBook] | None:
    """The books met so far in the running turn, whichever agent looked (GH #182).

    Returns:
        The turn's own list, to read and to append to; None outside a turn.
    """
    return current_found_books.get()


def note_found(rows: Iterable[Mapping]) -> None:
    """Add books to the running turn's found books. Outside a turn, nothing.

    Args:
        rows: The books as the search tools return them, with `id`, `title` and `authors`; `id`
            is None for a title that was looked up and has no id.
    """
    found = found_books()
    if found is not None:
        found.extend(FoundBook(r.get("id"), r.get("title"), tuple(r.get("authors") or ())) for r in rows)
