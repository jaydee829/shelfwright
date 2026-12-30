"""Other titles a book is known under, added by the owner (GH #373, ADR-136): the table's statements.

"Mistborn" is also "The Final Empire" and "Mistborn: The Final Empire". The catalog lookup
(`two_phase.find_work_matches`) compares each such title exactly like the stored title, under its one rule; the
stored title stays the one shown. Only the owner adds one, through a reviewed list applied by the rename tool
(`etl/retitle.py`, "also" lines); no source's list of other titles is evidence (PR #306, ADR-120).

BEFORE THE MIGRATION (CLAUDE.md rule 11). The code ships before or after migration `MIGRATION`, and tools run
against databases from before it. Every reader asks `readable` first, which asks the database once a session,
and every statement names its columns. Without the table the lookup answers as it did before #373.

Nothing here imports the lookup at module level: `two_phase` imports this module.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence
from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Select, delete, insert, select, tuple_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Session

from agentic_librarian.db.models import ALTERNATIVE_TITLE_SOURCES, Author, WorkAlternativeTitle, WorkContributor

TABLE = WorkAlternativeTitle.__table__
MIGRATION = "b4c5d6e7f8a9"
SOURCES = ALTERNATIVE_TITLE_SOURCES
OWNER_LIST = "owner_list"
# The columns an apply writes, in the table's order; `created_at` is the database's.
COLUMNS = ("work_id", "title", "title_key", "source", "reason", "report_sha256", "report_location")
# Where `readable` keeps its answer for the rest of a session.
READABLE = "alternative_titles_readable"


def readable(session: Session) -> bool:
    """Whether the table exists in the database this session talks to (it does not before `MIGRATION`).

    Asked of the session's own connection once a session and kept in `session.info`: a lookup asks it on every
    call, and a migration does not run beside a session."""
    info = getattr(session, "info", None)
    if isinstance(info, dict) and READABLE in info:
        return info[READABLE]
    there = bool(sa_inspect(session.connection()).has_table(TABLE.name))
    if isinstance(info, dict):
        info[READABLE] = there
    return there


def title_key(title: str) -> str:
    """A title's fold under the lookup's rule: what one row per title per work is kept on."""
    # Imported here: two_phase imports this module.
    from agentic_librarian.enrichment.two_phase import _title_keys

    return _title_keys(title).full


def creation_lock_keys(titles: Iterable[str], names: Iterable[str]) -> list[str]:
    """The creation-lock keys (`two_phase._creation_lock_keys`) of every title with every credited name, sorted:
    what an apply of alternative titles takes, so that a creation under one of them waits for it, or it for the
    creation, and the creation's second check sees the new title."""
    from agentic_librarian.enrichment.two_phase import _creation_lock_keys

    names = list(names)
    return sorted({key for title in titles for name in names for key in _creation_lock_keys(title, name)})


def by_authors_select(author_ids: Collection[UUID], role: str | None = None) -> Select:
    """(work id, alternative title, contributor name) for every alternative title of a work one of `author_ids` is
    credited on, one row per credit: the shape of `two_phase.works_by_authors_select`, so that both are compared
    by one rule.

    Args:
        author_ids: The authors whose name matched.
        role: Only credits in this role ("Author"); any role when None.
    """
    statement = (
        select(TABLE.c.work_id, TABLE.c.title, Author.name)
        .select_from(WorkContributor)
        .join(TABLE, TABLE.c.work_id == WorkContributor.work_id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.author_id.in_(list(author_ids)))
    )
    return statement if role is None else statement.where(WorkContributor.role == role)


def of_works_select(work_ids: Collection[UUID] | None = None) -> Select:
    """(work id, alternative title) of the given works; of every work when None."""
    statement = select(TABLE.c.work_id, TABLE.c.title)
    return statement if work_ids is None else statement.where(TABLE.c.work_id.in_(list(work_ids)))


def rows_select(work_ids: Collection[UUID]) -> Select:
    """(work id, title, title key, report SHA-256) of the given works' rows: what an apply reads back."""
    return select(TABLE.c.work_id, TABLE.c.title, TABLE.c.title_key, TABLE.c.report_sha256).where(
        TABLE.c.work_id.in_(list(work_ids))
    )


class NewTitle(NamedTuple):
    """One row an apply adds (the source is always the owner's list in slice 1)."""

    work_id: UUID
    title: str
    title_key: str
    reason: str
    report_sha256: str
    report_location: str


def insert_statement(rows: Sequence[NewTitle]):
    """Every row in one INSERT, with no ON CONFLICT: a row that is there already means the plan was wrong, and the
    apply rolls back. RETURNING says what was added."""
    values = [
        {
            "work_id": row.work_id,
            "title": row.title,
            "title_key": row.title_key,
            "source": OWNER_LIST,
            "reason": row.reason,
            "report_sha256": row.report_sha256,
            "report_location": row.report_location,
        }
        for row in rows
    ]
    return insert(TABLE).values(values).returning(TABLE.c.work_id, TABLE.c.title_key)


def delete_statement(rows: Sequence[tuple[UUID, str, str]]):
    """Remove the rows named by (work id, title as written, report SHA-256): only those a given report added. By the
    title the report wrote, not by `title_key`: a key folded again later could differ from the one stored."""
    keys = tuple_(TABLE.c.work_id, TABLE.c.title, TABLE.c.report_sha256)
    return delete(TABLE).where(keys.in_(list(rows))).returning(TABLE.c.work_id, TABLE.c.title)
