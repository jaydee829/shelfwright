"""web_fallback — the marker on works created from a verified web search, and the log the
fallback's daily cap counts (GH #201, ADR-084).

Revision ID: 6878bf489d84
Revises: b8c9d0e1f2a3
Create Date: 2026-12-13 00:00:00.000000

RE-POINT BEFORE MERGE: #218 adds `c9d0e1f2a3b4` -> `d0e1f2a3b4c5` on the same parent
(`b8c9d0e1f2a3`) and merges first; once it is on main, down_revision below becomes
`d0e1f2a3b4c5` (with DOWN_REVISION in test_web_fallback_migration.py and PRE in
test_web_fallback_db.py), so history stays one line. The id is random, not the next in
the c9d0.../d0e1... sequence #218 uses.

ADDITIVE. No existing row is read, updated or deleted.

- `works.metadata_source` (text, nullable, no default) with CHECK `ck_works_metadata_source`:
  NULL, or 'web_search' for a work created from a verified web-search record because no
  catalog source had it. Existing works keep NULL (they all came from catalog sources or
  imports). A nullable column with no default is a catalogue-only change (no rewrite); the
  CHECK scans `works` (under 1,000 rows in prod) while the ALTER's ACCESS EXCLUSIVE lock is
  held, and taking that lock is bounded by the five-second lock timeout.
- `web_fallback_searches` (new): one row per grounded web search (id, searched_at, outcome, work_id),
  outcome CHECK `ck_web_fallback_searches_outcome`, index on searched_at. No foreign key to
  works, so merging or deleting a work never fails on it. No title or author is stored.

Rule 11 note: `Work` gains this column, so it is `deferred` in the model: an entity load or
insert of Work never names it, and every operator tool and app path that predates this
revision keeps working against a database that has not run it (the works merge, contributor
dedup, the dedup gate, the ISBN and author-credit repairs, the fast and deep passes).
test/integration/test_web_fallback_db.py drives the fast pass and an entity load against the
schema at `b8c9d0e1f2a3`. Only the fallback writes the column or the table, and it is off by
default (WEB_FALLBACK_MODE); the deep pass reads the marker column-explicitly.

Downgrade drops the table and the column; works created by the fallback stay, unmarked.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "6878bf489d84"
down_revision: str | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

WORKS = "works"
COLUMN = "metadata_source"
WORK_CHECK = "ck_works_metadata_source"
WORK_CHECK_SQL = "metadata_source IS NULL OR metadata_source IN ('web_search')"

TABLE = "web_fallback_searches"
OUTCOMES = ("pending", "not_identified", "existing", "corrected", "created", "insufficient", "error", "retried")
OUTCOME_CHECK = "ck_web_fallback_searches_outcome"
OUTCOME_CHECK_SQL = "outcome IN ({})".format(", ".join(f"'{value}'" for value in OUTCOMES))
INDEX = "ix_web_fallback_searches_searched_at"


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(WORKS, sa.Column(COLUMN, sa.String(), nullable=True))
    op.create_check_constraint(WORK_CHECK, WORKS, WORK_CHECK_SQL)
    op.create_table(
        TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("searched_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("work_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(OUTCOME_CHECK_SQL, name=OUTCOME_CHECK),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(INDEX, TABLE, ["searched_at"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
    op.drop_constraint(WORK_CHECK, WORKS, type_="check")
    op.drop_column(WORKS, COLUMN)
