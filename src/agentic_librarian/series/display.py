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
  when every part of the label was understood and the book is linked to every series it names, at that
  number. The series need not be one of the two shown. Otherwise the title is shown as stored, label and all,
  and so is a later volume titled as its series ("Saga (Saga, #2)", "Mistborn (Mistborn Trilogy, #2)"), whose
  first part names another book.
- **A fault with one book costs that book its line, never the page** (`read_books_on_screen`).

Nothing is written here: `works.title` is not touched, and search reads the stored title. What the agents and the
eval read is the stored title too: this is applied where an answer goes to the client. The rule for when a label
may go (`title_without_label`) is also the one a stored title is shortened by (`series/stored_title.py`, ADR-129).

Reads only, and about books alone: nothing here knows a reader, so the caller passes the books of rows it
has already narrowed to one (ADR-048).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple, TypedDict
from uuid import UUID

from sqlalchemy import ColumnElement, Exists, Select, Text, and_, cast, exists, func, literal, or_, select
from sqlalchemy.orm import InstrumentedAttribute, Session

from agentic_librarian.db.models import Series, WorkSeries
from agentic_librarian.pitches.title_match import (
    fold_title,
    series_label_is_all_read,
    series_label_positions,
    without_series_label,
)
from agentic_librarian.series.names import SeriesLink, label_links, series_key, without_kind_word

logger = logging.getLogger(__name__)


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


def _is_a_set(link: LinkRow) -> bool:
    return link.is_compilation or link.position_end is not None


def place_text(link: LinkRow) -> str:
    """A link's place in full, for a report: "#8", "#1-3", "#1 (a set)" where the last volume is not known, and
    "" or "(a set)" for a place that is not known."""
    if link.position is None:
        return "(a set)" if _is_a_set(link) else ""
    if link.position_end is not None:
        return f"#{_plain(link.position)}-{_plain(link.position_end)}"
    return f"#{_plain(link.position)}" + (" (a set)" if link.is_compilation else "")


def _of_series(entry: SeriesLink, link: LinkRow) -> bool:
    """Whether a title's label entry names this link's series, by any name the series has."""
    return without_kind_word(entry.key) in {without_kind_word(key) for key in (link.match_key, *link.alias_keys)}


def carries(link: LinkRow, entry: SeriesLink) -> bool:
    """Whether a title's label entry names this link's series at exactly this link's place. Stricter than
    `compare`, where a missing number is no disagreement: here a number that the line does not show would
    be lost."""
    return (
        _of_series(entry, link)
        and (entry.position, entry.position_end) == (link.position, link.position_end)
        and entry.is_compilation == _is_a_set(link)
    )


def _understood(title: str) -> list[SeriesLink] | None:
    """The entries of the title's label; None when they do not hold all that it says."""
    entries = label_links(title)
    # `label_links` leaves out an entry it cannot compare, such as a second one for the same series, and the
    # end of a range that runs backwards ("#3-1").
    if not series_label_is_all_read(title) or len(entries) != len(series_label_positions(title)):
        return None
    if any("-" in entry.position_text and entry.position_end is None for entry in entries):
        return None
    return entries


def _is_titled_as_its_series(bare: str, entry: SeriesLink) -> bool:
    """Whether the title without its label is the series' own name, give or take a kind word, on a book that
    is not the first volume: "Mistborn" of "Mistborn (Mistborn Trilogy, #2)". `without_series_label` knows
    the case with the very same name; the book lookup shares it, so the kind word is seen through here."""
    if entry.position == 1 and entry.position_end is None:
        return False
    return without_kind_word(series_key(bare)) == without_kind_word(entry.key)


# Why a label stays (`why_label_stays`).
NAMES_ANOTHER_BOOK = "without_it_another_book"
NOT_READ_WHOLE = "label_not_read_whole"
NOT_IN_THE_SERIES = "not_linked_to_the_series"
AT_ANOTHER_PLACE = "linked_at_another_place"


class LabelStays(NamedTuple):
    """Why a title keeps its series label: one of the reasons above, and the entry of the label it is about
    (None when it is about the whole of it)."""

    reason: str
    entry: SeriesLink | None = None


