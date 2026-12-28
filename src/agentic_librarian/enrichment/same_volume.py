"""A book the catalog already holds under its other title (GH #300, "Slice (a): identity"; ADR-120).

"Rivers of London" asked of a catalog that holds "Midnight Riot". The lookup by title and author
(`two_phase.find_existing_work`) cannot see that they are one book, so `two_phase.enrich_fast` asks
here before it makes a new work: once the scouts have answered, under the creation lock, after its own
second look by title. The held work is used in place of a new one when BOTH facts agree (the
owner's settled decision 5):

1. THE PLACE. The new book and a work by the author asked for are at the same main volume of one
   Hardcover series, by Hardcover's own link on both sides, and apart in no series they share
   (`series/identity.py`, the definition the works-merge plan lists existing works by).
2. THE TITLE. That work's title is one of the other titles Hardcover lists for the very record the
   new book was found by, in full or without its series label.

ONE FACT ALONE MAKES A NEW WORK, as before; the pair is then listed by the works-merge plan
(`works_same_series_position`). So is everything refused below: a missed reuse is a line in a
report, a wrong one puts a reader's book on another work with nobody looking.

WHAT THE SECOND FACT DOES NOT TAKE. Hardcover's list holds more than other titles of the book.
Finding books by that list alone was built in PR #306 and taken out: each review round found
another way for it to attach a request to another book. The place answers most of them (another
volume is at another position). These it does not, so they are refused here:
- a title that differs by a kind-of-book label ("X" / "X: Stories");
- the series' own name, past the first volume (a series is often named after its first book: all 68
  placed works of the catalog of 2026-12-26 that are titled as their series are number 1);
- a set, an excerpt, an adaptation (`record_guard.is_derivative`);
- a part of the book, and a title that numbers itself as another volume than the place says
  ("Cinder (Book 2)" finds "Cinder"), in the title asked for, the held one or the record's.

COST. No request: the scout's search already returns the other titles, and the series links come with
the book. No statement either unless the new book has a main volume of a Hardcover series and a list
of other titles. Then the check that the tables exist and one read, and about five short reads for a
work whose title is listed.

WHAT IS WRITTEN: nothing. The held work gains no link, edition or title, as when it is found by title.
Each reuse is one `work_reused` log line (core/search_log.py). How a wrong one is found, stopped and
undone: docs/runbooks/works-merge.md, section 5. An operator's own series link on the held work
stops it for good, because fact 1 takes Hardcover's links only.

Residuals:
- Both facts are Hardcover's. A record that carries another book's place AND lists that book's title
  is believed.
- The record found is trusted to be the book asked for, as when a new work is made from it
  (`record_guard.judge_record`).
- The record's own title counts only when Hardcover repeats it in the list. It did in 195 of the 207
  recorded search results of this repo; "Harry Potter and the Philosopher's Stone" is one of the 12.
- A book Hardcover files in no series, or at no whole position, is never recognised.
- A set held under the series' name, placed at number 1 and not marked as a compilation by Hardcover,
  is taken for the first book when that book lists the series' name among its titles.
- After the pass has committed, a works merge can delete the held work before the caller writes to it,
  as for a work found by title: the foreign key refuses the caller's row.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.exc import SAWarning
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Work
from agentic_librarian.scouts.record_guard import is_derivative
from agentic_librarian.series import identity, service
from agentic_librarian.series.names import HARDCOVER, SeriesLink, series_key
from agentic_librarian.series.service import SERIES, WORK_SERIES, Catalog, LinkPlace

logger = logging.getLogger(__name__)

_ROMAN = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii")
_WORDS = {**identity.NUMBER_WORDS, **{numeral: number for number, numeral in enumerate(_ROMAN, start=1)}}
# A number a title gives as a volume's: "Book 2", "Vol. Two", "Volume II", "#3", "No. 4".
_VOLUME = re.compile(
    rf"(?:\b(?:book|bk|volume|vol)\b\.?\s*#?|#|\bno\.)\s*(?P<number>\d+(?:\.\d+)?|{'|'.join(_WORDS)})\b", re.IGNORECASE
)


@dataclass(frozen=True)
class HeldBook:
    """The catalog's work for a book that was asked for under another title, and why.

    Attributes:
        work_id: The held work.
        title: Its title.
        series_id: The series row both are in.
        hardcover_series_id: That series at Hardcover, as the new record names it.
        position: The main volume both are at.
        hardcover_book_id: The Hardcover record the new book was found by.
        hardcover_title: That record's title.
    """

    work_id: UUID
    title: str
    series_id: UUID
    hardcover_series_id: int
    position: Decimal
    hardcover_book_id: int | None
    hardcover_title: str | None


def _volumes(row: Mapping) -> list[SeriesLink]:
    """The new book's places that fact 1 can use: main volumes, by Hardcover's own link."""
    return [
        link
        for link in row.get("work_series") or ()
        if link.source == HARDCOVER and link.hardcover_series_id is not None and identity.is_main_volume(link)
    ]


def lock_keys(row: Mapping) -> list[str]:
    """The creation-lock keys of a scouted row's places, sorted. Two lookups of one book under two
    titles have no title key in common; without one of these they would not wait for each other, and
    neither would see the work the other is making."""
    return sorted({f"hardcover-series:{link.hardcover_series_id}:{int(link.position)}" for link in _volumes(row)})


# --- fact 2 (pure) ----------------------------------------------------------------------------------


def _numbered_otherwise(title: str, positions: Iterable[Decimal]) -> bool:
    """Whether a title says it is a part of a book, or a volume at none of `positions`. Its series
    label is left out: that number was compared with Hardcover's already (series/compare.py)."""
    from agentic_librarian.pitches.title_match import without_series_label

    title = without_series_label(title) or title
    numbers = {_WORDS.get(found.casefold()) or Decimal(found) for found in _VOLUME.findall(title)}
    return identity.names_a_part(title) or not numbers <= set(positions)


