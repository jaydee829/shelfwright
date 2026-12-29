"""The brief: what the app knows in the running turn, told to every helper agent by code (GH #182).

One fact has no switch: every request to the Explorer carries today's date. It searches the web for
new books, and a model that is not told the date takes it for one in its training data.

The Librarian hands work to the Analyst, the Critic and the Explorer, and each of them sees only
the one text the Librarian writes for it: not the chat, not the app note. With `CHAT_AGENT_BRIEF`
on, a short block of facts follows that text, whatever the Librarian wrote (ADR-116). The facts
are the turn's own records, never a model's prose: the reader's message, the Analyst's structured
answer, the exclusions the Librarian's searches ran with, the books they offered or it looked up,
and the books offered earlier in this chat with the reader's reaction.

One module for every provider. A backend calls `with_facts` on the request before a helper runs
and `note_answer` with what the helper answered. The rest happens in the tool wrappers,
which come with the tools (`agents/tool_registry.py`): `librarians_search` notes what a search
left out and what it offered, `librarians_look_up` which book a title was resolved to, and
`critics_search` leaves out what the Librarian's searches of this turn left out. With `CHAT_IDEAS` on
the Librarian has `find_books` in their place, which notes all of that itself (`note_found_books`).
`run_turn` starts the brief and puts it in the turn context.

Nothing here may break a turn. A failure leaves the request, or the search, exactly as the model
wrote it, and the log gets the kind of the error alone: its message can hold the reader's words.

Only the standard library and pure modules are imported, so a backend without ADK can use it.
"""

from __future__ import annotations

import functools
import inspect
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from agentic_librarian.chat.thread_note import MAX_FIELD_CHARS, MAX_NOTE_ITEMS, clean_field, date_line
from agentic_librarian.core import turn_context
from agentic_librarian.etl.genre_match import without_avoided

logger = logging.getLogger(__name__)

LIBRARIAN = "Librarian"
ANALYST = "Analyst"
CRITIC = "Critic"
EXPLORER = "Explorer"

BLOCK_HEADER = "[FROM THE APP. Facts for this request, also where the text above leaves them out.]"
BLOCK_FOOTER = "[END]"

_FOUND = "Books found this turn. Open one with get_work_details and its work_id:"
_OFFERED = "Offered earlier in this chat, with the reader's reaction up to this message:"
_NOT_AGAIN = "Do not suggest these again. They were offered earlier in this chat:"
# The Explorer is also sent to look up one named book, which may be one of those listed, or one that
# has what the reader otherwise avoids. "Books like X" names X too, and must not bring X back.
_EXPLORER_NOTE = (
    "If the text above asks for one particular book, or for the books of a series, find that, whatever"
    " these lines say. A book it only compares with is not the one to find."
)

# The whole block. The limits below keep the lines that are not books well under it, so that only
# books ever have to go.
MAX_BLOCK_CHARS = 2000
_MAX_MESSAGE_CHARS = 500
_MAX_AVOID_CHARS = 500
_MAX_TROPES_CHARS = 250
_MAX_TAGS_CHARS = 120


class Targets(NamedTuple):
    """What the Analyst said to look for. Its exclusions are left out: it names some the reader
    never stated."""

    tropes: tuple[str, ...]
    styles: tuple[str, ...]
    genres: tuple[str, ...]


class Search(NamedTuple):
    """What a catalog search of the turn ran with, which is more than the model typed when code
    added to it.

    Attributes:
        agent: Whose search it was.
        tool: The tool's name.
        exclude_tropes: The tropes it left out, the turn's included.
        exclude_styles: The styles it left out, the turn's included.
        not_moved_up: Genres the model asked for that name something to avoid.
    """

    agent: str
    tool: str
    exclude_tropes: tuple[str, ...]
    exclude_styles: tuple[str, ...]
    not_moved_up: tuple[str, ...]


class Candidate(NamedTuple):
    """A book a search of the Librarian's offered. Its title is in `turn_context.found_books`."""

    work_id: str
    standing: str