def why_label_stays(title: str, links: Sequence[LinkRow]) -> LabelStays | None:
    """Why `title_without_label` leaves this title as it is; None when the label may go, and for no label."""
    bare = without_series_label(title)
    if bare is None:
        # A label that is there and may not go: "Saga (Saga, #2)", "Saga (Book #2)".
        return LabelStays(NAMES_ANOTHER_BOOK) if series_label_positions(title) else None
    entries = _understood(title)
    if entries is None:
        return LabelStays(NOT_READ_WHOLE)
    for entry in entries:
        if _is_titled_as_its_series(bare, entry):
            return LabelStays(NAMES_ANOTHER_BOOK, entry)
        if not any(carries(link, entry) for link in links):
            linked = any(_of_series(entry, link) for link in links)
            return LabelStays(AT_ANOTHER_PLACE if linked else NOT_IN_THE_SERIES, entry)
    return None


def title_without_label(title: str, links: Sequence[LinkRow]) -> str | None:
    """`title` without its series label, when the book's links carry all that the label says; else None.

    The one rule for when a label may go: for the title a screen shows, and for the title the catalog stores
    (`series/stored_title.py`, ADR-129).

    Args:
        title: The title as stored.
        links: All of the book's series links; those to a series ruled "not a series" left out.

    Returns:
        None too for a title with no label, and for a later volume titled as its series.
    """
    bare = without_series_label(title)
    if bare is None or why_label_stays(title, links) is not None:
        return None
    # The label is read from a compatibility form of the title, where "™" is "TM": show the title's own
    # characters, unless its last bracket is not the label's.
    own = title[: title.rfind("(")].rstrip()
    return own if fold_title(own) == fold_title(bare) else bare


def _main_volume(position: Decimal) -> bool:
    return position >= 1 and position == position.to_integral_value()


def _another_place(entry: SeriesLink, link: LinkRow) -> bool:
    """Whether a label entry and a link to its series cannot be one volume: a single volume beside a set, two
    sets that begin or end apart, or two different main volumes. Sources number what stands between two
    volumes in their own ways (the label's "#0" is Hardcover's 0.5), so that is no other place; nor is a
    place that is not known. Nor is a set in the label beside a single place where it begins: Hardcover records
    some sets at the place of their first volume ("The Complete Harbor", Harbor Days #1)."""
    if entry.position is None or link.position is None:
        return False
    if entry.is_compilation and not _is_a_set(link) and entry.position == link.position:
        return False
    if entry.is_compilation != _is_a_set(link):
        return True
    if entry.position == link.position:
        return None not in (entry.position_end, link.position_end) and entry.position_end != link.position_end
    return entry.is_compilation or (_main_volume(entry.position) and _main_volume(link.position))


def label_says_another_volume(title: object, links: Iterable[LinkRow]) -> bool:
    """Whether the series label of `title` places it elsewhere in a series the book with these links is in:
    "Omnibus (Series, #4-6)" is not the "Omnibus" that is linked to Series as 1-3.

    Two titles that carry different labels were always two books to the lookup. Of a stored title that is
    bare, the links are what is left to say it (ADR-129).

    Returns:
        False when the label names none of the book's series, and when one of its entries fits.
    """
    links = list(links)
    fits = [_another_place(entry, link) for entry in label_links(title) for link in links if _of_series(entry, link)]
    return bool(fits) and all(fits)


def book_on_screen(title: str, links: Iterable[LinkRow]) -> BookOnScreen:
    """What to show of one book.

    Args:
        title: The title as stored.
        links: All of the book's series links, in any order; those to a series ruled "not a series" left out.
    """
    links = list(links)
    shown = title_without_label(title, links)
    return BookOnScreen(
        title if shown is None else shown, [{"name": link.name, "number": _number(link)} for link in _chosen(links)]
    )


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


def read_links(session: Session, work_ids: Collection[UUID]) -> dict[UUID, list[LinkRow]]:
    """The series links of any number of books, with one statement; an entry for every book given."""
    links: dict[UUID, list[LinkRow]] = {work_id: [] for work_id in work_ids}
    if links:
        for row in session.execute(links_select(links)).all():
            link = LinkRow(*row)
            links[link.work_id].append(link)
    return links


