"""The reader's place in a series: what they have read, which volume is next, what is ahead (GH #300,
ADR-118).

The design's rule ("Slice (b): Librarian tools", the owner's decisions 4, 6 and 7), for a series whose
order matters:

- *read*: every main volume that a book the reader has finished holds, by work id and series link and
  never by title. An omnibus counts for each whole number in its range.
- *next*: the main volume after the highest one read; volume 1 when none is read.
- *ahead*: a main volume past *next*.

A **main volume** is a whole-number position of 1 or more. A prequel at 0, a novella at 2.5 and a book
whose place is unknown hold none, so they are never ahead. An omnibus is ahead when the FIRST main volume
it holds is. A series whose order does not matter has no next volume and never objects; a series nobody
has ruled on is stored as "order matters" and is treated so.

A book in several series is judged in each on its own, and one series is enough to refuse it (`refusing`).

*Read at the same place* (GH #413): a book that holds exactly one main volume, and nothing else, in a series whose
order matters, where another work the reader has finished holds that volume too ("finished" as for *read*, so an
omnibus counts for each whole number in its range). It is the book they have read, stored again under another title
("Midnight Riot" and "Rivers of London"), and callers treat it as a second copy of the finished work
(`same_volume_read`). A novella, a prequel, a set and a book of unknown place hold no single volume, so are never one.

`places` is pure and takes any number of books; `read_places` feeds it with ONE statement whatever their
number. `unplaced_reads` is one more, for a refusal that cannot name the next volume. None of them knows
about picks, refusals or the chat: the presenting tool is the first caller.

Reads only. Every statement names its columns (CLAUDE.md rule 11), and it does need the two series tables
and the rulings' columns (migration f2a3b4c5d6e7), so no tool that can run before them may import it.

Residuals:
- A read of a book that has no link to the series does not count, so the reader's place stays behind it: a
  volume or a duplicate work nobody linked, or an omnibus bought under the first novel's title.
- A volume with no link is never ahead: a book in no series is never refused.
- "No book at the next place" (`NextVolume.work_id` None) says that none is linked there, not that the
  catalog lacks it. A number the series skips looks the same.
- A compilation whose range the source did not give counts for its first volume alone.
- A book the reader is reading now is not finished, so it is still their next.
- Two different books wrongly linked at one place of a read-in-order series make the unread one "read at the same
  place" once the other is finished (as "Ender's Game" and "Earth Unaware" were in 2026-12, ADR-120): it is then
  held back until the reader writes its title. The place, and not the title, decides.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from decimal import Decimal
from typing import NamedTuple
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session, aliased

from agentic_librarian.db.models import Edition, ReadingHistory, Series, Work, WorkContributor, WorkSeries
from agentic_librarian.series import service
from agentic_librarian.series.names import SeriesLink
from agentic_librarian.series.service import AUTHOR_ROLE


class SeriesRow(NamedTuple):
    """One book in one series, and whether the reader has finished it.

    Attributes:
        main_books: The source's count of the series' main books; None when it gave none.
        position: Where the book sits; None when only the series is known.
        position_end: The last position of a book that holds several.
    """

    series_id: UUID
    series: str
    main_books: int | None
    order_matters: bool
    work_id: UUID
    title: str
    position: Decimal | None
    position_end: Decimal | None
    is_compilation: bool
    finished: bool


class NextVolume(NamedTuple):
    """The reader's next volume of a series.

    Attributes:
        number: Its number in the series.
        work_id: The catalog's book linked to that place; None when none is, which does not say that the
            catalog lacks the volume.
        title: That book's title.
        held_back: Whether that book is itself ahead in another of its series.
    """

    number: int
    work_id: UUID | None
    title: str | None
    held_back: bool


class SameVolume(NamedTuple):
    """Another work of the series that the reader has finished and that holds the very volume a book holds."""

    work_id: UUID
    title: str


class SeriesPlace(NamedTuple):
    """Where one book stands in one of its series, for one reader.

    Attributes:
        books: The size of the series: the source's count of main books, or else (none, or 0) the number
            of main volumes the catalog links.
        highest_read: The highest main volume the reader has finished. None when there is none, and in
            a series whose order does not matter.
        next: The reader's next volume; None in a series whose order does not matter.
        is_next: Whether the book is, or holds, the reader's next volume.
        ahead: Whether the book is further on than that.
        finished_here: The other works the reader has finished that hold this book's volume, by title and id.
            Empty unless the series' order matters and the book holds exactly one main volume and nothing else.
    """

    series_id: UUID
    series: str
    books: int
    order_matters: bool
    position: Decimal | None
    position_end: Decimal | None
    highest_read: int | None
    next: NextVolume | None
    is_next: bool
    ahead: bool
    finished_here: tuple[SameVolume, ...] = ()


def volumes_held(position: Decimal | None, position_end: Decimal | None) -> tuple[int, int] | None:
    """The first and the last main volume a book holds; None when it holds none."""
    if position is None:
        return None
    first = max(1, math.ceil(position))
    last = math.floor(position if position_end is None else position_end)
    return (first, last) if first <= last else None


class _Standing(NamedTuple):
    """What a whole series says, whichever of its books is asked about."""

    books: int
    highest_read: int | None
    next_number: int | None


def _standing(rows: Sequence[SeriesRow]) -> _Standing:
    """The reader's standing in one series, from all of its rows."""
    volumes = [(row, held) for row in rows if (held := volumes_held(row.position, row.position_end))]
    books = rows[0].main_books or len({held[0] for _row, held in volumes})
    if not rows[0].order_matters:
        return _Standing(books, None, None)
    highest = max((held[1] for row, held in volumes if row.finished), default=None)
    return _Standing(books, highest, (highest or 0) + 1)


