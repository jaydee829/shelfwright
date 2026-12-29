"""GET /api/history?q= — search clause shape and request validation (GH #107)."""

import re
from decimal import Decimal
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


def test_each_term_is_anded_and_each_term_ors_title_with_author_and_series():
    sql, params = _sql("butcher storm")
    upper = sql.upper()
    assert upper.count("ILIKE") == 6  # two terms x (title, author, series)
    assert upper.count("EXISTS") == 4
    # Scoping survives the search: it is ANDed with the terms, not one of their alternatives.
    assert "reading_history.user_id = %(user_id_1)s::UUID AND (works.title ILIKE" in sql
    assert sql.count("ESCAPE") == 6
    assert {"%butcher%", "%storm%"} <= set(params.values())
    # Per term: (title ILIKE OR EXISTS(author ILIKE) OR EXISTS(series ILIKE)); the two groups are ANDed.
    assert upper.count(" OR ") == 4
    assert "works.title ILIKE" in sql
    assert "authors.name ILIKE" in sql
    assert "series.name ||" in sql


def test_a_title_typed_with_its_series_label_is_compared_with_the_series_without_the_brackets():
    """The title is compared as typed: a stored one may hold the label. A series holds no brackets."""
    _, params = _sql("Flame (The Empyrean, #2)")
    values = list(params.values())
    for typed, in_series in (("%(The%", "%The%"), ("%Empyrean,%", "%Empyrean%")):
        assert typed in values
        assert in_series in values


@pytest.mark.parametrize("typed", ["#2", "(#2)", "#2),", "#2;"])
def test_a_number_is_compared_as_a_place_and_not_as_text(typed):
    sql, params = _sql(typed)
    assert "ILIKE" not in sql  # neither the title, nor a series' name, nor an author's
    assert Decimal("2") in params.values()
    assert "work_series.position" in sql
    # In a stored title "#2" must be the whole number: not #20 and not #2.5.
    (pattern,) = (v for v in params.values() if isinstance(v, str) and v.startswith("#"))
    assert re.search(pattern, "Iron Flame (The Empyrean, #2)")
    assert re.search(pattern, "A Box (Foo, #2-4)")
    assert re.search(pattern, "Cinder (Foo, # 2)")
    assert not re.search(pattern, "Mort (Discworld, #20)")
    assert not re.search(pattern, "Slow Regard (Kingkiller, #2.5)")


def test_a_range_is_compared_with_both_its_ends():
    _, params = _sql("#1-3")
    assert {Decimal("1"), Decimal("3")} <= {v for v in params.values() if isinstance(v, Decimal)}


def test_a_volume_is_also_looked_for_in_the_sets_that_hold_it_and_a_place_between_volumes_is_not():
    assert "BETWEEN work_series.position AND work_series.position_end" in _sql("#2")[0]
    assert "BETWEEN" not in _sql("#2.5")[0]


def test_a_number_is_neither_rounded_nor_refused_for_its_length():
    _, params = _sql(f"#2.504 #{'9' * 40}")
    assert {Decimal("2.504"), Decimal("9" * 40)} <= {v for v in params.values() if isinstance(v, Decimal)}


@pytest.mark.parametrize("typed", ["#", "#one", "#1st", "#1.2.3", "2"])
def test_what_is_no_number_of_a_series_is_compared_as_text_as_before(typed):
    _, params = _sql(typed)
    assert list(params.values()).count(f"%{typed}%") == 3  # title, author, series


def test_a_line_copied_from_the_screen_can_be_searched_for():
    """The dot between two series, and the spaces that may not break."""
    assert _sql("City Watch\u00a0#1\u00a0· Discworld\u00a0#8") == _sql("City Watch #1 Discworld #8")
    assert _sql("·")[0] == _sql(None)[0]


@pytest.mark.parametrize("marks", ["(", "()", ",", ";"])
def test_punctuation_alone_does_not_find_every_book_in_a_series(marks):
    sql, params = _sql(marks)
    assert "work_series" not in sql
    assert "%%" not in params.values()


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
