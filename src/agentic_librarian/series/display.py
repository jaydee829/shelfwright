"""What a screen shows of a book's series, and of its title (GH #300, ADR-125).

The one place that decides it. Every screen gets `BookOnScreen` in its payload, and the client only puts
the words together: "City Watch #1 · Discworld #8".

- **At most two series, the smallest and the largest** by the source's count of main books, in that order
  (the owner, 2026-12-28). Series of one size are ordered by name, then by id. A series whose size is not
  known (no count, or 0) comes after the counted ones, by name, and is shown only when fewer than two are
  counted: nothing says that it is the smallest or the largest.
- **The number** as a person writes it: "8", "2.5", "1-3" for a set. None when the place is not known, and for
  a set of which only the first volume is known, because "#1" would say that it is book 1.
- **The title** without the series label a Goodreads export writes into it ("Fourth Wing (The Empyrean, #1)"),
  when the book is linked to every series the label names, at that number. It need not be one of the two
  shown. Otherwise the title is shown as stored, label and all, and so is "Saga (Saga, #2)", whose first part
  names another book (`title_match.without_series_label`, the app's one reading of a label).

Shown, never stored: `works.title` is not touched, and search reads the stored title (`series_says`). What
the agents and the eval read is the stored title too: this is applied where an answer goes to the client.

Reads only, and about books alone: nothing here knows a reader, so the caller passes the books of rows it
has already narrowed to one (ADR-048).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple, TypedDict
from uuid import UUID

from sqlalchemy import ColumnElement, Select, Text, cast, exists, func, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from agentic_librarian.db.models import Series, WorkSeries
from agentic_librarian.pitches.title_match import fold_title, series_label_positions, without_series_label
from agentic_librarian.series.names import SeriesLink, label_links, without_kind_word


class SeriesOnScreen(TypedDict):
    """One series of the line. `number` is None for a book whose place in it is not known."""

    name: str
    number: str | None


class BookOnScreen(NamedTuple):
    """A book's title and series as a screen shows them, the series in display order."""

    title: str
    series: list[SeriesOnScreen]


class LinkRow(NamedTuple):
    """One book in one series, in the order of `links_select`'s columns.

    Attributes:
        match_key: The folded name; `alias_keys` are the other folded names of the series.
        main_books: The source's count of the series' main books; None when it gave none.
        position: Where the book sits; None when only the series is known.
        position_end: The last position of a book that holds several.
    """

    work_id: UUID
    series_id: UUID
    name: str
    match_key: str
    alias_keys: Sequence[str]
    main_books: int | None
    position: Decimal | None
    position_end: Decimal | None
    is_compilation: bool


def _plain(position: Decimal) -> str:
    """ "8" and "2.5" for the column's 8.00 and 2.50; "f" because a normalized 10 prints as "1E+1"."""
    return f"{position.normalize():f}"


def _number(link: LinkRow) -> str | None:
    if link.position is None or (link.is_compilation and link.position_end is None):
        return None
    if link.position_end is None:
        return _plain(link.position)
    return f"{_plain(link.position)}-{_plain(link.position_end)}"


def _chosen(links: Iterable[LinkRow]) -> list[LinkRow]:
    ordered = sorted(links, key=lambda link: (link.main_books or 0, link.name.casefold(), str(link.series_id)))
    counted = [link for link in ordered if link.main_books]
    if len(counted) > 1:
        return [counted[0], counted[-1]]
    return [*counted, *(link for link in ordered if not link.main_books)][:2]


def _is_there(entry: SeriesLink, link: LinkRow) -> bool:
    """Whether a title's label entry names this link's series, by any name the series has, at exactly this
    link's place. Stricter than `compare`, where a missing number is no disagreement: here a number that the
    line does not show would be lost."""
    names = {without_kind_word(key) for key in (link.match_key, *link.alias_keys)}
    return (
        without_kind_word(entry.key) in names
        and (entry.position, entry.position_end) == (link.position, link.position_end)
        and entry.is_compilation == (link.is_compilation or link.position_end is not None)
    )


def _title(title: str, links: Sequence[LinkRow]) -> str:
    bare = without_series_label(title)
    if bare is None:
        return title
    entries = label_links(title)
    # `label_links` leaves out an entry it cannot compare, such as a second one for the same series.
    if len(entries) != len(series_label_positions(title)):
        return title
    if not all(any(_is_there(entry, link) for link in links) for entry in entries):
        return title
    # The label is read from a compatibility form of the title, where "™" is "TM": show the title's own
    # characters, unless its last bracket is not the label's.
    own = title[: title.rfind("(")].rstrip()
    return own if fold_title(own) == fold_title(bare) else bare


def book_on_screen(title: str, links: Iterable[LinkRow]) -> BookOnScreen:
    """What to show of one book.

    Args:
        title: The title as stored.
        links: All of the book's series links, in any order; those to a series ruled "not a series" left out.
    """
    links = list(links)
    return BookOnScreen(_title(title, links), [{"name": link.name, "number": _number(link)} for link in _chosen(links)])


def links_select(work_ids: Collection[UUID]) -> Select:
    """The series links of the given books, as `LinkRow` columns. Ruling a series out removes its links; one
    written at the same moment is left out here."""
    return (
        select(
            WorkSeries.work_id,
            Series.id,
            Series.name,
            Series.match_key,
            Series.alias_keys,
            Series.main_books_count,
            WorkSeries.position,
            WorkSeries.position_end,
            WorkSeries.is_compilation,
        )
        .select_from(WorkSeries)
        .join(Series, Series.id == WorkSeries.series_id)
        .where(WorkSeries.work_id.in_(list(work_ids)), Series.not_a_series_at.is_(None))
    )


def read_books_on_screen(session: Session, titles: Mapping[UUID, str]) -> dict[UUID, BookOnScreen]:
    """`book_on_screen` for any number of books with one statement; none for no books.

    Args:
        session: An open session. Nothing is written.
        titles: `{work id: title as stored}` of the books on the page.

    Returns:
        An entry for every book given.
    """
    if not titles:
        return {}
    links: dict[UUID, list[LinkRow]] = {work_id: [] for work_id in titles}
    for row in session.execute(links_select(titles)).all():
        link = LinkRow(*row)
        links[link.work_id].append(link)
    return {work_id: book_on_screen(title, links[work_id]) for work_id, title in titles.items()}


# What a reader may write around a series and its number: "Iron Flame (The Empyrean, #2)".
_LABEL_MARKS = "()[],;"


def series_term(term: str) -> str:
    """A word of a search as `series_says` compares it: without the punctuation of a series label."""
    return term.strip(_LABEL_MARKS)


def series_says(work_id: InstrumentedAttribute[UUID], pattern: str) -> ColumnElement[bool]:
    """Whether a series of the book, written as on the screen ("The Empyrean #2"), is LIKE `pattern`, ignoring
    case. Any series it is in, not only the two shown.

    Args:
        work_id: The book, as a column of the statement this becomes a part of.
        pattern: A LIKE pattern, with "\\" as its escape character.
    """

    def number(position: ColumnElement) -> ColumnElement[str]:
        return cast(func.trim_scale(position), Text)

    volumes = " #" + number(WorkSeries.position) + func.coalesce("-" + number(WorkSeries.position_end), "")
    return (
        exists()
        .where(WorkSeries.work_id == work_id)
        .where(WorkSeries.series_id == Series.id)
        .where(Series.not_a_series_at.is_(None))
        .where((Series.name + func.coalesce(volumes, "")).ilike(pattern, escape="\\"))
    )
