"""to_read schema (GH #160/#129): the partial unique index is what makes "one active entry
per (user, work)" true under concurrency, so its predicate is pinned here by compiling the
DDL with the Postgres dialect (models are Postgres-only; executed checks are db_integration)."""

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex, CreateTable

from agentic_librarian.db.models import Message, Suggestions, ToRead


def _index(name: str):
    return next(i for i in ToRead.__table__.indexes if i.name == name)


def test_to_read_partial_unique_compiles():
    idx = _index("uq_to_read_active")
    sql = str(CreateIndex(idx).compile(dialect=postgresql.dialect()))

    assert sql.startswith("CREATE UNIQUE INDEX uq_to_read_active ON to_read (user_id, work_id)")
    where = sql.split("WHERE", 1)[1]
    assert "'saved'" in where
    assert "'reading'" in where
    # A resolved entry must never block a fresh save of the same work.
    assert "'finished'" not in where
    assert "'removed'" not in where


def test_to_read_table_ddl_carries_checks_and_fks():
    sql = str(CreateTable(ToRead.__table__).compile(dialect=postgresql.dialect()))

    assert "CONSTRAINT ck_to_read_source CHECK (source IN ('chat', 'reader', 'import'))" in sql
    assert "CONSTRAINT ck_to_read_state CHECK (state IN ('saved', 'reading', 'finished', 'removed'))" in sql
    assert "FOREIGN KEY(user_id) REFERENCES users (id)" in sql
    assert "FOREIGN KEY(work_id) REFERENCES works (id)" in sql
    assert "FOREIGN KEY(suggestion_id) REFERENCES suggestions (id)" in sql


@pytest.mark.parametrize(
    ("column", "nullable"),
    [
        ("user_id", False),
        ("work_id", False),
        ("source", False),
        ("state", False),
        ("created_at", False),
        ("updated_at", False),
        ("suggestion_id", True),
        ("format", True),
        ("started_at", True),
        ("resolved_at", True),
    ],
)
def test_to_read_nullability(column, nullable):
    assert ToRead.__table__.c[column].nullable is nullable


@pytest.mark.parametrize("column", ["started_at", "resolved_at", "created_at", "updated_at"])
def test_to_read_timestamps_are_timezone_aware(column):
    assert ToRead.__table__.c[column].type.timezone is True


@pytest.mark.parametrize(
    ("table", "column"),
    [
        (Suggestions.__table__, "turn_id"),
        (Suggestions.__table__, "because_tropes"),
        (Suggestions.__table__, "because_title"),
        (Suggestions.__table__, "verdict_at"),
        (Suggestions.__table__, "turn_position"),
        (Message.__table__, "turn_id"),
    ],
)
def test_later_pr_columns_are_nullable_without_defaults(table, column):
    """Unused until PR 2/3; they ship now so prod is migrated once. Nullable with no default
    means no existing row is rewritten by the ALTER."""
    col = table.c[column]
    assert col.nullable is True
    assert col.default is None
    assert col.server_default is None


def test_updated_at_has_no_onupdate():
    """updated_at means "last transition the service made". An ORM-level onupdate would also
    fire on a works-merge repoint, which is not a reader action."""
    col = ToRead.__table__.c.updated_at
    assert col.onupdate is None
    assert col.default is not None
