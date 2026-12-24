"""series_tables — a book's series and its position in each (GH #300, ADR-104).

Revision ID: e1f2a3b4c5d6
Revises: a4ff97e8b8da
Create Date: 2026-12-24 00:00:00.000000

ADDITIVE ONLY. Two new tables, their indexes and CHECKs. No existing table gains a column, an
index or a constraint, and no row of any table is read, written or moved:

* `series`: one row per series, whatever its spellings. `hardcover_series_id` is the identity
  when Hardcover knows the series (unique when set; a UNIQUE constraint admits any number of
  NULLs); `match_key` is the folded name (`series/names.py`) and `alias_keys` the other folded
  names that mean this series. The `order_*` columns hold whether the series' order matters
  and who decided; nothing writes them yet, and a row with no decision counts as "order
  matters" (`order_matters` defaults to true).
* `work_series`: one row per book-in-series, holding the position. The key is the pair (work,
  series), so a book may be in any number of series. Both foreign keys have NO `ON DELETE`
  action (the house rule, ADR-082): a link is removed only by a tool that names it in its
  plan. The works-merge tool moves or drops a losing work's links before it deletes the work
  (`etl/series_link_merge.py`).

`position` is `numeric(7,2)`, not a float: positions are compared for equality (1, 2.5, 0.1).
There is no uniqueness on (series, position): two works may share a position until they are
merged, and that is what a later duplicate report looks for.

Rule 11 (tools that run against the schema BEFORE this revision). No existing model gains a
column or a relationship, so every existing tool keeps working unchanged on either side of
it. The only code that reads or writes their rows is `series/service.py` (the single writer),
which `etl/series_link_merge.py` calls for the works merge; every statement names its columns
and both ask whether the tables exist first. Two other places name the tables and never
touch a row themselves: `db/models.py` declares them, and `evals/tables.py` lists both among
the catalog tables the eval snapshot copies (the snapshot tool copies whichever of them the
source database has and records the ones it lacks).
test/integration/test_series_pre_migration_db.py drops both tables and runs an add of a book
and a works-merge dry run and apply.

Locks: creating the tables locks nothing that exists. Adding `work_series`'s foreign key takes
SHARE ROW EXCLUSIVE on `works`, held until this transaction commits: writes to `works` wait
for that long (the tables are new and empty, so it is a moment; estimated, not measured),
reads do not wait. A five-second lock timeout makes a `works` held by a long transaction fail
the migration instead of queueing traffic behind it; the migration is one transaction, so a
failure changes nothing and it can simply be run again.

Order of rollout (ADR-058, docs/runbooks/series-store-rollout.md): back up, migrate prod,
merge, deploy. Between the migration and the deploy the previous revision serves on two
tables it never reads.

Downgrade drops both tables, and with them every stored series and link.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "e1f2a3b4c5d6"
down_revision: str | None = "a4ff97e8b8da"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORDER_DECIDERS: tuple[str, ...] = ("data", "scout", "owner")
LINK_SOURCES: tuple[str, ...] = ("hardcover", "open_library", "title_label", "operator")


def _in(column: str, values: Sequence[str]) -> str:
    return "{} IN ({})".format(column, ", ".join(f"'{value}'" for value in values))


# Every CHECK this migration creates; the ORM models declare the same names and text, and a
# unit test compares the two (autogenerate does not compare CHECK constraints).
CHECKS: dict[str, dict[str, str]] = {
    "series": {
        "ck_series_name": "char_length(name) BETWEEN 1 AND 300",
        "ck_series_match_key": "char_length(match_key) BETWEEN 1 AND 300",
        "ck_series_main_books_count": "main_books_count IS NULL OR main_books_count >= 0",
        "ck_series_order_decided_by": "order_decided_by IS NULL OR " + _in("order_decided_by", ORDER_DECIDERS),
    },
    "work_series": {
        "ck_work_series_source": _in("source", LINK_SOURCES),
        "ck_work_series_agreed_with": "agreed_with IS NULL OR " + _in("agreed_with", LINK_SOURCES),
        "ck_work_series_position": "position IS NULL OR position >= 0",
        "ck_work_series_position_end": "position_end IS NULL OR (position IS NOT NULL AND position_end > position)",
    },
}


def _checks(table: str) -> list[sa.CheckConstraint]:
    return [sa.CheckConstraint(sql, name=name) for name, sql in CHECKS[table].items()]


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")

    op.create_table(
        "series",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("match_key", sa.Text(), nullable=False),
        sa.Column("alias_keys", postgresql.ARRAY(sa.Text()), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("hardcover_series_id", sa.Integer(), nullable=True),
        sa.Column("main_books_count", sa.Integer(), nullable=True),
        sa.Column("order_matters", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("order_decided_by", sa.String(), nullable=True),
        sa.Column("order_decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("order_reason", sa.Text(), nullable=True),
        sa.Column("order_evidence", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("hardcover_series_id", name="uq_series_hardcover_series_id"),
        *_checks("series"),
    )
    op.create_index("ix_series_match_key", "series", ["match_key"])

    op.create_table(
        "work_series",
        sa.Column("work_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("series_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("position", sa.Numeric(7, 2), nullable=True),
        sa.Column("position_end", sa.Numeric(7, 2), nullable=True),
        sa.Column("position_text", sa.Text(), nullable=True),
        sa.Column("is_compilation", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("agreed_with", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("work_id", "series_id"),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"], name="fk_work_series_work_id"),
        sa.ForeignKeyConstraint(["series_id"], ["series.id"], name="fk_work_series_series_id"),
        *_checks("work_series"),
    )
    op.create_index("ix_work_series_series_position", "work_series", ["series_id", "position"])


def downgrade() -> None:
    op.drop_index("ix_work_series_series_position", table_name="work_series")
    op.drop_table("work_series")
    op.drop_index("ix_series_match_key", table_name="series")
    op.drop_table("series")
