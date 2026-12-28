"""What can be checked without a database about the SQL in the To Read rollout runbook's
post-deploy check (GH #207). The queries are executed against Postgres in
test/integration/test_to_read_rollout_check_db.py; here only their text is inspected."""

from __future__ import annotations

import dataclasses
import re

import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from test.to_read_rollout_sql import drift_queries

QUERIES = dataclasses.asdict(drift_queries())
_WRITES = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|DROP|ALTER|CREATE|GRANT|COPY|CALL|DO)\b", re.IGNORECASE)


def test_the_three_queries_are_the_ones_the_tests_name() -> None:
    """The queries are told apart by position, so each must still be the one its name says."""
    q = drift_queries()
    assert "NOT EXISTS" in q.filed
    assert "JOIN suggestions s ON s.id = t.suggestion_id" in q.resolved_linked
    assert "t.suggestion_id IS NULL" in q.resolved_imports
    assert "s.suggested_at = t.created_at" in q.resolved_imports


@pytest.mark.parametrize("name", QUERIES)
def test_query_is_one_read_only_statement(name: str) -> None:
    sql = QUERIES[name]
    assert sql.strip().upper().startswith("SELECT")
    assert ";" not in sql
    assert _WRITES.search(sql) is None


@pytest.mark.parametrize("name", QUERIES)
def test_query_survives_the_shell_and_sqlalchemy_unchanged(name: str) -> None:
    """The runbook passes the SQL through a single-quoted shell string and then `text()`.
    A single quote would end the shell string. A colon that starts a word would become a
    bind parameter nobody supplies: 'imported:currently-reading' is safe only because a
    letter comes before its colon."""
    sql = QUERIES[name]
    assert "'" not in sql
    assert text(sql).compile(dialect=postgresql.dialect()).params == {}
