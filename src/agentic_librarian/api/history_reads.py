"""Which books a reader has not rated, in the order the rating screen asks about them, and which
read of a book a history row is (GH #334, ADR-121).

A *book* is a work; a *read* is one `reading_history` row. Ratings sit on reads, but the rating
screen asks about books: a book counts as rated when any read of it has a rating, and it is asked
about once, for its latest read.

Every statement narrows `reading_history` to one reader first, through the index on `user_id`, so
its cost follows that reader's own rows. Nothing here opens a session.
"""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import Select, Update, func, select, update
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Edition, ReadingHistory, WorkContributor

# The scale. A stored value outside it (an import that wrote 0) is an unrated read, as it is for
# the reader profile (`reader_profile.ranking.valid_rating`).
_LOWEST, _HIGHEST = 1, 5


def _newest_first() -> tuple:
    """History's own order. The id settles equal dates, which an import that knows only the year
    makes common, so "the latest read" is the row History shows first."""
    return ReadingHistory.date_completed.desc(), ReadingHistory.id


def _latest_reads(user_id: UUID):
    """One row per book: its latest read, and how many of its reads have a rating."""
    by_book = Edition.work_id
    reads = (
        select(
            ReadingHistory.id,
            Edition.work_id,
            ReadingHistory.date_completed,
            ReadingHistory.rating_skipped_at,
            func.row_number().over(partition_by=by_book, order_by=_newest_first()).label("recency"),
            func.count()
            .filter(ReadingHistory.user_rating.between(_LOWEST, _HIGHEST))
            .over(partition_by=by_book)
            .label("rated_reads"),
        )
        .select_from(ReadingHistory)
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .where(ReadingHistory.user_id == user_id)
        .cte("reads")
    )
    return select(reads).where(reads.c.recency == 1).cte("books")


def rating_counts_select(user_id: UUID) -> Select:
    """How many of the reader's books are `rated`, `unrated` (and not skipped) and `skipped`."""
    books = _latest_reads(user_id)
    no_rating = books.c.rated_reads == 0
    return select(
        func.count().filter(books.c.rated_reads > 0).label("rated"),
        func.count().filter(no_rating, books.c.rating_skipped_at.is_(None)).label("unrated"),
        func.count().filter(no_rating, books.c.rating_skipped_at.is_not(None)).label("skipped"),
    ).select_from(books)


def books_to_rate_select(user_id: UUID, *, skipped: bool, limit: int, offset: int) -> Select:
    """The ids of the reads to ask about, in order: each unrated book's latest read.

    Newest first, but one book by each author before a second, one before a third, and so on. Every
    book of an author that is rated or skipped counts as a turn they have had. So answering a book
    leaves the order of the books after it as it was, and a page fetched later in the same visit
    follows on from the one before.

    A book with several authors takes its turn under one of them, the lowest author id: the
    catalog does not record whose name comes first. Once rated it is a turn for each of them, so
    there the co-authors' own books do move back by one.
    """
    books = _latest_reads(user_id)
    one_author = (
        select(WorkContributor.author_id)
        .where(WorkContributor.work_id == books.c.work_id, WorkContributor.role == "Author")
        .order_by(WorkContributor.author_id)
        .limit(1)
        .scalar_subquery()
    )
    unrated = (
        select(
            books.c.id,
            books.c.date_completed,
            books.c.rating_skipped_at,
            # A book with no author on record takes a turn of its own.
            func.coalesce(one_author, books.c.work_id).label("author"),
        )
        .where(books.c.rated_reads == 0)
        .cte("unrated")
    )
    rated = (
        select(WorkContributor.author_id, func.count().label("books"))
        .join(books, books.c.work_id == WorkContributor.work_id)
        .where(WorkContributor.role == "Author", books.c.rated_reads > 0)
        .group_by(WorkContributor.author_id)
        .cte("rated_by_author")
    )
    # Among the author's unrated books, the skipped ones included.
    place = func.row_number().over(
        partition_by=unrated.c.author, order_by=(unrated.c.date_completed.desc(), unrated.c.id)
    )
    ranked = (
        select(
            unrated.c.id,
            unrated.c.date_completed,
            unrated.c.rating_skipped_at,
            (place + func.coalesce(rated.c.books, 0)).label("turn"),
        )
        .outerjoin(rated, rated.c.author_id == unrated.c.author)
        .cte("ranked")
    )
    mark = ranked.c.rating_skipped_at
    return (
        select(ranked.c.id)
        .where(mark.is_not(None) if skipped else mark.is_(None))
        .order_by(ranked.c.turn, ranked.c.date_completed.desc(), ranked.c.id)
        .limit(limit)
        .offset(offset)
    )


def read_numbers_select(user_id: UUID, work_ids: Collection[UUID]) -> Select:
    """(entry id, which read of its book it is, how many reads the book has), for every read the
    reader has of the given books. The first read is the oldest."""
    by_book = Edition.work_id
    return (
        select(
            ReadingHistory.id,
            func.row_number()
            .over(partition_by=by_book, order_by=(ReadingHistory.date_completed, ReadingHistory.id.desc()))
            .label("read_number"),
            func.count().over(partition_by=by_book).label("read_count"),
        )
        .select_from(ReadingHistory)
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .where(ReadingHistory.user_id == user_id, by_book.in_(work_ids))
    )


def read_numbers(session: Session, user_id: UUID, work_ids: Collection[UUID]) -> dict[UUID, tuple[int, int]]:
    """`read_numbers_select` as {entry id: (read number, read count)}; no statement for no books."""
    if not work_ids:
        return {}
    rows = session.execute(read_numbers_select(user_id, work_ids))
    return {row.id: (row.read_number, row.read_count) for row in rows}


def _reads_of(user_id: UUID, work_id: UUID) -> tuple:
    editions = select(Edition.id).where(Edition.work_id == work_id)
    return ReadingHistory.user_id == user_id, ReadingHistory.edition_id.in_(editions)


def skip_update(user_id: UUID, work_id: UUID) -> Update:
    """Mark every read the reader has of the book as skipped.

    Every read, not the latest alone, so that deleting the latest or changing its date does not
    bring the book up again. A read logged afterwards carries no mark: the book has just been
    read again, and is asked about again.
    """
    return update(ReadingHistory).where(*_reads_of(user_id, work_id)).values(rating_skipped_at=func.now())


def unskip_update(user_id: UUID, work_id: UUID) -> Update:
    """Forget a skip: the reader has rated the book after all."""
    return (
        update(ReadingHistory)
        .where(*_reads_of(user_id, work_id), ReadingHistory.rating_skipped_at.is_not(None))
        .values(rating_skipped_at=None)
    )