def _is_ahead(row: SeriesRow, standing: _Standing) -> bool:
    held = volumes_held(row.position, row.position_end)
    return standing.next_number is not None and held is not None and held[0] > standing.next_number


def places(rows: Iterable[SeriesRow], work_ids: Collection[UUID]) -> dict[UUID, tuple[SeriesPlace, ...]]:
    """Where each of these books stands in each of its series, for the reader the rows are about.

    Args:
        rows: Every book of every series the books are in, and of the other series those are in
            (`series_rows_select`). Without the second part, `NextVolume.held_back` misses a series that
            only the next volume is in.
        work_ids: The books asked about.

    Returns:
        `{work id: its places}`, the smallest series first. A book in no series is absent.
    """
    by_series: dict[UUID, list[SeriesRow]] = defaultdict(list)
    by_work: dict[UUID, list[SeriesRow]] = defaultdict(list)
    for row in rows:
        by_series[row.series_id].append(row)
        by_work[row.work_id].append(row)
    standings = {series_id: _standing(of_series) for series_id, of_series in by_series.items()}
    held_back = {
        work_id for work_id, links in by_work.items() if any(_is_ahead(row, standings[row.series_id]) for row in links)
    }
    following = {
        series_id: _next_volume(by_series[series_id], standings[series_id], held_back) for series_id in by_series
    }
    return {
        work_id: tuple(
            sorted(
                (
                    _place(row, standings[row.series_id], following[row.series_id], by_series[row.series_id])
                    for row in by_work[work_id]
                ),
                key=lambda place: (place.books, place.series, str(place.series_id)),
            )
        )
        for work_id in dict.fromkeys(work_ids)
        if work_id in by_work
    }


def _next_volume(rows: Sequence[SeriesRow], standing: _Standing, held_back: Collection[UUID]) -> NextVolume | None:
    """The reader's next volume, with the catalog's book for it: a single book before a compilation or an
    omnibus that begins there, then one no other series holds back. Two works at one place are ordered by
    title and id, so the answer is the same on every read."""
    if standing.next_number is None:
        return None
    at_next = [
        (row, held)
        for row in rows
        if (held := volumes_held(row.position, row.position_end)) and held[0] == standing.next_number
    ]
    if not at_next:
        return NextVolume(standing.next_number, None, None, held_back=False)
    chosen, _held = min(
        at_next,
        key=lambda pair: (
            pair[1][0] != pair[1][1] or pair[0].is_compilation,
            pair[0].work_id in held_back,
            pair[0].title,
            str(pair[0].work_id),
        ),
    )
    return NextVolume(standing.next_number, chosen.work_id, chosen.title, held_back=chosen.work_id in held_back)


