"""trope_review_status — a trope's review status, the append-only log of decisions on tropes,
and the record of each trope digest sent (GH #204, ADR-088).

Revision ID: a4ff97e8b8da
Revises: 7178d520873c
Create Date: 2026-12-14 00:00:00.000000

`tropes` gains six columns; no existing row's data changes:

* `status` NOT NULL, server default 'approved': EVERY EXISTING TROPE IS APPROVED. The default
  stays after the migration: the revision still serving between this migration and the
  deploy (ADR-058) inserts tropes without a status and keeps today's behaviour; the fallback
  writer and trope_backfill rely on it too. Only `standardize_trope` writes 'proposed'.
* `alias_to` (a foreign key to `tropes.id`), `decided_by`, `decided_at`, `reason`: what the
  last decision did. NULL on every existing row (decided before #204, like a seed).
* `created_at` NOT NULL, default now(): existing rows get the migration's time.

Two tables are created: `trope_decisions` (one row per decision, written by
`trope_vocab/service.py` in the transaction that changes the trope; a trigger refuses UPDATE
and DELETE, so corrections are new rows; TRUNCATE, which the test suite's reset uses, fires
no row trigger) and `trope_digests` (one row per digest email sent and the window it covered).

Rule 11: adding nullable columns and columns with defaults cannot fail on existing data, so
no gate tool clears the way for this revision. Code of the previous revision keeps working on
the schema after it (tested in test/integration/test_trope_vocabulary_db.py by inserting a
trope the way that code does, naming no status). No tool of this revision runs against the
schema before it: the migration guard (ADR-058) refuses a revision whose database is behind.

Locks: ADD COLUMN with a constant or now() default is a catalog-only change on Postgres 11+
(no table rewrite), but it takes ACCESS EXCLUSIVE on `tropes`, held until this transaction
commits; the CHECKs' validation and the partial index build (one scan each of a table of
some thousands of rows; estimated, not measured) happen under it, so reads of `tropes` wait
for the whole migration. A five-second lock timeout makes a busy table fail the migration
instead of queueing traffic behind it.

Downgrade drops the two tables (and the trigger and its function) and the six columns. A
trope that was proposed or rejected becomes an ordinary visible trope again, and the decision
history is lost: downgrade refuses while any trope is not approved or any decision is logged,
unless `TROPE_DOWNGRADE_DISCARD_DECISIONS=1` is set, so the history is not thrown away by
accident.
"""

import os
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a4ff97e8b8da"
down_revision: str | None = "7178d520873c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES: tuple[str, ...] = ("approved", "proposed", "rejected")
DECIDERS: tuple[str, ...] = ("discriminator", "owner")
DECISIONS: tuple[str, ...] = ("accept", "alias", "reject", "remove", "deferred")
DISCARD_ENV = "TROPE_DOWNGRADE_DISCARD_DECISIONS"


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


# Every CHECK this migration creates; the ORM models declare the same names and text, and a
# unit test compares the two (autogenerate does not compare CHECK constraints).
CHECKS: dict[str, dict[str, str]] = {
    "tropes": {
        "ck_tropes_status": _in("status", STATUSES),
        "ck_tropes_decided_by": "decided_by IS NULL OR " + _in("decided_by", DECIDERS),
        "ck_tropes_alias": "alias_to IS NULL OR (status = 'rejected' AND alias_to <> id)",
    },
    "trope_decisions": {
        "ck_trope_decisions_decision": _in("decision", DECISIONS),
        "ck_trope_decisions_decided_by": _in("decided_by", DECIDERS),
        "ck_trope_decisions_previous_status": _in("previous_status", STATUSES),
        "ck_trope_decisions_reason": "char_length(reason) BETWEEN 1 AND 500",
        "ck_trope_decisions_alias": (
            "(decision <> 'alias' OR alias_to IS NOT NULL) AND (alias_to IS NULL OR decision IN ('alias', 'remove'))"
        ),
    },
    "trope_digests": {
        "ck_trope_digests_period": "period_end > period_start",
        "ck_trope_digests_decisions": "decisions >= 0",
    },
}
NEW_COLUMNS: tuple[str, ...] = ("status", "alias_to", "decided_by", "decided_at", "reason", "created_at")

