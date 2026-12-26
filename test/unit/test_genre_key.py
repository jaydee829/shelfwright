"""How a genre is compared: folded to lower-case ASCII letters and digits (GH #334).

The same fold exists in SQL (`mcp.server._genre_key_sql`); `test_genre_search_db.py` runs both
over the same spellings in CI's Postgres.
"""

from __future__ import annotations

import pytest

from agentic_librarian.etl.genre_match import asked_genres, genre_key


@pytest.mark.parametrize(
    ("spelled", "stored"),
    [
        ("Fantasyromance", "Fantasy Romance"),
        ("science-fiction", "Science Fiction"),
        ("BIOGRAPHY & AUTOBIOGRAPHY", "Biography Autobiography"),
        (" non_fiction ", "Nonfiction"),
        ("LGBTQ+", "Lgbtq"),
    ],
)
def test_spellings_of_one_genre_share_a_key(spelled: str, stored: str) -> None:
    assert genre_key(spelled) == genre_key(stored) != ""


@pytest.mark.parametrize(("one", "other"), [("Historical", "History"), ("Fiction", "Science Fiction")])
def test_different_genres_have_different_keys(one: str, other: str) -> None:
    assert genre_key(one) != genre_key(other)


@pytest.mark.parametrize("text", ["歴史", "История", "", "  ", "&!?"])
def test_a_text_with_no_ascii_letter_or_digit_has_no_key(text: str) -> None:
    assert genre_key(text) == ""


def test_asked_genres_are_keyed_once_in_the_order_given() -> None:
    asked = asked_genres(["History", "history ", "Science Fiction", "sciencefiction", "Biography"])
    assert asked.by_key == {"history": "History", "sciencefiction": "Science Fiction", "biography": "Biography"}
    assert list(asked.by_key) == ["history", "sciencefiction", "biography"]
    assert asked.without_key == ()


def test_a_genre_that_folds_to_nothing_is_kept_apart_and_never_becomes_a_key() -> None:
    asked = asked_genres(["歴史", "History", "歴史", "История"])
    assert asked.by_key == {"history": "History"}
    assert asked.without_key == ("歴史", "История")


@pytest.mark.parametrize(
    "value", [None, [], "", "   ", ["", "  "], [None, 5, {"a": 1}, ["History"]], 5, {"History": 1}]
)
def test_nothing_usable_asks_for_nothing(value: object) -> None:
    asked = asked_genres(value)
    assert asked.by_key == {} and asked.without_key == ()


def test_a_single_text_in_place_of_a_list_is_one_genre() -> None:
    """Iterating it would ask for its letters."""
    assert asked_genres("History").by_key == {"history": "History"}


def test_entries_that_are_not_text_are_skipped_and_the_rest_are_kept() -> None:
    assert asked_genres([None, 7, " War "]).by_key == {"war": "War"}