def read_books_on_screen(session: Session, titles: Mapping[UUID, str]) -> dict[UUID, BookOnScreen]:
    """`book_on_screen` for any number of books with one statement; none for no books.

    A book whose series cannot be worked out is shown as it is stored, with no series: titles come from
    readers' files and the web, and one odd title must not take a reader's whole page away.

    Args:
        session: An open session. Nothing is written.
        titles: `{work id: title as stored}` of the books on the page.

    Returns:
        An entry for every book given.
    """
    if not titles:
        return {}
    links = read_links(session, titles)
    shown = {}
    for work_id, title in titles.items():
        try:
            shown[work_id] = book_on_screen(title, links[work_id])
        except Exception as error:  # noqa: BLE001 - see the docstring
            # Neither the title nor the error's text, which may hold it: what somebody reads is not for the log.
            logger.error("the series of work %s could not be shown: %s", work_id, type(error).__name__)
            shown[work_id] = BookOnScreen(title, [])
    return shown


# --- searching for a book by its series ---------------------------------------------------------------

# What stands between two series of a line. In a search, pasted from the screen, it is no word.
LINE_DOT = "·"
# What a reader may write around a series and its number: "Iron Flame (The Empyrean, #2)".
_LABEL_MARKS = "()[],;"
_A_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_PLACE = re.compile(rf"#({_A_NUMBER})(?:[-–]({_A_NUMBER}))?")


def series_term(term: str) -> str:
    """A word of a search as a series is compared with it: without the punctuation of a series label."""
    return term.strip(_LABEL_MARKS)


class PlaceSought(NamedTuple):
    """A number of a series as a reader wrote it: "#2", "#2.5", or both ends of "#1-3"."""

    first: str
    last: str | None


def place_sought(word: str) -> PlaceSought | None:
    """`word` as a place in a series; None when it is not "#" and a number."""
    found = _PLACE.fullmatch(word)
    return PlaceSought(*found.groups()) if found else None


def _series_of(work_id: InstrumentedAttribute[UUID]) -> Exists:
    """The book is in a series; `.where()` says more about which. Any it is in, not only the two shown."""
    return (
        exists()
        .where(WorkSeries.work_id == work_id)
        .where(WorkSeries.series_id == Series.id)
        .where(Series.not_a_series_at.is_(None))
    )


def series_at(work_id: InstrumentedAttribute[UUID], place: PlaceSought) -> ColumnElement[bool]:
    """Whether the book is at this place of a series.

    "#2" is volume 2, never 2.5 or 20, and also a set that holds volume 2 ("#1-3"): that is where the reader has
    it. Of a place between two volumes ("#2.5") nothing says that a set holds it, unless the set begins or ends
    there. "#1-3" is a set of just that range. A set whose last volume is not known is found by its first."""
    # As written: `to_position` would round 2.504 to 2.5, which is another place.
    first = Decimal(place.first)
    if place.last is not None:
        here = and_(WorkSeries.position == first, WorkSeries.position_end == Decimal(place.last))
    elif first == first.to_integral_value():
        held = literal(first).between(WorkSeries.position, WorkSeries.position_end)
        here = or_(WorkSeries.position == first, held)
    else:
        here = or_(WorkSeries.position == first, WorkSeries.position_end == first)
    return _series_of(work_id).where(here)


def title_numbered(title: InstrumentedAttribute[str], place: PlaceSought) -> ColumnElement[bool]:
    """Whether a stored title carries this number, whole: "#2" is not in "(Discworld, #20)"."""
    number = re.escape(place.first) + (rf"\s*[-–]\s*{re.escape(place.last)}" if place.last else "")
    return title.regexp_match(rf"#\s*{number}(?!\.?[0-9])")


def series_says(work_id: InstrumentedAttribute[UUID], pattern: str) -> ColumnElement[bool]:
    """Whether a series of the book, written with its number ("The Empyrean #2"), is LIKE `pattern`, ignoring
    case. That is how the screen writes it, with one exception: a set whose last volume is not known has the
    number of its first here ("The Camel Club #1") and none on the screen.

    Args:
        work_id: The book, as a column of the statement this becomes a part of.
        pattern: A LIKE pattern, with "\\" as its escape character.
    """

    def number(position: ColumnElement) -> ColumnElement[str]:
        return cast(func.trim_scale(position), Text)

    volumes = " #" + number(WorkSeries.position) + func.coalesce("-" + number(WorkSeries.position_end), "")
    return _series_of(work_id).where((Series.name + func.coalesce(volumes, "")).ilike(pattern, escape="\\"))
