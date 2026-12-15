"""GET /api/history?q= — search clause shape and request validation (GH #107)."""

from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from agentic_librarian.api import main as api_main
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID

USER = UUID("00000000-0000-4000-8000-0000000000aa")


def _sql(q: str | None) -> tuple[str, dict]:
    query = api_main._history_filtered_query(Session(), USER, q)
    compiled = query.statement.compile(dialect=postgresql.dialect())
    return str(compiled), compiled.params


def test_no_q_is_scoped_to_user_with_no_search_predicate():
    sql, params = _sql(None)
    assert "reading_history.user_id = %(user_id_1)s" in sql
    assert "ILIKE" not in sql.upper()
    assert USER in params.values()


@pytest.mark.parametrize("blank", ["", "   ", "\t\n "])
def test_blank_q_is_identical_to_no_q(blank):
    assert _sql(blank)[0] == _sql(None)[0]


def test_each_term_is_anded_and_each_term_ors_title_with_author():
    sql, params = _sql("butcher storm")
    upper = sql.upper()
    assert upper.count("ILIKE") == 4  # two terms x (title, author)
    assert upper.count("EXISTS") == 2
    assert "reading_history.user_id" in sql  # scoping survives the search
    assert sql.count("ESCAPE") == 4
    assert {"%butcher%", "%storm%"} <= set(params.values())
    # Per term: (title ILIKE OR EXISTS(author ILIKE)); the two groups are ANDed.
    assert upper.count(" OR ") == 2
    assert "works.title ILIKE" in sql
    assert "authors.name ILIKE" in sql


def test_like_wildcards_in_user_text_are_literal():
    _, params = _sql(r"100%_pure\ ")
    assert r"%100\%\_pure\\%" in params.values()


def test_surrounding_and_repeated_whitespace_split_cleanly():
    _, params = _sql("  a   b ")
    assert {"%a%", "%b%"} <= set(params.values())
    assert not any(isinstance(v, str) and "  " in v for v in params.values())


@pytest.fixture()
def client():
    api_main.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL
    )
    yield TestClient(api_main.app)
    api_main.app.dependency_overrides.pop(get_current_user, None)


def test_overlong_q_is_rejected_in_house_error_shape(client):
    r = client.get("/api/history", params={"q": "x" * 201})
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "query_too_long"
    assert "200" in detail["message"]


def test_q_of_exactly_the_cap_is_accepted(client):
    with patch.object(api_main, "db_manager") as mock_db:
        session = MagicMock()
        mock_db.get_session.return_value.__enter__.return_value = session
        query = session.query.return_value
        for name in ("join", "filter", "options", "order_by", "offset", "limit"):
            getattr(query, name).return_value = query
        query.all.return_value = []
        r = client.get("/api/history", params={"q": "x" * 200})
    assert r.status_code == 200
    assert r.json() == []