def _single_volume(row: SeriesRow) -> int | None:
    """The one main volume a book holds when it holds that and nothing else: no set, no compilation, no novella bound
    in. A compilation without its range would pass `volumes_held` as its first volume alone."""
    if row.is_compilation or row.position_end not in (None, row.position):
        return None
    # With no end, only a whole position of 1 or more holds a volume.
    held = volumes_held(row.position, None)
    return held[0] if held is not None else None


def _finished_here(row: SeriesRow, series_rows: Sequence[SeriesRow]) -> tuple[SameVolume, ...]:
    """The other finished works of the series that hold the one volume this book holds (GH #413)."""
    number = _single_volume(row) if row.order_matters else None
    if number is None:
        return ()
    found = {
        other.work_id: other.title
        for other in series_rows
        if other.finished
        and other.work_id != row.work_id
        and (held := volumes_held(other.position, other.position_end))
        and held[0] <= number <= held[1]
    }
    return tuple(
        SameVolume(work_id, title) for work_id, title in sorted(found.items(), key=lambda i: (i[1], str(i[0])))
    )


def _place(
    row: SeriesRow, standing: _Standing, following: NextVolume | None, series_rows: Sequence[SeriesRow]
) -> SeriesPlace:
    held = volumes_held(row.position, row.position_end)
    return SeriesPlace(
        series_id=row.series_id,
        series=row.series,
        books=standing.books,
        order_matters=row.order_matters,
        position=row.position,
        position_end=row.position_end,
        highest_read=standing.highest_read,
        next=following,
        is_next=held is not None and following is not None and held[0] <= following.number <= held[1],
        ahead=_is_ahead(row, standing),
        finished_here=_finished_here(row, series_rows),
    )


def same_volume_read(book_places: Sequence[SeriesPlace]) -> SeriesPlace | None:
    """The series in which the reader has finished this book's volume as another work, or None (GH #413).

    The one rule for "read under another title" that the catalog search, the check of a book the web found and the
    presenting tool share: such a book counts as read, and its date is the other work's last finish. Smallest series
    first, as `places` orders them.
    """
    return next((place for place in book_places if place.finished_here), None)


def refusing(book_places: Sequence[SeriesPlace]) -> SeriesPlace | None:
    """The series that holds a book back, or None when the book may be offered.

    One series in which it is ahead is enough. When several refuse it, the smallest is the one to name,
    unless only a larger one has a next volume that can itself be offered: naming the smaller one would
    send the reader to a book that is held back too.
    """
    ahead = [place for place in book_places if place.ahead]
    offerable = [place for place in ahead if place.next and place.next.work_id and not place.next.held_back]
    return next(iter(offerable or ahead), None)


