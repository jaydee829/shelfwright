"""How a genre is compared: folded to lower-case ASCII letters and digits (GH #334).

The same fold exists in SQL (`mcp.server._genre_key_sql`); `test_genre_search_db.py` runs both
over the same spellings in CI's Postgres.
"""

from __future__ import annotations

import json

import pytest

from agentic_librarian.etl import tag_maps
from agentic_librarian.etl.genre_match import NOT_A_KIND, asked_genres, genre_key
from agentic_librarian.etl.tag_cleaning import clean_genres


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


def _keys(value: object) -> dict[str, tuple[str, ...]]:
    return {genre.spelled: genre.keys for genre in asked_genres(value)}


def test_asked_genres_are_keyed_once_in_the_order_given() -> None:
    asked = _keys(["History", "history ", "Science Fiction", "sciencefiction", "Biography"])
    assert asked == {"History": ("history",), "Science Fiction": ("sciencefiction",), "Biography": ("biography",)}
    assert list(asked) == ["History", "Science Fiction", "Biography"]


def test_a_genre_that_folds_to_nothing_is_kept_with_no_key() -> None:
    """As a key, the empty text would match every other tag in a non-Latin script."""
    assert _keys(["歴史", "History", "歴史", "История"]) == {"歴史": (), "History": ("history",), "История": ()}


@pytest.mark.parametrize(
    "value",
    [None, [], "", "   ", ["", "  "], [None, 5, {"a": 1}, ["History"]], 5, {"History": 1}, ",", "[]", "[" * 5000],
)
def test_nothing_usable_asks_for_nothing(value: object) -> None:
    assert [genre for genre in asked_genres(value) if genre.keys] == []


def test_entries_that_are_not_text_are_skipped_and_the_rest_are_kept() -> None:
    assert _keys([None, 7, " War "]) == {"War": ("war",)}


# --- what is asked reaches what was stored for the same words ------------------------------------------
#
# A stored tag went through the cleaner, which turns the spellings it knows into one genre
# ("historical fiction" into "Historical"). These are the only results an asked spelling does not
# reach: tags that sit on every kind of book, which it must not widen to.
NOT_REACHED = {
    "young adult fiction": {"Young Adult"},
    "teen young adult": {"Young Adult"},
    "adulte": {"Adult"},
    "fantasy young adult": {"Young Adult"},
}
KNOWN_SPELLINGS = [*tag_maps.ALIAS_MAP, *tag_maps.COMBO_MAP]


@pytest.mark.parametrize("spelling", KNOWN_SPELLINGS)
def test_every_spelling_the_cleaner_knows_reaches_what_it_stores(spelling: str) -> None:
    stored = clean_genres([spelling])
    assert stored, "the cleaner stores nothing for it"
    (asked,) = asked_genres([spelling.title()])
    missed = {tag for tag in stored if genre_key(tag) not in asked.keys}
    assert missed == NOT_REACHED.get(spelling, set())
    assert missed <= set(NOT_A_KIND)
    # And the words themselves, for a tag stored before the cleaner knew them.
    assert asked.keys[0] == genre_key(spelling)
    assert asked.spelled == spelling.title()


def test_the_rule_covers_every_spelling_the_cleaner_knows() -> None:
    assert len(KNOWN_SPELLINGS) == 51 and set(NOT_REACHED) <= set(KNOWN_SPELLINGS)
    # The fold alone reaches few of them, which is why the cleaner is asked.
    by_fold = [s for s in KNOWN_SPELLINGS if {genre_key(tag) for tag in clean_genres([s])} == {genre_key(s)}]
    assert len(by_fold) == 12


def test_a_path_is_asked_for_as_the_cleaner_stores_it() -> None:
    assert _keys(["History / Military / General"]) == {
        "History / Military / General": ("historymilitarygeneral", "military")
    }


@pytest.mark.parametrize("denied", ["Audiobook", "Genre Fiction", "Novels"])
def test_a_spelling_the_cleaner_drops_is_asked_for_as_it_stands(denied: str) -> None:
    assert clean_genres([denied]) == []
    assert _keys([denied]) == {denied: (genre_key(denied),)}


@pytest.mark.parametrize("name", NOT_A_KIND)
def test_a_tag_that_is_no_kind_is_searched_only_when_it_is_asked_for_by_name(name: str) -> None:
    assert _keys([name]) == {name: (genre_key(name),)}


def test_an_alias_reaches_a_tag_that_is_no_kind_when_the_same_request_names_it() -> None:
    assert _keys(["Young Adult Fiction"]) == {"Young Adult Fiction": ("youngadultfiction",)}
    assert _keys(["Young Adult Fiction", "Young Adult"]) == {
        "Young Adult Fiction": ("youngadultfiction", "youngadult"),
        "Young Adult": ("youngadult",),
    }


# --- a list sent as one text ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "History, Biography",
        ["History, Biography"],
        '["History", "Biography"]',
        ['["History", "Biography"]'],
        "[History, Biography]",
        "['History', 'Biography']",
        ("History", "Biography"),
    ],
)
def test_a_list_sent_as_one_text_is_read_as_the_list(value: object) -> None:
    asked = asked_genres(value)
    assert [genre.spelled for genre in asked] == ["History", "Biography"]
    assert [genre.keys[0] for genre in asked] == ["history", "biography"]


def test_a_json_text_keeps_the_letters_it_escapes() -> None:
    text = json.dumps(["Ciencia Ficción"])
    assert "ó" not in text
    assert [genre.spelled for genre in asked_genres(text)] == ["Ciencia Ficción"]


@pytest.mark.parametrize("text", ["History", '"History"', "7 Wonders"])
def test_a_single_text_is_one_genre(text: str) -> None:
    """Iterating it would ask for its letters."""
    (genre,) = asked_genres(text)
    assert genre.keys == (genre_key(text),) and genre.spelled == text.strip('"')


def test_a_stored_tag_with_a_comma_can_still_be_asked_for() -> None:
    """The catalog holds a few ("Gods, Greek"). Each part also looks for the whole, so neither is
    called unknown when the whole is a tag."""
    assert _keys("Gods, Greek") == {"Gods": ("gods", "godsgreek"), "Greek": ("greek", "godsgreek")}