def is_other_title(record: Mapping, *, asked: str, held: str, links: Sequence[SeriesLink]) -> bool:
    """Fact 2: whether `held` is one of the other titles of the book `asked` was found as.

    Args:
        record: The accepted Hardcover record (`series_record` of the merged row).
        asked: The title asked for.
        held: The catalog work's title.
        links: The new book's series links.
    """
    # Imported here: both import this package.
    from agentic_librarian.enrichment import two_phase
    from agentic_librarian.pitches.title_match import without_series_label

    others = record.get("alternative_titles")
    if not isinstance(others, list):
        return False
    listed = any(
        (match := two_phase.title_match(other, held)) is not None
        and match.kind in (two_phase.SAME_TITLE, two_phase.WITHOUT_SERIES_LABEL)
        for other in others
        if isinstance(other, str)
    )
    if not listed or is_derivative(held, asked) or is_derivative(asked, held):
        return False
    later = {link.key for link in links if link.position != 1}
    if any(series_key(without_series_label(title) or title) in later for title in (asked, held)):
        return False
    own = record.get("title") if isinstance(record.get("title"), str) else ""
    positions = {link.position for link in links if identity.is_main_volume(link)}
    return not any(_numbered_otherwise(title, positions) for title in (asked, held, own))


# --- fact 1 (pure, over the rows as read) --------------------------------------------------------------


def shared_volume(held: Catalog, links: Sequence[SeriesLink], author: str) -> tuple[UUID, SeriesLink] | None:
    """Fact 1: the series row in which the new book and a held work are at one main volume, with the
    new book's link to it, or None.

    Args:
        held: The held work's authors and links, and the series rows the new links belong to
            (`service.load_catalog`).
        links: The new book's series links.
        author: The author asked for.
    """
    if not service.author_keys([author]) & held.work_author_keys:
        return None
    new: dict[UUID, SeriesLink] = {}
    for link in links:
        row = service.row_of(held.series, link, held.work_author_keys)
        if row is not None:
            new.setdefault(row.id, link)  # of two that belong to one row the writer stores the first too
    old = {link.series_id: link for link in held.links}
    for series_id in identity.same_volumes(_places(new), _places(old)):
        if new[series_id].source == old[series_id].source == HARDCOVER:
            return series_id, new[series_id]
    return None


