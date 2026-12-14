"""style_vocabulary_decisions — the append-only log of every decision on a style tag, and the
record of each digest sent (GH #72, ADR-085).

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-13 00:00:00.000000

ADDITIVE. Two tables are created; no existing table is altered and no existing row is read,
updated or deleted.

* `style_vocabulary_decisions`: one row per decision on a vocabulary row, written by
  `style_vocab/service.py` in the same transaction as the status change it records. The
  decision (`accept`, `alias`, `reject`, `remove`, or `deferred` when the discriminator
  could not decide and the tag stayed `proposed`), who made it (`discriminator` or
  `owner`), when, a one-line reason, the alias target, the definition an accept wrote, the
  status the row had before, and the evidence (for the discriminator: the model, the
  nearest tags and distances it was shown, and the search queries the provider reported).
  A trigger refuses UPDATE and DELETE on it: corrections are new rows. (TRUNCATE, which the
  test suite's per-test reset uses, does not fire row triggers; nothing in the application
  truncates.)
* `style_vocabulary_digests`: one row per digest email sent, with the window it covered. The
  next digest starts where the last one that was sent ended, so a failed send leaves its
  decisions for the next run instead of losing a week.

Rule 11 note: no existing model gains or loses a column, so every operator tool keeps
working against the schema before this revision. The new tables hold foreign keys to
`style_vocabulary` only, whose rows are never deleted.

Downgrade drops both tables (and the trigger and its function), discarding the decision
history. The decisions themselves stay on the vocabulary rows (`status`, `alias_to`,
`decided_by`, `decided_at`, `reason`).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c9d0e1f2a3b4"
down_revision: str | None = "b8c9d0e1f2a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DECISIONS: tuple[str, ...] = ("accept", "alias", "reject", "remove", "deferred")
LOGGED_DECIDERS: tuple[str, ...] = ("discriminator", "owner")
STATUSES: tuple[str, ...] = ("approved", "proposed", "rejected")


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


# Every CHECK this migration creates; the ORM models declare the same names and text, and a
# unit test compares the two (autogenerate does not compare CHECK constraints).
CHECKS: dict[str, dict[str, str]] = {
    "style_vocabulary_decisions": {
        "ck_style_vocabulary_decisions_decision": _in("decision", DECISIONS),
        "ck_style_vocabulary_decisions_decided_by": _in("decided_by", LOGGED_DECIDERS),
        "ck_style_vocabulary_decisions_previous_status": _in("previous_status", STATUSES),
        "ck_style_vocabulary_decisions_reason": "char_length(reason) BETWEEN 1 AND 500",
        "ck_style_vocabulary_decisions_alias": (
            "(decision <> 'alias' OR alias_to IS NOT NULL) AND (alias_to IS NULL OR decision IN ('alias', 'remove'))"
        ),
    },
    "style_vocabulary_digests": {
        "ck_style_vocabulary_digests_period": "period_end > period_start",
        "ck_style_vocabulary_digests_decisions": "decisions >= 0",
    },
}

APPEND_ONLY_FUNCTION = "style_vocabulary_decisions_append_only"
APPEND_ONLY_TRIGGER = "trg_style_vocabulary_decisions_append_only"


def _checks(table: str) -> list[sa.CheckConstraint]:
    return [sa.CheckConstraint(sql, name=name) for name, sql in CHECKS[table].items()]


def upgrade() -> None:
    # The foreign keys take a brief SHARE ROW EXCLUSIVE lock on style_vocabulary; fail fast
    # instead of queueing live scout stores behind a long transaction.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "style_vocabulary_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("vocabulary_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("alias_to", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("definition", sa.Text(), nullable=True),
        sa.Column("previous_status", sa.String(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["vocabulary_id"], ["style_vocabulary.id"], name="fk_style_vocabulary_decisions_vocabulary_id"
        ),
        sa.ForeignKeyConstraint(["alias_to"], ["style_vocabulary.id"], name="fk_style_vocabulary_decisions_alias_to"),
        *_checks("style_vocabulary_decisions"),
    )
    op.create_index(
        "ix_style_vocabulary_decisions_vocabulary_id", "style_vocabulary_decisions", ["vocabulary_id", "decided_at"]
    )
    op.create_index("ix_style_vocabulary_decisions_decided_at", "style_vocabulary_decisions", ["decided_at"])
    op.execute(
        f"""
        CREATE FUNCTION {APPEND_ONLY_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'style_vocabulary_decisions is append-only: % refused', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {APPEND_ONLY_TRIGGER} BEFORE UPDATE OR DELETE ON style_vocabulary_decisions "
        f"FOR EACH ROW EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )

    op.create_table(
        "style_vocabulary_digests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decisions", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        *_checks("style_vocabulary_digests"),
    )
    op.create_index("ix_style_vocabulary_digests_period_end", "style_vocabulary_digests", ["period_end"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.drop_index("ix_style_vocabulary_digests_period_end", table_name="style_vocabulary_digests")
    op.drop_table("style_vocabulary_digests")
    op.execute(f"DROP TRIGGER {APPEND_ONLY_TRIGGER} ON style_vocabulary_decisions")
    op.execute(f"DROP FUNCTION {APPEND_ONLY_FUNCTION}()")
    op.drop_index("ix_style_vocabulary_decisions_decided_at", table_name="style_vocabulary_decisions")
    op.drop_index("ix_style_vocabulary_decisions_vocabulary_id", table_name="style_vocabulary_decisions")
    op.drop_table("style_vocabulary_decisions")
