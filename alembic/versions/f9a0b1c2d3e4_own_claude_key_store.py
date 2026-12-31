"""own_claude_key_store — a reader's own Claude key: its settings beside the ciphertext, and the turn of a call on it
(GH #192 slice 1, ADR-149).

Revision ID: f9a0b1c2d3e4
Revises: e8f9a0b1c2d3
Create Date: 2026-12-31 12:00:00.000000

ADDITIVE ONLY. Seven nullable columns on `user_credentials` (`key_hint`, `enabled`, `preset`, `daily_cap`, `status`,
`status_reason`, `status_at`), one check constraint on `daily_cap` (empty, or 1 to 200), and one nullable column on
`usage` (`turn_id`). No default, no index, no backfill; no row is read, written or moved.

Nothing writes `user_credentials` before this revision (the table has waited empty since c804d02d6fbb; the runbook's
pre-check counts its rows and refuses on any). An empty setting reads as its default in the code (off, the Balanced
preset, a cap of 30, working), so no default is stored by DDL. `usage.turn_id` is written only on rows paid by a
reader's own key (`key_source = 'reader'`), which nothing writes yet; the daily cap counts distinct turns over them.

Rule 11 (code that runs against the schema BEFORE this revision): both models map the new columns `deferred` with
`server_default=FetchedValue()` and the mapper's `eager_defaults` off, as `usage`'s counts (d7e8f9a0b1c2) and
`messages`' answered-by columns (e8f9a0b1c2d3): an entity load names none of them and an INSERT that does not set them
names none of them. test/integration/test_own_claude_key_store_db.py runs today's reads and writes of both tables on
the schema without them, and the previous image's INSERTs after this revision.

Locks: ADD COLUMN of a nullable column without a default changes the catalog only on Postgres (16 in production: no
table rewrite, no scan), under ACCESS EXCLUSIVE on its table for the moment of each statement. ADD CONSTRAINT ... CHECK
scans `user_credentials` to validate it, which is empty. `usage` is written on every model call, so the five-second
lock timeout makes a long transaction holding it fail the migration instead of queueing chat turns behind it. One
transaction: a failure changes nothing, and the upgrade can simply be run again.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy (docs/runbooks/own-claude-key-migration.md). The
startup guard refuses the new code on a database without this revision; between the migration and the deploy the
previous revision serves and never names the columns.

Downgrade drops the constraint and the eight columns and what they hold; every key's ciphertext, every usage row's
counts and every message stay.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f9a0b1c2d3e4"
down_revision: str | None = "e8f9a0b1c2d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("user_credentials", sa.Column("key_hint", sa.String(length=4), nullable=True))
    op.add_column("user_credentials", sa.Column("enabled", sa.Boolean(), nullable=True))
    op.add_column("user_credentials", sa.Column("preset", sa.String(), nullable=True))
    op.add_column("user_credentials", sa.Column("daily_cap", sa.Integer(), nullable=True))
    op.add_column("user_credentials", sa.Column("status", sa.String(), nullable=True))
    op.add_column("user_credentials", sa.Column("status_reason", sa.String(), nullable=True))
    op.add_column("user_credentials", sa.Column("status_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_user_credentials_daily_cap",
        "user_credentials",
        "daily_cap IS NULL OR (daily_cap >= 1 AND daily_cap <= 200)",
    )
    op.add_column("usage", sa.Column("turn_id", postgresql.UUID(as_uuid=True), nullable=True))


def downgrade() -> None:
    op.drop_column("usage", "turn_id")
    op.drop_constraint("ck_user_credentials_daily_cap", "user_credentials", type_="check")
    op.drop_column("user_credentials", "status_at")
    op.drop_column("user_credentials", "status_reason")
    op.drop_column("user_credentials", "status")
    op.drop_column("user_credentials", "daily_cap")
    op.drop_column("user_credentials", "preset")
    op.drop_column("user_credentials", "enabled")
    op.drop_column("user_credentials", "key_hint")
