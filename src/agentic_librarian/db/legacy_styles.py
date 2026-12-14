"""The retired legacy style tables, for the tools that can run before they are archived
(GH #72, #82, #178; ADR-087).

The legacy free-text style tables have no ORM model and no reader or writer. Migration
7178d520873c moves them, data intact, from the live schema to the ``archive`` schema and
drops their foreign keys into ``works``, ``authors`` and ``narrators``.

The application code that retires them is deployed BEFORE that migration runs (the
migration is marked post-deploy, `db/migration_guard.py`). In that window the legacy link
tables are still in the live schema with their foreign keys, so deleting a work, author or
narrator that still has legacy rows fails on a foreign key. The maintenance tools that
delete those rows call `refuse_if_referenced` before they write, so the operator gets one
clear refusal instead of a foreign-key error from the middle of an apply. Once the tables
are archived the check finds nothing and costs one catalog lookup.

This module only ever reads the legacy tables, by raw column-explicit SQL, and only while
they are live. It never writes them.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

ARCHIVE_SCHEMA = "archive"

# Link table -> the live table and column it references. `styles` itself references
# nothing live.
LEGACY_LINK_TABLES: dict[str, tuple[str, str]] = {
    "work_styles": ("works", "work_id"),
    "author_styles": ("authors", "author_id"),
    "narrator_styles": ("narrators", "narrator_id"),
}
LEGACY_STYLE_TABLES: tuple[str, ...] = ("styles", *LEGACY_LINK_TABLES)


class LegacyStyleRowsError(RuntimeError):
    """Rows this apply would delete are still referenced by the live legacy style tables."""


def _is_postgres(session: Session) -> bool:
    try:
        return session.get_bind().dialect.name == "postgresql"
    except Exception:  # noqa: BLE001 - a fake session in a unit test has no real bind
        return False


def live_legacy_tables(session: Session) -> list[str]:
    """The legacy style tables still in the live schema (the first schema on the
    search path), in `LEGACY_STYLE_TABLES` order. Empty once they are archived, and on any
    database that is not Postgres."""
    if not _is_postgres(session):
        return []
    live = []
    for table in LEGACY_STYLE_TABLES:
        found = session.execute(
            text("SELECT to_regclass(quote_ident(current_schema()) || '.' || :t) IS NOT NULL"), {"t": table}
        ).scalar()
        if found:
            live.append(table)
    return live


def legacy_references(
    session: Session,
    *,
    work_ids: Iterable[UUID] = (),
    author_ids: Iterable[UUID] = (),
    narrator_ids: Iterable[UUID] = (),
) -> dict[str, int]:
    """How many live legacy link rows reference the given works, authors and narrators.

    Returns:
        Link table to row count, for the tables with at least one such row. Empty once the
        tables are archived.
    """
    wanted = {"works": list(work_ids), "authors": list(author_ids), "narrators": list(narrator_ids)}
    live = set(live_legacy_tables(session))
    counts: dict[str, int] = {}
    for table, (owner_table, column) in LEGACY_LINK_TABLES.items():
        ids = [str(i) for i in dict.fromkeys(wanted[owner_table])]
        if table not in live or not ids:
            continue
        n = session.execute(
            text(f"SELECT count(*) FROM {table} WHERE {column} = ANY(CAST(:ids AS uuid[]))"), {"ids": ids}
        ).scalar()
        if n:
            counts[table] = int(n)
    return counts


def refuse_if_referenced(
    session: Session,
    *,
    work_ids: Iterable[UUID] = (),
    author_ids: Iterable[UUID] = (),
    narrator_ids: Iterable[UUID] = (),
) -> None:
    """Raise `LegacyStyleRowsError` when a work, author or narrator about to be deleted
    still has rows in a live legacy style table. Call it inside the apply's transaction,
    before the first write.

    Raises:
        LegacyStyleRowsError: Naming each table and its row count, and the migration that
            clears the way.
    """
    counts = legacy_references(session, work_ids=work_ids, author_ids=author_ids, narrator_ids=narrator_ids)
    if counts:
        detail = ", ".join(f"{table}: {n}" for table, n in counts.items())
        raise LegacyStyleRowsError(
            "the legacy style tables are still in the live schema and hold rows for what this apply "
            f"would delete ({detail}). Nothing was changed. Apply migration 7178d520873c (it archives "
            "them; docs/runbooks/style-rescout.md, 'Retiring the legacy style tables') and run this again."
        )
