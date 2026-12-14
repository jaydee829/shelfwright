"""archive_legacy_styles — the legacy free-text style tables leave the live schema, data
intact, for a fixed retention period (GH #72, #82, #178; ADR-087).

Revision ID: 7178d520873c
Revises: 6878bf489d84
Create Date: 2026-12-13 00:00:00.000000

MOVES, NEVER DROPS. `styles`, `author_styles`, `narrator_styles` and `work_styles` are
moved with `ALTER TABLE ... SET SCHEMA archive`: same names, same rows, same columns, same
primary keys and indexes (they move with their table), and the link tables keep their
foreign keys to `archive.styles`. No row is read, changed or deleted. The owner keeps the
data as test material for the style discriminator.

The three foreign keys from the link tables into the LIVE tables (`works`, `authors`,
`narrators`) are dropped. An archive must not stop a live work, author or narrator from
being merged or deleted; the archived rows simply keep the id they had.

Each archived table gets a COMMENT naming the day it was archived and `RETENTION_UNTIL`.
Nothing drops it automatically: dropping it needs the owner's approval (GitHub issue
"Drop the archived legacy style tables after 2027-06-15").

POST-DEPLOY. `POST_DEPLOY = True` tells the startup migration guard (ADR-058,
db/migration_guard.py) that the application code of this revision does not need it: that
code no longer has a model for these tables and never touches them, so it is deployed
FIRST, on the schema before this revision, and this migration runs after it. (Run the other
way round, the code still serving would query tables that had just left the live schema.)
Rule 11: the code and its operator tools are tested against the schema before this
revision in test/integration/test_legacy_styles_archive_db.py.

Downgrade moves the tables back to the live schema, clears the comments, and restores the
three foreign keys under their original names. A live row deleted while the tables were
archived leaves archived rows pointing at nothing; downgrade keeps those rows, adds the
foreign key NOT VALID (enforced for new rows only) and validates it only when no such row
exists. It drops the `archive` schema only when nothing else is in it.

Locks: SET SCHEMA and DROP CONSTRAINT take short ACCESS EXCLUSIVE / SHARE ROW EXCLUSIVE
locks (the latter also on works, authors and narrators); bounded by a five-second lock
timeout, so a busy table makes the migration fail rather than queue traffic behind it.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "7178d520873c"
down_revision: str | None = "6878bf489d84"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Read by db/migration_guard.py: the code at this revision runs on the schema before it.
POST_DEPLOY = True

ARCHIVE_SCHEMA = "archive"
# The one place the retention date is set (owner, 2026-12-13: six months from the archive).
# It reaches the database only through the table comments written at upgrade; to change it
# after the upgrade has run, re-run COMMENT ON TABLE (docs/runbooks/style-rescout.md).
RETENTION_UNTIL = date(2027, 6, 15)

TABLES = ("styles", "author_styles", "narrator_styles", "work_styles")
# (link table, column, live table it referenced). The constraint names are Postgres's
# defaults: the baseline migration created these foreign keys unnamed.
LIVE_FOREIGN_KEYS = (
    ("author_styles", "author_id", "authors"),
    ("narrator_styles", "narrator_id", "narrators"),
    ("work_styles", "work_id", "works"),
)


def archive_comment(archived_on: date, retention_until: date = RETENTION_UNTIL) -> str:
    """The COMMENT each archived table carries."""
    return (
        f"Legacy free-text style data (GH #72), archived {archived_on.isoformat()}, "
        f"retention until {retention_until.isoformat()}; drop only with the owner's approval (ADR-087)."
    )


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _live_schema(bind) -> str:
    return bind.execute(sa.text("SELECT current_schema()")).scalar_one()


def _foreign_keys_into(bind, schema: str, table: str, target: str) -> list[str]:
    """Names of the foreign keys on ``schema.table`` that reference ``schema.target``."""
    rows = bind.execute(
        sa.text(
            "SELECT c.conname FROM pg_constraint c "
            "WHERE c.contype = 'f' AND c.conrelid = to_regclass(:table) AND c.confrelid = to_regclass(:target) "
            "ORDER BY c.conname"
        ),
        {"table": f"{schema}.{table}", "target": f"{schema}.{target}"},
    )
    return list(rows.scalars())


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    live = _live_schema(bind)
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {ARCHIVE_SCHEMA}")
    for table, _column, target in LIVE_FOREIGN_KEYS:
        for name in _foreign_keys_into(bind, live, table, target):
            op.execute(f'ALTER TABLE {live}.{table} DROP CONSTRAINT "{name}"')
    comment = _literal(archive_comment(datetime.now(UTC).date()))
    for table in TABLES:
        op.execute(f"ALTER TABLE {live}.{table} SET SCHEMA {ARCHIVE_SCHEMA}")
        op.execute(f"COMMENT ON TABLE {ARCHIVE_SCHEMA}.{table} IS {comment}")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    live = _live_schema(bind)
    for table in TABLES:
        op.execute(f"COMMENT ON TABLE {ARCHIVE_SCHEMA}.{table} IS NULL")
        op.execute(f"ALTER TABLE {ARCHIVE_SCHEMA}.{table} SET SCHEMA {live}")
    for table, column, target in LIVE_FOREIGN_KEYS:
        name = f"{table}_{column}_fkey"
        op.execute(
            f'ALTER TABLE {live}.{table} ADD CONSTRAINT "{name}" '
            f"FOREIGN KEY ({column}) REFERENCES {live}.{target} (id) NOT VALID"
        )
        orphans = bind.execute(
            sa.text(
                f"SELECT count(*) FROM {live}.{table} t "
                f"WHERE NOT EXISTS (SELECT 1 FROM {live}.{target} x WHERE x.id = t.{column})"
            )
        ).scalar_one()
        if orphans == 0:
            op.execute(f'ALTER TABLE {live}.{table} VALIDATE CONSTRAINT "{name}"')
    leftover = bind.execute(
        sa.text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :schema"
        ),
        {"schema": ARCHIVE_SCHEMA},
    ).scalar_one()
    if leftover == 0:
        op.execute(f"DROP SCHEMA IF EXISTS {ARCHIVE_SCHEMA}")
