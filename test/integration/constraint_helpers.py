"""Shared helper for tests that must seed pre-constraint duplicate rows against the #95
unique indexes (migration 48e3762d6c0c) — e.g. legacy dedup logic (contributor_dedup,
dedup_backfill) that is only meaningful in the window BEFORE those constraints land on a
real deploy. Drop the named indexes for the duration of a test, then recreate them with the
exact DDL from the migration so the schema is unchanged for every other test in the run."""

from sqlalchemy import Connection, text

# Name -> exact CREATE-INDEX DDL from alembic/versions/48e3762d6c0c_phase6_3_schema_hardening.py
# (UNIQUE_INDEXES). Keep in sync with the migration if it ever changes.
UNIQUE_INDEX_DDL: dict[str, str] = {
    "uq_authors_name_lower": "CREATE UNIQUE INDEX uq_authors_name_lower ON authors (lower(name))",
    "uq_narrators_name_lower": "CREATE UNIQUE INDEX uq_narrators_name_lower ON narrators (lower(name))",
    "uq_editions_work_format": (
        "CREATE UNIQUE INDEX uq_editions_work_format ON editions (work_id, format) NULLS NOT DISTINCT"
    ),
    "uq_reading_history_user_edition_date": (
        "CREATE UNIQUE INDEX uq_reading_history_user_edition_date "
        "ON reading_history (user_id, edition_id, date_completed)"
    ),
    "uq_suggestions_active": (
        "CREATE UNIQUE INDEX uq_suggestions_active ON suggestions (user_id, work_id) WHERE status = 'Suggested'"
    ),
}


def drop_unique_indexes(conn: Connection, names: list[str]) -> None:
    """Drop the given #95 unique indexes (by name) so duplicate-seeding tests can insert
    case/exact duplicate rows the live constraint would otherwise reject."""
    for name in names:
        conn.execute(text(f"DROP INDEX IF EXISTS {name}"))


def recreate_unique_indexes(conn: Connection, names: list[str]) -> None:
    """Recreate the given #95 unique indexes with the exact DDL from migration 48e3762d6c0c."""
    for name in names:
        conn.execute(text(f"DROP INDEX IF EXISTS {name}"))
        conn.execute(text(UNIQUE_INDEX_DDL[name]))


def drop_work_deep_enriched_at(conn: Connection) -> None:
    """Drop works.deep_enriched_at — mirrors the REAL pre-migration prod schema the gate tool
    (scripts/clean_catalog.py --dedup-for-constraints, etl/dedup_backfill.py) runs against: the
    gate is designed to run BEFORE `alembic upgrade head` lands migration 48e3762d6c0c, which is
    what adds this column. Entity-loading Work while this column is absent from the test schema
    but present on the SQLAlchemy model reproduces the live UndefinedColumn found against prod
    (GH #95) instead of only ever testing against the POST-migration shape."""
    conn.execute(text("ALTER TABLE works DROP COLUMN IF EXISTS deep_enriched_at"))


def readd_work_deep_enriched_at(conn: Connection) -> None:
    """Restore works.deep_enriched_at with the exact DDL from migration 48e3762d6c0c, so the
    schema is unchanged for every other test in the run."""
    conn.execute(text("ALTER TABLE works ADD COLUMN IF NOT EXISTS deep_enriched_at timestamptz"))


# GH #81: the CHECK constraints from migration f6a7b8c9d0e1, by table. Keep in sync with it.
FORMAT_CHECK_DDL: dict[str, str] = {
    table: (
        f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_format_canonical "
        "CHECK (format IS NULL OR format IN ('ebook', 'audiobook', 'paperback', 'hardcover'))"
    )
    for table in ("editions", "to_read")
}


def drop_format_checks(conn: Connection) -> None:
    """Drop the format CHECK constraints — mirrors the schema the format cleanup
    (etl/format_cleanup.py) was built for: it runs BEFORE migration f6a7b8c9d0e1, on rows the
    constraints would refuse (CLAUDE.md rule 11)."""
    for table in FORMAT_CHECK_DDL:
        conn.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_format_canonical"))


def restore_format_checks(conn: Connection) -> None:
    """Put the format CHECK constraints back with the migration's DDL. The rows a test left
    behind may not satisfy them, so the two tables (and what references them) are emptied
    first; every db_integration test starts from truncated tables anyway."""
    conn.execute(text("TRUNCATE editions, to_read CASCADE"))
    for table, ddl in FORMAT_CHECK_DDL.items():
        conn.execute(text(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS ck_{table}_format_canonical"))
        conn.execute(text(ddl))
