"""series_rulings — what the owner's rulings on series leave behind (GH #300, ADR-110).

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-25 00:00:00.000000

ADDITIVE ONLY. Four nullable-or-defaulted columns on `series`, and nothing else: no other
table, no index, no constraint, and no row is read, written or moved.

* `alias_hardcover_ids` (integer[], default empty): the Hardcover series ids of rows that a
  series merge folded into this one. A later book Hardcover files under one of them joins
  this row instead of bringing the merged row back (`series/service.py`).
* `owner_named_at` (timestamptz, NULL = no ruling): the owner chose this row's name. A later
  Hardcover answer that adopts the row keeps that name and records Hardcover's as an alias.
* `not_a_series_at` (timestamptz, NULL = no ruling): the owner ruled that the row is not a
  series for this catalog's purposes (an imprint, a "Nutshell" list, a foreign edition's
  series name). The row is kept, so its Hardcover ids and name are still recognised, and no
  writer links a book to it (`series/service.ruled_out_row` says exactly what it holds back).
* `merged_series_ids` (uuid[], default empty): the ids of rows a series merge folded into
  this one, so a ruling line that names a merged row by its row id still finds this row and
  the corrections file can be passed again after its merges are applied.

Every existing row reads as before: no merged id, no owner's name, a series.

Rule 11 (tools that run against the schema BEFORE this revision):
* the works merge (`scripts/clean_catalog.py --merge-works`, `etl/series_link_merge.py`) reads
  `work_series` and the series' id and name only, so it plans and applies unchanged;
* the live write path asks for these columns (`service.ruling_columns_exist`) and, without
  them, stores the book without its series and logs one warning naming this revision;
* the links backfill (`etl/series_backfill.py`) refuses to plan or apply without them.
test/integration/test_series_rulings_db.py takes a database back to `e1f2a3b4c5d6` and runs
all three.

Locks: ADD COLUMN with a constant default takes ACCESS EXCLUSIVE on `series`, held until the
migration commits (no table rewrite since Postgres 11). Readers and writers of `series` wait
for that long, a book being added up to the migration's five-second timeout; the five
second lock timeout makes a long transaction holding `series` fail the migration instead of
queueing traffic behind it. One transaction: a failure changes nothing and it can be run again.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. Between the migration and
the deploy the previous revision serves on four columns it never reads. A ROLLBACK of the code
after rulings were applied erodes them: the old writer re-creates merged rows (it does not
read `alias_hardcover_ids`) and links books to dismissed rows (`docs/runbooks/series-rulings.md`).

Downgrade drops the four columns: every merged Hardcover id and row id, owner's name mark and
"not a series" ruling is lost (the rows and links themselves stay as the rulings left them).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f2a3b4c5d6e7"
down_revision: str | None = "e1f2a3b4c5d6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column(
        "series",
        sa.Column(
            "alias_hardcover_ids", postgresql.ARRAY(sa.Integer()), nullable=False, server_default=sa.text("'{}'")
        ),
    )
    op.add_column("series", sa.Column("owner_named_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("series", sa.Column("not_a_series_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "series",
        sa.Column(
            "merged_series_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("series", "merged_series_ids")
    op.drop_column("series", "not_a_series_at")
    op.drop_column("series", "owner_named_at")
    op.drop_column("series", "alias_hardcover_ids")
