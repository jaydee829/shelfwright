"""work_alternative_titles — other titles a book is known under, added by the owner (GH #373, ADR-136).

Revision ID: b4c5d6e7f8a9
Revises: a3b4c5d6e7f8
Create Date: 2026-12-30 00:00:00.000000

ADDITIVE ONLY. One new table, and nothing else: no existing table gains a column, an index or a
constraint, and no row is read, written or moved.

`work_alternative_titles` holds, per work, the titles it is also known under ("The Final Empire" for
the stored "Mistborn"): the title as written, its fold under the catalog lookup's rule (`title_key`),
where it came from (the owner's reviewed list for now; a works merge and a rename he ordered later),
the reason, and the reviewed report it was applied from (its SHA-256 and location). The primary key
(work_id, title_key) is the rule "one row per folded title per work". The foreign key to `works` has
no ON DELETE action, as `work_series` (ADR-082): a row goes only by a tool that names it in its plan.

Rule 11 (code that runs against the schema BEFORE this revision): nothing on `works` changes and no
model declares a relationship to the new table, so an entity load of a work (the works merge, the
dedup gate) reads what it read. Every reader of the table asks first whether it exists
(`enrichment/alternative_titles.readable`) and, without it, answers as before this revision: the
catalog lookup, `other_works_titled`, and the rename tool's existing operations. Only the rename tool's
"also" lines need it, and refuse without it, naming this revision.
test/integration/test_alternative_titles_db.py takes a database back to `a3b4c5d6e7f8` and runs them.

Locks: CREATE TABLE with a foreign key takes SHARE ROW EXCLUSIVE on `works` for the moment of the
statement; the five-second lock timeout makes a long transaction holding `works` fail the migration
instead of queueing traffic behind it. One transaction: a failure changes nothing.

Order of rollout (ADR-058): back up, migrate prod, merge, deploy. The startup guard refuses the new
code on a database without this revision; between the migration and the deploy the previous revision
serves and never reads the table.

Downgrade drops the table: the alternative titles are lost, and requests under them find nothing
again. The applied reports are the record they can be applied from again.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b4c5d6e7f8a9"
down_revision: str | None = "a3b4c5d6e7f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCES: tuple[str, ...] = ("owner_list", "works_merge", "rename")

# Every CHECK this migration creates; the ORM model declares the same names and text, and a unit test
# compares the two (autogenerate does not compare CHECK constraints).
CHECKS: dict[str, str] = {
    "ck_work_alternative_titles_title": "char_length(title) BETWEEN 1 AND 500",
    "ck_work_alternative_titles_title_key": "char_length(title_key) BETWEEN 1 AND 500",
    "ck_work_alternative_titles_source": "source IN ({})".format(", ".join(f"'{value}'" for value in SOURCES)),
    "ck_work_alternative_titles_report_sha256": "report_sha256 ~ '^[0-9a-f]{64}$'",
}


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.create_table(
        "work_alternative_titles",
        sa.Column("work_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("title_key", sa.Text(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("report_sha256", sa.String(), nullable=False),
        sa.Column("report_location", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("work_id", "title_key"),
        sa.ForeignKeyConstraint(["work_id"], ["works.id"], name="fk_work_alternative_titles_work_id"),
        *(sa.CheckConstraint(sql, name=name) for name, sql in CHECKS.items()),
    )


def downgrade() -> None:
    op.drop_table("work_alternative_titles")
