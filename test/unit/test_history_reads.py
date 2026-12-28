"""The statements behind the rating screen and the "second read" label (GH #334, ADR-121),
inspected as Postgres SQL (CLAUDE.md rule 4), and the endpoints' request validation.

Nothing here executes SQL: the app's models are Postgres-only. The statements run for real in
test/integration/test_unrated_books_db.py (CI)."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from agentic_librarian.api import history_reads
from agentic_librarian.api import main as api_main
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID

READER = UUID("00000000-0000-4000-8000-0000000000a1")
WORK = UUID("00000000-0000-4000-8000-0000000000b1")
ENTRY = UUID("00000000-0000-4000-8000-0000000000c1")


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split())


STATEMENTS = {
    "read numbers": history_reads.read_numbers_select(READER, [WORK]),
    "counts": history_reads.rating_counts_select(READER),
    "unrated": history_reads.books_to_rate_select(READER, skipped=False, limit=20, offset=0),
    "skipped": history_reads.books_to_rate_select(READER, skipped=True, limit=20, offset=0),
    "skip": history_reads.skip_update(READER, WORK),
    "unskip": history_reads.unskip_update(READER, WORK),
}


@pytest.mark.parametrize("name", STATEMENTS)
def test_every_statement_reads_or_writes_one_readers_rows_only(name):
    """Each place that names the history table narrows it to the reader, so no path is unscoped."""
    sql = _sql(STATEMENTS[name])
    opens = sql.count("FROM reading_history") + sql.count("UPDATE reading_history")
    assert opens >= 1
    assert sql.count(f"reading_history.user_id = '{READER}'") == opens


def test_a_book_is_rated_when_any_read_of_it_has_a_rating_from_1_to_5():
    """The same reading of a stored rating as the reader profile's (`ranking.valid_rating`): an
    imported 0 is not a rating, so such a book is still asked about."""
    sql = _sql(STATEMENTS["counts"])
    assert (
        "count(*) FILTER (WHERE reading_history.user_rating BETWEEN 1 AND 5) OVER (PARTITION BY editions.work_id)"
    ) in sql


def test_the_page_is_bounded_and_totally_ordered():
    """Equal dates are common (an import that knows only the year), so the id settles them:
    without it a book could be on two pages, or on none."""
    sql = _sql(history_reads.books_to_rate_select(READER, skipped=False, limit=7, offset=14))
    assert sql.endswith("ORDER BY ranked.turn, ranked.date_completed DESC, ranked.id LIMIT 7 OFFSET 14")


def test_the_two_lists_differ_only_in_the_skip():
    unrated, skipped = _sql(STATEMENTS["unrated"]), _sql(STATEMENTS["skipped"])
    assert "WHERE ranked.rating_skipped_at IS NULL" in unrated
    assert skipped == unrated.replace("ranked.rating_skipped_at IS NULL", "ranked.rating_skipped_at IS NOT NULL")


def test_every_rated_book_of_an_author_counts_as_a_turn():
    """Counted per author over all of a rated book's authors, and added to the book's place among the
    author's unrated ones; an author without a rated book has none to add."""
    sql = _sql(STATEMENTS["unrated"])
    assert "rated_by_author AS (SELECT work_contributors.author_id AS author_id, count(*) AS books" in sql
    assert (
        "WHERE work_contributors.role = 'Author' AND books.rated_reads > 0 GROUP BY work_contributors.author_id" in sql
    )
    assert "+ coalesce(rated_by_author.books, 0) AS turn" in sql
    assert "LEFT OUTER JOIN rated_by_author ON rated_by_author.author_id = unrated.author" in sql


def test_rating_a_book_that_was_never_skipped_writes_no_second_row():
    """Every star tap runs this statement; it must touch only rows that carry a skip."""
    assert _sql(STATEMENTS["unskip"]).endswith("AND reading_history.rating_skipped_at IS NOT NULL")


# --- the endpoints' own checks ------------------------------------------------------------------


@pytest.fixture
def client():
    api_main.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL
    )
    yield TestClient(api_main.app)
    api_main.app.dependency_overrides.pop(get_current_user, None)


@pytest.mark.parametrize("query", ["limit=51", "limit=-1", "offset=-1", "limit=many", "skipped=perhaps"])
def test_the_list_refuses_a_page_it_would_not_serve(client, query):
    with patch.object(api_main, "db_manager") as manager:
        assert client.get(f"/api/history/unrated?{query}").status_code == 422
        manager.get_session.assert_not_called()


def test_counts_alone_cost_one_statement(client):
    """`limit=0` is what History asks for its line, on every load and after every rating."""
    with patch.object(api_main, "db_manager") as manager:
        session = manager.get_session.return_value.__enter__.return_value
        session.execute.return_value.one.return_value = MagicMock(rated=4, unrated=1100, skipped=2)
        response = client.get("/api/history/unrated?limit=0")
    assert response.status_code == 200
    assert response.json() == {"rated": 4, "unrated": 1100, "skipped": 2, "books": []}
    assert session.execute.call_count == 1
    session.query.assert_not_called()


def test_a_skip_needs_an_entry_id(client):
    with patch.object(api_main, "db_manager") as manager:
        assert client.post("/api/history/not-an-id/skip-rating").status_code == 422
        manager.get_session.assert_not_called()


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/api/history/unrated"), ("POST", f"/api/history/{ENTRY}/skip-rating")]
)
def test_both_endpoints_require_a_signed_in_reader(method, path):
    assert TestClient(api_main.app).request(method, path).status_code == 401