@dataclass(repr=False)
class Brief:
    """What code has recorded in one turn for the helpers, empty at its start.

    Tools fill and read it from worker threads while others run, so its lists are only ever
    appended to, as `turn_context.found_books` is, and `targets` is replaced whole. It has no
    readable `repr`: it holds the reader's words and must stay out of logs.

    Attributes:
        offered: The books offered earlier in this chat, as `transcript.thread_items` returns them.
        targets: The Analyst's latest answer; None before the first.
        searches: What each search of the Librarian and the Critic ran with.
        candidates: The books each search of the Librarian offered.
        looked_up: The work ids the Librarian got for titles it looked up.
    """

    offered: Sequence[Mapping[str, Any]] = ()
    targets: Targets | None = None
    searches: list[Search] = field(default_factory=list)
    candidates: list[tuple[Candidate, ...]] = field(default_factory=list)
    looked_up: list[str] = field(default_factory=list)

    def left_out(self) -> tuple[list[str], list[str]]:
        """The tropes and the styles the Librarian's searches of this turn left out, each once.

        All of its searches count, not only the latest: code cannot tell a constraint the
        Librarian gave up from one it forgot, and the reader has not spoken in between.
        """
        own = [search for search in self.searches if search.agent == LIBRARIAN]
        return (
            _once(text for search in own for text in search.exclude_tropes),
            _once(text for search in own for text in search.exclude_styles),
        )


# --- what a backend calls around a helper ---------------------------------------------------------------


def with_facts(agent: str, request: Any) -> Any:
    """The request a helper is handed: the Librarian's text, then the block of facts for it. Without a
    brief that is the date, for the Explorer.

    Args:
        agent: The helper's name.
        request: The Librarian's text.

    Returns:
        The request itself when there is nothing to tell this agent, the request is no text, or
        anything fails.
    """
    if not isinstance(request, str):
        return request
    try:
        block = _block(agent, turn_context.current_brief.get())
    except Exception as error:  # noqa: BLE001 - the request goes out as the Librarian wrote it
        _log_failure("write the facts for a helper", error)
        return request
    return f"{request}\n\n{block}" if block else request


def note_answer(agent: str, answer: object) -> None:
    """Note what a helper answered. Only the Analyst's targets are kept, the latest ones.

    Args:
        agent: The helper's name.
        answer: Its structured answer, as a mapping. Anything else, prose or an error result
            included, is no answer to keep.
    """
    brief = turn_context.current_brief.get()
    if brief is None or agent != ANALYST:
        return
    try:
        if isinstance(answer, Mapping) and not answer.keys().isdisjoint(Targets._fields):
            brief.targets = Targets(*(_texts(answer.get(name)) for name in Targets._fields))
    except Exception as error:  # noqa: BLE001 - the Librarian has the answer either way
        _log_failure("note the Analyst's answer", error)


def note_found_books(
    *, tropes: Iterable[str], kinds: Iterable[str], avoid: Iterable[str], books: Iterable[Mapping[str, Any]]
) -> None:
    """Note what `find_books` looked for, left out and handed over (`CHAT_IDEAS`, GH #347): it stands in for the
    Analyst's answer and for the Librarian's search, whose tools the Librarian then does not hold.

    Args:
        tropes: The story elements of the ideas.
        kinds: The kinds of book they are.
        avoid: What the reader does not want.
        books: The books handed over, as a search returns them (`id`, `read_status`, `last_read`).
    """
    brief = turn_context.current_brief.get()
    if brief is None:
        return
    try:
        brief.targets = Targets(_texts(list(tropes)), (), _texts(list(kinds)))
        brief.searches.append(Search(LIBRARIAN, "find_books", _texts(list(avoid)), (), ()))
        brief.candidates.append(tuple(Candidate(book["id"], _standing(book)) for book in books))
    except Exception as error:  # noqa: BLE001 - the Librarian has the books either way
        _log_failure("note what find_books found", error)


# --- the tools ------------------------------------------------------------------------------------------


@functools.cache
def librarians_search(search: Callable[..., Any]) -> Callable[..., Any]:
    """A search tool for the Librarian: it runs as asked, and the brief notes what it left out and
    what it offered.

    Args:
        search: Whichever variant of the tool the other switches chose.

    Returns:
        A tool with the same name, signature and description.
    """

    @functools.wraps(search)
    def noted(*args: Any, **kwargs: Any) -> Any:
        found = _run(LIBRARIAN, search, args, kwargs)
        brief = turn_context.current_brief.get()
        if brief is not None:
            try:
                offered = found.get("candidates") if isinstance(found, Mapping) else None
                brief.candidates.append(tuple(Candidate(book["id"], _standing(book)) for book in offered or ()))
            except Exception as error:  # noqa: BLE001 - the Librarian has the books either way
                _log_failure("note what a search offered", error)
        return found

    return noted