APPEND_ONLY_FUNCTION = "trope_decisions_append_only"
APPEND_ONLY_TRIGGER = "trg_trope_decisions_append_only"


def _checks(table: str) -> list[sa.CheckConstraint]:
    return [sa.CheckConstraint(sql, name=name) for name, sql in CHECKS[table].items()]


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.add_column("tropes", sa.Column("status", sa.String(), nullable=False, server_default=sa.text("'approved'")))
    op.add_column("tropes", sa.Column("alias_to", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("tropes", sa.Column("decided_by", sa.String(), nullable=True))
    op.add_column("tropes", sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("tropes", sa.Column("reason", sa.Text(), nullable=True))
    op.add_column(
        "tropes", sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())
    )
    op.create_foreign_key("fk_tropes_alias_to", "tropes", "tropes", ["alias_to"], ["id"])
    for name, sql in CHECKS["tropes"].items():
        op.execute(f"ALTER TABLE tropes ADD CONSTRAINT {name} CHECK ({sql}) NOT VALID")
        op.execute(f"ALTER TABLE tropes VALIDATE CONSTRAINT {name}")
    op.create_index("ix_tropes_not_approved", "tropes", ["status"], postgresql_where=sa.text("status <> 'approved'"))

    op.create_table(
        "trope_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trope_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("decision", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("alias_to", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("definition", sa.Text(), nullable=True),
        sa.Column("previous_status", sa.String(), nullable=False),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["trope_id"], ["tropes.id"], name="fk_trope_decisions_trope_id"),
        sa.ForeignKeyConstraint(["alias_to"], ["tropes.id"], name="fk_trope_decisions_alias_to"),
        *_checks("trope_decisions"),
    )
    op.create_index("ix_trope_decisions_trope_id", "trope_decisions", ["trope_id", "decided_at"])
    op.create_index("ix_trope_decisions_decided_at", "trope_decisions", ["decided_at"])
    op.execute(
        f"""
        CREATE FUNCTION {APPEND_ONLY_FUNCTION}() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'trope_decisions is append-only: % refused', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {APPEND_ONLY_TRIGGER} BEFORE UPDATE OR DELETE ON trope_decisions "
        f"FOR EACH ROW EXECUTE FUNCTION {APPEND_ONLY_FUNCTION}()"
    )

    op.create_table(
        "trope_digests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decisions", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        *_checks("trope_digests"),
    )
    op.create_index("ix_trope_digests_period_end", "trope_digests", ["period_end"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    bind = op.get_bind()
    undecided = bind.execute(sa.text("SELECT count(*) FROM tropes WHERE status <> 'approved'")).scalar()
    logged = bind.execute(sa.text("SELECT count(*) FROM trope_decisions")).scalar()
    if (undecided or logged) and os.environ.get(DISCARD_ENV) != "1":
        raise RuntimeError(
            f"refusing to downgrade: {undecided} trope(s) are proposed or rejected and {logged} decision(s) are "
            "logged; downgrading makes every trope visible and discards the decision history. "
            f"Set {DISCARD_ENV}=1 to do it anyway (ADR-088)."
        )
    op.drop_index("ix_trope_digests_period_end", table_name="trope_digests")
    op.drop_table("trope_digests")
    op.execute(f"DROP TRIGGER {APPEND_ONLY_TRIGGER} ON trope_decisions")
    op.execute(f"DROP FUNCTION {APPEND_ONLY_FUNCTION}()")
    op.drop_index("ix_trope_decisions_decided_at", table_name="trope_decisions")
    op.drop_index("ix_trope_decisions_trope_id", table_name="trope_decisions")
    op.drop_table("trope_decisions")
    op.drop_index("ix_tropes_not_approved", table_name="tropes")
    for name in CHECKS["tropes"]:
        op.drop_constraint(name, "tropes", type_="check")
    op.drop_constraint("fk_tropes_alias_to", "tropes", type_="foreignkey")
    for column in reversed(NEW_COLUMNS):
        op.drop_column("tropes", column)
