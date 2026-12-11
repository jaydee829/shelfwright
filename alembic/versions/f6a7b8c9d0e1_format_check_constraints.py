"""format_check_constraints — the database refuses a book format outside the four (GH #81,
ADR-074).

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-11 00:00:00.000000

NON-DESTRUCTIVE. No row is updated or deleted. Two CHECK constraints are added:
`ck_editions_format_canonical` and `ck_to_read_format_canonical`, each
`format IS NULL OR format IN ('ebook', 'audiobook', 'paperback', 'hardcover')`.

It must run AFTER the format cleanup (docs/runbooks/format-cleanup-81.md). If a row still
holds another value the upgrade refuses before changing anything and names each value and
how many rows hold it; the cleanup tool's dry run then lists those rows by id.

Plain ADD CONSTRAINT, not NOT VALID followed by VALIDATE CONSTRAINT. The two-step form
exists to keep the validating scan out of the ACCESS EXCLUSIVE lock, and it only does that
when the two statements run in separate transactions; Alembic runs a migration in one, so
the lock taken by the ADD would be held through the VALIDATE anyway. The scan itself is not
worth avoiding at this size: about 1,200 rows in `editions` and a few hundred in `to_read`.

The four values are written out here, not imported: a migration describes the schema at one
point in history and must not change when application code does.
test/unit/test_format_check_constraint.py fails if `core/formats.py` moves away from them,
which is the prompt to write the next migration.

Rule 11 note: `etl/format_cleanup.py` is designed for the schema BEFORE this migration. It
uses column-explicit Core tables and does not depend on the constraints either way; its
integration tests drop them to seed the variants it exists to fix.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str | None = "e5f6a7b8c9d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FORMATS: tuple[str, ...] = ("ebook", "audiobook", "paperback", "hardcover")
FORMAT_CHECK = "format IS NULL OR format IN ({})".format(", ".join(f"'{value}'" for value in FORMATS))

# (table, constraint name), in the order they are locked, checked and constrained.
CONSTRAINTS: tuple[tuple[str, str], ...] = (
    ("editions", "ck_editions_format_canonical"),
    ("to_read", "ck_to_read_format_canonical"),
)


def _non_conforming(bind: sa.Connection, table: str) -> list[tuple[str, int]]:
    """(value, row count) for every stored format outside the four. NULL is allowed."""
    formats = sa.table(table, sa.column("format", sa.String))
    statement = (
        sa.select(formats.c.format, sa.func.count())
        .where(formats.c.format.is_not(None), formats.c.format.not_in(FORMATS))
        .group_by(formats.c.format)
        .order_by(sa.func.count().desc(), formats.c.format)
    )
    return [(value, count) for value, count in bind.execute(statement)]


def upgrade() -> None:
    # The previous release is still serving while this runs. If a long transaction holds
    # one of the tables, fail fast (the migration is one transaction and rolls back) rather
    # than queue every request behind us; the operator runs it again.
    op.execute("SET LOCAL lock_timeout = '5s'")
    # Taken before the pre-flight so that what it counts is what the constraint will see: no
    # write can land between the two. It is the lock ADD CONSTRAINT needs anyway.
    op.execute("LOCK TABLE editions, to_read IN ACCESS EXCLUSIVE MODE")

    bind = op.get_bind()
    problems: list[str] = []
    for table, _name in CONSTRAINTS:
        found = _non_conforming(bind, table)
        if found:
            total = sum(count for _value, count in found)
            values = ", ".join(f"{value!r} ({count})" for value, count in found)
            problems.append(f"{table}.format: {total} row(s) outside the four formats: {values}")
    if problems:
        raise RuntimeError(
            "Refusing to add the book format CHECK constraints; nothing was changed. "
            + "; ".join(problems)
            + f". Allowed: {', '.join(FORMATS)}, or NULL. Run the format cleanup "
            "(docs/runbooks/format-cleanup-81.md; its dry run lists each row by id), then run this "
            "migration again."
        )

    for table, name in CONSTRAINTS:
        op.create_check_constraint(name, table, FORMAT_CHECK)


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for table, name in reversed(CONSTRAINTS):
        op.drop_constraint(name, table, type_="check")