@functools.cache
def critics_search(search: Callable[..., Any]) -> Callable[..., Any]:
    """A search tool for the Critic: it also leaves out what the Librarian's searches of this turn
    left out. What the Critic itself leaves out stays.

    Args:
        search: Whichever variant of the tool the other switches chose.

    Returns:
        A tool with the same name, signature and description.
    """

    @functools.wraps(search)
    def constrained(*args: Any, **kwargs: Any) -> Any:
        return _run(CRITIC, search, args, kwargs)

    return constrained


@functools.cache
def librarians_look_up(look_up: Callable[..., Any]) -> Callable[..., Any]:
    """The tool that resolves a title to a work id, for the Librarian: the brief notes the id.

    The turn's found books hold the title. They cannot say which ids a look-up gave: a search that
    held a book back noted it there as well.

    Args:
        look_up: The tool.

    Returns:
        A tool with the same name, signature and description.
    """

    @functools.wraps(look_up)
    def noted(*args: Any, **kwargs: Any) -> Any:
        work_id = look_up(*args, **kwargs)
        brief = turn_context.current_brief.get()
        if brief is not None and isinstance(work_id, str):
            brief.looked_up.append(work_id)
        return work_id

    return noted


def _run(agent: str, search: Callable[..., Any], args: tuple, kwargs: dict[str, Any]) -> Any:
    try:
        arguments = _arguments(agent, search, args, kwargs)
    except Exception as error:  # noqa: BLE001 - the search runs as the model asked for it
        _log_failure("prepare a search", error)
        return search(*args, **kwargs)
    return search(**arguments)


