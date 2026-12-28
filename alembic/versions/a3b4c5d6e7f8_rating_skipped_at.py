"""rating_skipped_at — remember "Don't remember, skip" on the rating screen (GH #334, ADR-121).

Revision ID: a3b4c5d6e7f8
Revises: f2a3b4c5d6e7
Create Date: 2026-12-28 00:00:00.000000

ADDITIVE ONLY. One nullable column on `reading_history`, no default, and nothing else: no other
table, no index, no constraint, and no row is read, written or moved. NULL means the reader has
not skipped the book, which is what every existing row says.

No index: every statement that reads the column has already narrowed to one reader's rows
(`ix_reading_history_user_id`).

Rule 11 (tools that run against the schema BEFORE this revision): the model maps the column
`deferred`, so an entity load of ReadingHistory does not select it. The works merge and the
dedup gate (`etl/dedup_backfill.py`), which load, move and delete history rows, therefore run
unchanged on a database without it. An ORM INSERT of a history row does name it, and so do the
rating screen's own statements (`api/history_reads.py`): those need this revision.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. The startup guard refuses the
new code on a database without this revision. Between the migration and the deploy the previous
revision serves on a column it never reads (`docs/runbooks/easy-rating-rollout.md`).

Downgrade drops the column: the skips are lost, so skipped books come up again. No rating is
touched.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a3b4c5d6e7f8"
down_revision: str | None = "f2a3b4c5d6e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Every page of the app reads `reading_history`. If a long transaction holds it, fail fast
    # rather than queue every reader behind this ALTER; the operator runs it again.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("reading_history", sa.Column("rating_skipped_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("reading_history", "rating_skipped_at")