def _places(links: Mapping[UUID, SeriesLink | service.StoredLink]) -> dict[UUID, LinkPlace]:
    return {
        series_id: LinkPlace(link.position, link.position_end, link.is_compilation, link.source, link.agreed_with)
        for series_id, link in links.items()
    }


# --- the statements ----------------------------------------------------------------------------------------


def works_at_select(volumes: Sequence[SeriesLink]) -> Select:
    """(id, title) of every work Hardcover puts at one of these volumes. Reads the rulings' columns:
    a series row answers to the Hardcover ids merged into it."""
    at = [
        and_(
            or_(
                SERIES.c.hardcover_series_id == link.hardcover_series_id,
                SERIES.c.alias_hardcover_ids.overlap([link.hardcover_series_id]),
            ),
            WORK_SERIES.c.position == link.position,
        )
        for link in volumes
    ]
    return (
        select(Work.id, Work.title)
        .distinct()
        .select_from(WORK_SERIES)
        .join(SERIES, SERIES.c.id == WORK_SERIES.c.series_id)
        .join(Work, Work.id == WORK_SERIES.c.work_id)
        .where(
            or_(*at),
            WORK_SERIES.c.position_end.is_(None),
            WORK_SERIES.c.is_compilation.is_(False),
            WORK_SERIES.c.source == HARDCOVER,
        )
        .order_by(Work.id)
    )


def still_there_select(work_id: UUID) -> Select:
    """The work's id, its row held against deletion until this transaction ends. No row when it is gone,
    or when another transaction is deleting it (a works merge): that one is not waited for, since the
    pass runs inside chat turns, and the caller makes a new work, as before. Only a deletion
    conflicts with this lock; a change of title does not."""
    return select(Work.id).where(Work.id == work_id).with_for_update(read=True, key_share=True, skip_locked=True)


# --- the two together ---------------------------------------------------------------------------------------


def find_held(session: Session, row: Mapping, *, title: str, author: str) -> HeldBook | None:
    """The catalog's work for the scouted book, held under another of its titles, or None. Reads only.
    Postgres only.

    Call it under the creation lock (`lock_keys` among the keys), after the lookup by title. It runs
    in a savepoint, and a fault in it is logged and costs the reuse, never the book.

    Args:
        session: The write session of the pass.
        row: The scouted row, with its planned links (`work_series`) and the Hardcover record they
            came from (`series_record`).
        title: The title asked for.
        author: The author asked for.
    """
    volumes, record = _volumes(row), row.get("series_record")
    if not volumes or not isinstance(record, Mapping) or not record.get("alternative_titles"):
        return None
    try:
        with session.begin_nested():
            return _find_held(session, list(row["work_series"]), volumes, record, title, author)
    except SAWarning:
        raise  # an error to the test suite (CLAUDE.md, "warnings are errors")
    except Exception:  # noqa: BLE001 - see the docstring
        logger.exception("a held work under another title could not be looked for; the book is stored as a new one")
        return None


def _find_held(
    session: Session, links: list[SeriesLink], volumes: list[SeriesLink], record: Mapping, title: str, author: str
) -> HeldBook | None:
    # The write path can run on a database without the tables or the rulings' columns (rule 11).
    if not service.tables_exist(session) or not service.ruling_columns_exist(session):
        return None
    for work_id, held_title in session.execute(works_at_select(volumes)).all():
        if not is_other_title(record, asked=title, held=held_title, links=links):
            continue
        shared = shared_volume(service.load_catalog(session, work_id, links), links, author)
        if shared is None or session.execute(still_there_select(work_id)).scalar() is None:
            continue
        series_id, link = shared
        return HeldBook(
            work_id=work_id,
            title=held_title,
            series_id=series_id,
            hardcover_series_id=link.hardcover_series_id,
            position=link.position,
            hardcover_book_id=record.get("hardcover_book_id"),
            hardcover_title=record.get("title"),
        )
    return None