def series_rows_select(user_id: UUID, work_ids: Collection[UUID]) -> Select:
    """Every book of every series the given books are in, and of every other series THOSE books are in, as
    `SeriesRow` columns.

    The second step makes the answer about a book the same whichever others are asked about with it: the
    reader's next volume of a series is one of its books, so all of that volume's own series are here too.

    The only thing read about the reader is whether they finished each book. A row the owner ruled "not a
    series" is left out: its links are removed by that ruling, and one written at the same moment must not
    hold a book back.
    """
    asked, beside, also = aliased(WorkSeries), aliased(WorkSeries), aliased(WorkSeries)
    their_series = select(asked.series_id).where(asked.work_id.in_(list(work_ids)))
    books_in_them = select(beside.work_id).where(beside.series_id.in_(their_series))
    finished = (
        select(Edition.work_id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
    )
    return (
        select(
            WorkSeries.series_id,
            Series.name,
            Series.main_books_count,
            Series.order_matters,
            WorkSeries.work_id,
            Work.title,
            WorkSeries.position,
            WorkSeries.position_end,
            WorkSeries.is_compilation,
            WorkSeries.work_id.in_(finished).label("finished"),
        )
        .select_from(WorkSeries)
        .join(Series, Series.id == WorkSeries.series_id)
        .join(Work, Work.id == WorkSeries.work_id)
        .where(
            WorkSeries.series_id.in_(select(also.series_id).where(also.work_id.in_(books_in_them))),
            Series.not_a_series_at.is_(None),
        )
    )


def read_places(
    session: Session, *, user_id: UUID, work_ids: Collection[UUID]
) -> Mapping[UUID, tuple[SeriesPlace, ...]]:
    """`places` for these books and this reader: one statement for any number of books, none for no book.

    Args:
        session: An open session. Nothing is written.
        user_id: The reader. Only their own history counts.
        work_ids: The books.

    Returns:
        `{work id: its places}`; a book in no series is absent.
    """
    wanted = list(dict.fromkeys(work_ids))
    if not wanted:
        return {}
    rows = session.execute(series_rows_select(user_id, wanted)).all()
    return places((SeriesRow(*row) for row in rows), wanted)


def places_of_new_book(
    session: Session, *, user_id: UUID, links: Sequence[SeriesLink], author: str
) -> tuple[SeriesPlace, ...]:
    """Where a book that is NOT in the catalog yet would stand in each of its series, by the links that are about to
    be stored for it (`two_phase._plan_series`, GH #347). A series the catalog does not know has no volume that the
    reader has read, and its order matters until somebody rules on it, as it will be stored.

    Which row a link belongs to is the writer's own rule (`service.row_of`, `ruled_out_row`). Two to six statements;
    none for a book without links.
    """
    if not links:
        return ()
    authors = service.author_keys([author])
    new = uuid4()  # what the book would be; no row has it
    stored = service.load_catalog(session, new, links).series
    held_by = {
        link: service.row_of(stored, link, authors)
        for link in links
        if service.ruled_out_row(stored, link, authors) is None
    }
    known = {row.id for row in held_by.values() if row is not None}
    volumes = (
        session.scalars(select(WorkSeries.work_id).where(WorkSeries.series_id.in_(sorted(known)))).all()
        if known
        else []
    )
    rows = [SeriesRow(*row) for row in session.execute(series_rows_select(user_id, volumes)).all()] if volumes else []
    about = {row.series_id: row for row in rows}
    for link, row in held_by.items():
        series_id = row.id if row is not None else uuid4()
        same = about.get(series_id)
        rows.append(
            SeriesRow(
                series_id=series_id,
                series=same.series if same else link.name,
                main_books=same.main_books if same else link.main_books_count,
                order_matters=same.order_matters if same else True,
                work_id=new,
                title="",
                position=link.position,
                position_end=link.position_end,
                is_compilation=link.is_compilation,
                finished=False,
            )
        )
    return places(rows, [new]).get(new, ())


def unplaced_reads_select(user_id: UUID, work_ids: Collection[UUID]) -> Select:
    """(work id asked about, title) of the books its authors wrote that this reader has finished and that
    are linked to no series at all, the last one finished first."""
    asked, theirs = aliased(WorkContributor), aliased(WorkContributor)
    return (
        select(asked.work_id, Work.title)
        .select_from(asked)
        .join(theirs, theirs.author_id == asked.author_id)
        .join(Work, Work.id == theirs.work_id)
        .join(Edition, Edition.work_id == Work.id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(
            asked.work_id.in_(list(work_ids)),
            asked.role == AUTHOR_ROLE,
            theirs.role == AUTHOR_ROLE,
            Work.id != asked.work_id,
            ReadingHistory.user_id == user_id,
            ~select(WorkSeries.work_id).where(WorkSeries.work_id == Work.id).exists(),
        )
        .group_by(asked.work_id, Work.id, Work.title)
        .order_by(func.max(ReadingHistory.date_completed).desc(), Work.title, Work.id)
    )


def unplaced_reads(session: Session, *, user_id: UUID, work_ids: Collection[UUID]) -> dict[UUID, tuple[str, ...]]:
    """Titles the reader has finished that may be the volume a series seems to lack, for each of these books:
    by an author of the book, and linked to no series.

    Ask it about a book whose next volume has no `work_id`. It is a hint and never a read: whether a title is
    that volume is not known, so it moves no reader forward. One statement for any number of books, none for
    no book.

    Returns:
        `{work id: titles, the last one finished first}`; a book with none is absent.
    """
    wanted = list(dict.fromkeys(work_ids))
    if not wanted:
        return {}
    found: dict[UUID, list[str]] = defaultdict(list)
    for work_id, title in session.execute(unplaced_reads_select(user_id, wanted)).all():
        found[work_id].append(title)
    return {work_id: tuple(titles) for work_id, titles in found.items()}
