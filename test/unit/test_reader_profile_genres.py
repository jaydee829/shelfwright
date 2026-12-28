"""The reader profile with rated genres, for genre search (GH #334).

Without `rated_genres` the profile is main's: the made-up `rare_kind` reader's was taken from
main at 12150a2 before this was built and is compared whole, apart from the marks that came after
it (GH #344, `test_reader_profile_dislikes.py`), and Dana's is `test_reader_profile_ranking.py`'s.
"""

from __future__ import annotations

import inspect
import json
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from agentic_librarian.core.user_context import as_user, current_user_id
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile import ranking, reads
from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs, build_profile
from test.reader_profile_fakes import (
    DANA_PROFILE,
    SCALE_FIELDS,
    TAG_FIELDS,
    dana,
    inputs,
    rare_kind,
    without_marks,
)

BEFORE = Path(__file__).resolve().parents[1] / "data" / "reader_profile" / "rare_kind_profile_before_genres.json"
READER = UUID("00000000-0000-4000-8000-0000000000a1")


def _size(profile: dict) -> int:
    return len(json.dumps(profile, ensure_ascii=False))


# --- without rated genres: unchanged ------------------------------------------------------------------


def test_the_profile_without_rated_genres_is_the_one_main_builds() -> None:
    before = json.loads(BEFORE.read_text(encoding="utf-8"))
    built = without_marks(build_profile(inputs(rare_kind())))
    assert built == before
    # Equal as dicts could still differ in order, which the model reads.
    assert json.dumps(built) == json.dumps(before)
    assert build_profile(inputs(dana())) == DANA_PROFILE


# --- with rated genres ----------------------------------------------------------------------------------


def test_the_rare_kind_readers_genres_are_ranked_and_rated_and_every_trope_stays() -> None:
    plain, rated = build_profile(inputs(rare_kind())), build_profile(inputs(rare_kind()), rated_genres=True)

    assert rated["genres"] == [
        {"genre": "History", "books": 21, "liked": 19, "rated_low": 1},
        {"genre": "Adventure", "books": 26, "liked": 3, "rated_low": 20, "disliked": True},
        {"genre": "War", "books": 20, "liked": 6, "rated_low": 13},
        {"genre": "Fantasy", "books": 28, "liked": 0, "rated_low": 24, "disliked": True},
        {"genre": "Science Fiction", "books": 27, "liked": 0, "rated_low": 23, "disliked": True},
        {"genre": "Space", "books": 19, "liked": 0, "rated_low": 16, "disliked": True},
        {"genre": "Nonfiction", "books": 7, "liked": 7, "rated_low": 0},
        {"genre": "Young Adult", "books": 12, "liked": 1, "rated_low": 10, "disliked": True},
    ]
    assert len(rated["tropes"]) == 15
    # Only the genres differ: the larger cap leaves every other list as long as it was.
    assert {k: v for k, v in rated.items() if k != "genres"} == {k: v for k, v in plain.items() if k != "genres"}
    assert ranking.MAX_PROFILE_CHARS < _size(without_marks(rated)) <= ranking.MAX_RATED_GENRES_PROFILE_CHARS


def test_genres_are_ranked_as_tropes_are_but_not_against_the_catalog() -> None:
    """Dana: Mystery on 38 books, 9 liked; Fantasy on 31, 6 liked; Romance on 22, 16 rated low."""
    genres = build_profile(inputs(dana()), rated_genres=True)["genres"]
    assert [entry["genre"] for entry in genres] == ["Mystery", "Fantasy", "Romance"]
    assert all(list(entry) == ["genre", "books", "liked", "rated_low"] for entry in genres[:2])
    assert genres[2] == {"genre": "Romance", "books": 22, "liked": 2, "rated_low": 16, "disliked": True}


def _one_genre_each(genres_by_book: dict) -> ProfileInputs:
    reads_ = [(book, date(2026, 1, 1), None) for book in genres_by_book]
    return ProfileInputs(reads_, [], Catalog({}, 0), genres_by_book, {}, SCALE_FIELDS, TAG_FIELDS)


def test_a_genre_counts_once_a_book_and_unusable_tags_are_left_out() -> None:
    by_book = {
        1: ["War", "War", "", None, 7, "x" * 81],
        2: ["War"],
        3: None,
        # Logged between two of the queries: its genres came back, its read did not.
    }
    given = _one_genre_each(by_book)
    given.genres_by_book[4] = ["War"]
    genres = build_profile(given, rated_genres=True)["genres"]
    assert genres == [{"genre": "War", "books": 2, "liked": 0, "rated_low": 0}]


