"""The read-only trial's SQL on the schema BEFORE migration a4ff97e8b8da (CLAUDE.md rule 11).

The owner runs `trial` before the migration, as with the style trial (#218). Its first prod
attempt failed with UndefinedColumn `tropes.status`. Here every statement the trial path
sends with `reviewed=False` is compiled and checked for the review columns; the same paths
are executed against the real pre-migration schema in test_trope_vocabulary_db.py."""

from __future__ import annotations

import re
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from agentic_librarian.etl import trope_vocabulary as tool
from agentic_librarian.trope_vocab import service

REVIEW_COLUMNS = re.compile(r"tropes\.(status|alias_to|decided_by|decided_at|reason|created_at)\b|trope_decisions")


class _Result:
    def __iter__(self):
        return iter(())

    def first(self):
        return None

    def all(self):
        return []

    def scalars(self):
        return iter(())

    def scalar(self):
        return False

    def scalar_one_or_none(self):
        return None


class RecordingSession:
    """Compiles every statement it is sent; answers as an empty catalog would."""

    def __init__(self):
        self.sql: list[str] = []

    def execute(self, statement, *_args, **_kwargs):
        self.sql.append(str(statement.compile(dialect=postgresql.dialect())))
        return _Result()


def test_every_trial_read_on_the_pre_migration_schema_names_no_review_column():
    session = RecordingSession()
    vector = [0.1] * service.EMBEDDING_DIMENSIONS
    service.find_trope(session, "Found Family", reviewed=False)
    tool.read_context(session, "Found Family", description=None, trope_id=uuid4(), vector=vector, reviewed=False)
    tool.sample_existing(session, 5, reviewed=False)
    tool._nearest_any(session, vector, reviewed=False)
    assert len(session.sql) >= 8
    offending = [sql for sql in session.sql if REVIEW_COLUMNS.search(sql)]
    assert offending == []


def test_the_same_reads_after_the_migration_do_filter_on_status():
    session = RecordingSession()
    vector = [0.1] * service.EMBEDDING_DIMENSIONS
    tool.read_context(session, "Found Family", description=None, trope_id=uuid4(), vector=vector)
    tool.sample_existing(session, 5)
    assert sum(1 for sql in session.sql if "tropes.status" in sql) >= 3


def test_the_probe_is_a_column_lookup_not_a_failing_query():
    session = RecordingSession()
    assert service.has_review_columns(session) is False
    (sql,) = session.sql
    assert "information_schema.columns" in sql and "'status'" in sql and "'tropes'" in sql
