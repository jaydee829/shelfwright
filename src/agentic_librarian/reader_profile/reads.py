"""The reader profile's queries (GH #258, ADR-103).

Every statement names the columns it reads. None reads a title, an author, a note or any date
but the finish date, so nothing of the kind can reach the profile, and none entity-loads a
model (CLAUDE.md rule 11). The reader's side is always filtered by the user id; the catalog
side counts every reader's books and never one reader's.

Nothing here writes, embeds or calls a model. The counting is done in Python over the rows
(``ranking``): a heavy reader has a few thousand trope links.

Residual: the statements run one after another under READ COMMITTED, so a book logged between
two of them can appear in a later one only. ``ranking.build_profile`` leaves such a book out.

``load_book_tags`` reads the other side of a ``reader_record`` (GH #334): what the books a reader
may be offered carry, by the same rule for which trope links and style tags count.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import TROPE_APPROVED, Edition, ReadingHistory, Trope, Work, WorkTrope
from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs
from agentic_librarian.reader_profile.record import BookTags
from agentic_librarian.style_vocab import reads as style_reads
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

# Only real scout links: a link saved without a justification is fallback pollution (#125, #70).
_JUSTIFIED = WorkTrope.justification.is_not(None)
# GH #204: proposed and rejected tropes are not read.
_APPROVED = Trope.status == TROPE_APPROVED


def _reader_work_ids(user_id: UUID) -> Select:
    return (
        select(Edition.work_id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
    )


def history_select(user_id: UUID) -> Select:
    """One row per read: (work id, finished, rating). A re-read is a second row."""
    return (
        select(Edition.work_id, ReadingHistory.date_completed, ReadingHistory.user_rating)
        .select_from(ReadingHistory)
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .where(ReadingHistory.user_id == user_id)
    )


def trope_links_select(user_id: UUID) -> Select:
    """The approved, justified trope links of the reader's books: (work id, trope name)."""
    return (
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(_reader_work_ids(user_id)), _JUSTIFIED, _APPROVED)
    )


def catalog_trope_counts_select(names: Iterable[str]) -> Select:
    """For each named trope, how many catalog books carry it: (trope name, books)."""
    return (
        select(Trope.name, func.count(func.distinct(WorkTrope.work_id)))
        .join(WorkTrope, WorkTrope.trope_id == Trope.id)
        .where(_JUSTIFIED, _APPROVED, Trope.name.in_(sorted(names)))
        .group_by(Trope.name)
    )


def catalog_troped_books_select() -> Select:
    """How many catalog books carry any approved, justified trope."""
    return (
        select(func.count(func.distinct(WorkTrope.work_id)))
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(_JUSTIFIED, _APPROVED)
    )


def genres_select(user_id: UUID) -> Select:
    """The catalog's genres for the reader's books: (work id, genres)."""
    return select(Work.id, Work.genres).where(Work.id.in_(_reader_work_ids(user_id)))


def book_tropes_select(work_ids: Iterable[UUID]) -> Select:
    """The approved, justified trope links of the given books: (work id, trope name)."""
    return (
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(list(work_ids)), _JUSTIFIED, _APPROVED)
    )


def book_genres_select(work_ids: Iterable[UUID]) -> Select:
    """The genres of the given books: (work id, genres)."""
    return select(Work.id, Work.genres).where(Work.id.in_(list(work_ids)))


def style_fields(vocabulary: Vocabulary = SEED_VOCABULARY) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The book style fields the profile reads: (the scales, the pick-several fields listed).

    The listed fields are the ones the Analysis style cloud counts, so the kind-of-humor field
    is left out here as it is there. Field definitions are the seed's in every vocabulary
    (``style_vocab.service.load_vocabulary``); only the tags come from the database.
    """
    scales = tuple(f.name for f in vocabulary.fields_for(Entity.WORK) if f.is_scale)
    return scales, style_reads.cloud_fields(vocabulary)


def load_inputs(session: Session, user_id: UUID, *, catalog_counts: bool = True) -> ProfileInputs:
    """Read everything the profile is built from, for one reader.

    Args:
        session: An open session. Read-only use; the caller closes it.
        user_id: The reader.
        catalog_counts: Read how common the reader's tropes are across the catalog, which the
            profile's ranking needs. A book's record (``record.ReaderRecord``) does not rank, and
            the two statements were four fifths of the time on the eval's largest made-up reader.

    Returns:
        The rows, shaped for ``ranking.build_profile``. A reader with no history costs one
        statement; one with no trope on any book skips the two catalog counts.
    """
    scale_fields, tag_fields = style_fields()
    history = [tuple(row) for row in session.execute(history_select(user_id))]
    if not history:
        return ProfileInputs([], [], Catalog({}, 0), {}, {}, scale_fields, tag_fields)
    links = [tuple(row) for row in session.execute(trope_links_select(user_id))]
    catalog = Catalog({}, 0)
    if links and catalog_counts:
        counts = dict(session.execute(catalog_trope_counts_select({name for _, name in links})).all())
        catalog = Catalog(counts, session.execute(catalog_troped_books_select()).scalar() or 0)
    genres = dict(session.execute(genres_select(user_id)).all())
    tagged = style_reads.work_style_tags(session, {work_id for work_id, _, _ in history})
    style = {
        work_id: {field_name: [tag.name for tag in tags] for field_name, tags in fields.items()}
        for work_id, fields in tagged.items()
    }
    return ProfileInputs(history, links, catalog, genres, style, scale_fields, tag_fields)


def load_book_tags(session: Session, work_ids: Iterable[UUID]) -> dict[UUID, BookTags]:
    """What the given books carry, for ``record.ReaderRecord.of``.

    Args:
        session: An open session. Read-only use; the caller closes it.
        work_ids: The books.

    Returns:
        One entry per book asked about, whether or not it exists or carries anything. The style
        tags are those of the pick-several fields the profile lists; an untagged book has none.
    """
    ids = list(dict.fromkeys(work_ids))
    if not ids:
        return {}
    genres = dict(session.execute(book_genres_select(ids)).all())
    tropes: dict[UUID, list[str]] = {}
    for work_id, name in session.execute(book_tropes_select(ids)):
        tropes.setdefault(work_id, []).append(name)
    _scales, tag_fields = style_fields()
    tagged = style_reads.work_style_tags(session, ids)
    return {
        work_id: BookTags(
            genres=genres.get(work_id) or [],
            tropes=tropes.get(work_id, []),
            styles=[tag.name for name in tag_fields for tag in tagged.get(work_id, {}).get(name, ())],
        )
        for work_id in ids
    }