def _arguments(agent: str, search: Callable[..., Any], args: tuple, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The arguments the search runs with. Noted before it runs, so that what to avoid is known to
    a helper called at the same time, and also when the search fails."""
    arguments = dict(inspect.signature(search).bind(*args, **kwargs).arguments)
    brief = turn_context.current_brief.get()
    if brief is not None and agent == CRITIC:
        for name, turns in zip(("exclude_tropes", "exclude_styles"), brief.left_out(), strict=True):
            have = {_fold(text) for text in _texts(arguments.get(name))}
            if missing := [text for text in turns if _fold(text) not in have]:
                own = arguments.get(name)
                arguments[name] = [*([own] if isinstance(own, str) else own or ()), *missing]
    tropes, styles = _texts(arguments.get("exclude_tropes")), _texts(arguments.get("exclude_styles"))
    not_moved_up: tuple[str, ...] = ()
    if arguments.get("target_genres"):
        # The owner's answer 7 on #269: a kind the reader asked to avoid is not moved up. It rules
        # out no book.
        arguments["target_genres"], not_moved_up = without_avoided(arguments["target_genres"], [*tropes, *styles])
    if brief is not None:
        brief.searches.append(Search(agent, search.__name__, tropes, styles, not_moved_up))
    return arguments


def _standing(book: Mapping[str, Any]) -> str:
    """What the search says of the book's place in the reader's history."""
    if book.get("read_status") != "reread":
        return "new"
    last_read = book.get("last_read")
    return f"re-read, last read {str(last_read)[:4]}" if last_read else "re-read"


# --- the text ------------------------------------------------------------------------------------------


class _Books(NamedTuple):
    heading: str
    lines: list[str]


def _block(agent: str, brief: Brief | None) -> str:
    """The facts for one helper, or "" when there are none for it."""
    today = [date_line(turn_context.get_today())] if agent == EXPLORER else []
    if brief is None:
        return _fitted(today, [], [])
    offered = _offered_lines(brief)
    if agent == ANALYST:
        return _fitted([], [_Books(_OFFERED, offered)], [])
    if agent not in (CRITIC, EXPLORER):
        return ""
    message = _message_line()
    avoid = _line("Avoid (a book that matches one is out)", [text for kind in brief.left_out() for text in kind])
    if agent == EXPLORER:
        lines = [*message, *avoid]
        note = [_EXPLORER_NOTE] if lines or offered else []
        return _fitted([*today, *lines], [_Books(_NOT_AGAIN, offered)], note)
    targets = brief.targets or Targets((), (), ())
    lines = [
        *message,
        *_line("Looking for", targets.tropes, _MAX_TROPES_CHARS),
        *_line("Style", targets.styles, _MAX_TAGS_CHARS),
        *_line("Genre", targets.genres, _MAX_TAGS_CHARS),
        *avoid,
    ]
    return _fitted(lines, [_Books(_FOUND, _found_lines(brief)), _Books(_OFFERED, offered)], [])


def _message_line() -> list[str]:
    """The reader's message, word for word. A cut is said: half a sentence can mean the opposite."""
    message = clean_field(turn_context.get_reader_message(), _MAX_MESSAGE_CHARS + 1)
    if len(message) <= _MAX_MESSAGE_CHARS:
        return [f'The reader wrote: "{message}"'] if message else []
    return [f'The reader wrote (cut short): "{message[:_MAX_MESSAGE_CHARS].rstrip()}"']


def _line(label: str, texts: Iterable[str], limit: int = _MAX_AVOID_CHARS) -> list[str]:
    """One labelled list, or no line at all. What passes the limit is counted, not dropped unsaid."""
    entries = [entry for text in _once(texts) if (entry := _entry(text))]
    shown = 0
    length = 0
    for entry in entries:
        length += len(entry) + 2
        if shown and length > limit:
            break
        shown += 1
    rest = f" (and {len(entries) - shown} more)" if shown < len(entries) else ""
    return [f"{label}: {'; '.join(entries[:shown])}{rest}"] if entries else []


def _entry(text: str) -> str:
    """A text of a list. A cut is said here too: "love stories, but a small romance is fine"."""
    entry = clean_field(text, MAX_FIELD_CHARS + 1).replace(";", ",")
    return entry if len(entry) <= MAX_FIELD_CHARS else f"{entry[:MAX_FIELD_CHARS].rstrip()} (cut short)"


def _found_lines(brief: Brief) -> list[str]:
    """The books this turn found for the Critic, with the id that opens each.

    First those looked up by title, which are the web finds the Librarian is about to have ranked,
    then what its searches offered, the newest search first. A book a search found and held back
    (finished lately, say) is not among them: the turn's found books hold it, the candidates do not.
    """
    books = {book.work_id: book for book in list(turn_context.found_books() or ()) if book.work_id}
    searches = list(brief.candidates)
    standing = {book.work_id: book.standing for search in searches for book in search}
    order = dict.fromkeys([*brief.looked_up, *(book.work_id for search in reversed(searches) for book in search)])
    return [
        f"{_title_line(books[work_id].title, books[work_id].authors)} | work_id={work_id}"
        f" | {standing.get(work_id, 'looked up by title, reading history not checked')}"
        for work_id in order
        if work_id in books
    ]


def _offered_lines(brief: Brief) -> list[str]:
    """The books offered earlier in this chat, newest first, in the app note's words. As of the
    turn's start: what the reader says about one in this very message is not in it."""
    return [
        f"{_title_line(book.get('title'), book.get('authors'))} | {clean_field(book.get('outcome'))}"
        f"{', since the last reply' if book.get('changed') else ''}"
        for book in list(brief.offered)[:MAX_NOTE_ITEMS]
    ]


def _title_line(title: object, authors: Iterable[object] | None) -> str:
    by = clean_field(", ".join(str(author) for author in authors or ())) or "unknown author"
    return f'- "{clean_field(title)}" by {by}'


def _fitted(before: list[str], parts: list[_Books], after: list[str]) -> str:
    """The block, without the last books when it would pass the limit; "" when it says nothing."""
    shown = [len(part.lines) for part in parts]
    if not (before or after or any(shown)):
        return ""
    while True:
        lines = [BLOCK_HEADER, *before]
        for part, count in zip(parts, shown, strict=True):
            if count:
                lines += [part.heading, *part.lines[:count]]
                if count < len(part.lines):
                    lines.append(f"- and {len(part.lines) - count} more")
        block = "\n".join([*lines, *after, BLOCK_FOOTER])
        if len(block) <= MAX_BLOCK_CHARS or not any(shown):
            return block
        shown[max(place for place, count in enumerate(shown) if count)] -= 1


# --- model-supplied values -----------------------------------------------------------------------------


def _texts(value: Any) -> tuple[str, ...]:
    """The texts of a model-supplied list. A text alone is a list of one."""
    entries = [value] if isinstance(value, str) else value or ()
    return tuple(entry for entry in entries if isinstance(entry, str) and entry.strip())


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def _once(texts: Iterable[str]) -> list[str]:
    """Each text once, as first written; case and spaces do not make two of one."""
    kept: dict[str, str] = {}
    for text in texts:
        kept.setdefault(_fold(text), text)
    return list(kept.values())


def _log_failure(doing: str, error: Exception) -> None:
    logger.warning("agent brief: could not %s (%s); the turn goes on without it", doing, type(error).__name__)
