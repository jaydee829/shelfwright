"""to_read — the To Read list and Reading now (GH #160, #129), plus the columns the
Save-from-chat (#163) and why-this-rec (#68) PRs will use, so prod is migrated once.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-10 00:00:00.000000

NON-DESTRUCTIVE. No existing `suggestions`, `messages` or `reading_history` row is updated
or deleted: the new columns are nullable with no default (a catalog-only ALTER), and the
copy below only INSERTs into the new table.

The copy puts every active pick (status = 'Suggested') on the reader's To Read list, so no
pick disappears from anyone's list. `context` decides only the provenance label and whether
the book starts in "Reading now"; misreading it cannot lose or misfile a row, which is why a
sometimes-populated column is acceptable as a distinguisher here (CLAUDE.md rule 7).

uq_suggestions_active guarantees at most one 'Suggested' row per (user, work), so the copy
cannot violate uq_to_read_active.

Rule 11 note: `suggestions` and `messages` gain columns, so any tool meant to run against
the PRE-migration schema must not entity-load those models. The works-merge gate
(etl/dedup_backfill.py) loads Suggestions column-explicitly and skips `to_read` when the
table is absent; test_works_merge_to_read.py runs it on the downgraded schema to prove it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e5f6a7b8c9d0"
down_revision: str | None = "d4e5f6a7b8c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The ALTERs need a brief exclusive lock on suggestions and messages while the previous
    # release is still serving. If a long transaction holds one, fail fast (the whole
    # migration is one transaction and rolls back) rather than queue every reader behind us;
    # the operator simply runs it again.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("suggestions", sa.Column("turn_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("suggestions", sa.Column("because_tropes", postgresql.JSONB(), nullable=True))
    op.add_column("suggestions", sa.Column("because_title", sa.Text(), nullable=True))
    op.add_column("suggestions", sa.Column("verdict_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("suggestions", sa.Column("turn_position", sa.SmallInteger(), nullable=True))
    op.add_column("messages", sa.Column("turn_id", postgresql.UUID(as_uuid=True), nullable=True))

    op.create_table(
        "to_read",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("work_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("suggestion_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("format", sa.String(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"]),
        sa.ForeignKeyConstraint(["suggestion_id"], ["suggestions.id"]),
        sa.CheckConstraint("source IN ('chat', 'reader', 'import')", name="ck_to_read_source"),
        sa.CheckConstraint("state IN ('saved', 'reading', 'finished', 'removed')", name="ck_to_read_state"),
    )
    op.create_index("ix_to_read_user_id", "to_read", ["user_id"])
    op.create_index("ix_to_read_work_id", "to_read", ["work_id"])
    op.create_index("ix_to_read_suggestion_id", "to_read", ["suggestion_id"])
    op.create_index(
        "uq_to_read_active",
        "to_read",
        ["user_id", "work_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('saved', 'reading')"),
    )

    # gen_random_uuid() is core Postgres since 13. created_at/updated_at take suggested_at so
    # the list keeps the order the Picks tab showed.
    op.execute(
        """
        INSERT INTO to_read
            (id, user_id, work_id, source, state, suggestion_id, format,
             started_at, resolved_at, created_at, updated_at)
        SELECT
            gen_random_uuid(),
            s.user_id,
            s.work_id,
            CASE WHEN s.context LIKE 'imported%' THEN 'import' ELSE 'chat' END,
            CASE WHEN s.context = 'imported:currently-reading' THEN 'reading' ELSE 'saved' END,
            CASE WHEN s.context LIKE 'imported%' THEN NULL ELSE s.id END,
            NULL,
            CASE WHEN s.context = 'imported:currently-reading' THEN s.suggested_at ELSE NULL END,
            NULL,
            s.suggested_at,
            s.suggested_at
        FROM suggestions s
        WHERE s.status = 'Suggested'
        """
    )


def downgrade() -> None:
    op.drop_index("uq_to_read_active", table_name="to_read")
    op.drop_index("ix_to_read_suggestion_id", table_name="to_read")
    op.drop_index("ix_to_read_work_id", table_name="to_read")
    op.drop_index("ix_to_read_user_id", table_name="to_read")
    op.drop_table("to_read")
    op.drop_column("messages", "turn_id")
    op.drop_column("suggestions", "turn_position")
    op.drop_column("suggestions", "verdict_at")
    op.drop_column("suggestions", "because_title")
    op.drop_column("suggestions", "because_tropes")
    op.drop_column("suggestions", "turn_id")