def test_at_most_eight_rated_genres_are_listed() -> None:
    many = {book: [f"Genre {n}" for n in range(12)] for book in range(3)}
    assert len(build_profile(_one_genre_each(many), rated_genres=True)["genres"]) == 8
    assert len(build_profile(_one_genre_each(many))["genres"]) == 6


# --- the tool ---------------------------------------------------------------------------------------------


@pytest.fixture
def read_as(monkeypatch: pytest.MonkeyPatch):
    """Give the tools a database that answers with a made-up reader."""
    manager = MagicMock()
    monkeypatch.setattr(server, "db_manager", manager)
    monkeypatch.setattr(reads, "load_inputs", lambda _session, _user: inputs(rare_kind()))
    return manager


def test_the_tool_with_genres_returns_the_rated_genres_and_the_plain_one_does_not(read_as: MagicMock) -> None:
    with as_user(READER):
        rated, plain = server.get_reader_profile_with_genres(), server.get_reader_profile()
    assert rated == build_profile(inputs(rare_kind()), rated_genres=True)
    assert json.dumps(plain) == json.dumps(build_profile(inputs(rare_kind())))
    read_as.get_session.return_value.__enter__.return_value.commit.assert_not_called()


def test_the_tool_with_genres_fails_as_the_plain_one_does(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    manager = MagicMock()
    manager.get_session.side_effect = RuntimeError("a private title")
    monkeypatch.setattr(server, "db_manager", manager)
    with as_user(READER):
        assert server.get_reader_profile_with_genres() == server.get_reader_profile()
    assert "a private title" not in caplog.text and "RuntimeError at" in caplog.text
    token = current_user_id.set(None)
    try:
        with pytest.raises(RuntimeError, match="No user identity"):
            server.get_reader_profile_with_genres()
    finally:
        current_user_id.reset(token)


def test_the_tool_with_genres_says_what_its_genres_are_and_changes_nothing_else() -> None:
    plain = inspect.getdoc(server.get_reader_profile)
    rated = inspect.getdoc(server.get_reader_profile_with_genres)
    before, after = (set(text.splitlines()) for text in (plain, rated))
    assert before - after == {"- genres: what they read most, with book counts; not what they liked."}
    assert " ".join(line.strip() for line in rated.splitlines() if line in after - before) == (
        "- genres: the genres they read, each with books, liked and rated_low as for tropes. A genre"
        " read often can stand high although it was rated low: read the counts."
    )
    assert list(inspect.signature(server.get_reader_profile_with_genres).parameters) == []


def test_each_switched_tool_carries_the_name_of_the_one_it_replaces() -> None:
    for name in ("search_internal_database", "get_recommendation_candidates", "get_reader_profile"):
        variant, original = getattr(server, f"{name}_with_genres"), getattr(server, name)
        assert variant.__name__ == name and variant is not original


def test_the_search_tools_describe_target_genres_and_keep_their_own_text() -> None:
    added = (
        ' target_genres: kinds of book the reader wants, as genre tags ("History"). Books carrying one move up;'
        " nothing is removed, and genres alone do not search. in_wanted_genres on a result says whether it"
        " carries one."
    )
    endings = {
        "search_internal_database": added,
        "get_recommendation_candidates": added + " unknown_genres lists genres no book carries.",
    }
    for name, ending in endings.items():
        original, variant = getattr(server, name), getattr(server, f"{name}_with_genres")
        assert inspect.getdoc(variant).startswith(inspect.getdoc(original))
        assert " ".join(inspect.getdoc(variant).split()) == " ".join(inspect.getdoc(original).split()) + ending
        given, before = (inspect.signature(f).parameters for f in (variant, original))
        assert list(given) == [*before, "target_genres"]
        assert given["target_genres"].default is None
        assert {n: (p.default, p.annotation) for n, p in given.items() if n in before} == {
            n: (p.default, p.annotation) for n, p in before.items()
        }


def test_the_switched_tools_are_not_offered_by_the_mcp_server() -> None:
    import asyncio

    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    for name in ("search_internal_database", "get_recommendation_candidates", "get_reader_profile"):
        assert tools[name].description.strip() == server.__dict__[name].__doc__.strip()
        assert "target_genres" not in json.dumps(tools[name].model_dump(mode="json"))
    assert not [name for name in tools if name.endswith("_with_genres")]
