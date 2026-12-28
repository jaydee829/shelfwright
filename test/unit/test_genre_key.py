"""How a genre is compared: folded to lower-case ASCII letters and digits (GH #334).

The same fold exists in SQL (`mcp.server._genre_key_sql`); `test_genre_search_db.py` runs both
over the same spellings in CI's Postgres.
"""

from __future__ import annotations

import json
import logging

import pytest

from agentic_librarian.etl import genre_match, tag_maps
from agentic_librarian.etl.genre_match import (
    MAX_ASKED_GENRES,
    NOT_A_KIND,
    asked_genres,
    genre_key,
    without_avoided,
)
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


def _passed_over(value: object) -> list[str]:
    return [genre.spelled for genre in asked_genres(value) if genre.passed_over]


def test_asked_genres_are_keyed_once_in_the_order_given() -> None:
    asked = _keys(["History", "history ", "Science Fiction", "sciencefiction", "Biography"])
    assert asked == {"History": ("history",), "Science Fiction": ("sciencefiction",), "Biography": ("biography",)}
    assert list(asked) == ["History", "Science Fiction", "Biography"]


def test_a_genre_named_again_later_keeps_its_first_place_and_spelling() -> None:
    assert list(_keys(["History", "War", "history", "Biography", "WAR"])) == ["History", "War", "Biography"]


def test_a_genre_that_folds_to_nothing_is_kept_with_no_key() -> None:
    """As a key, the empty text would match every other tag in a non-Latin script."""
    assert _keys(["歴史", "History", "歴史", "История"]) == {"歴史": (), "History": ("history",), "История": ()}


@pytest.mark.parametrize(
    "value", [None, [], "", "   ", ["", "  "], [None, 5, {"a": 1}, []], 5, {"History": 1}, ",", "/", "[]", "[[]]"]
)
def test_nothing_usable_asks_for_nothing(value: object) -> None:
    assert asked_genres(value) == ()


def test_entries_that_are_not_text_are_skipped_and_the_rest_are_kept() -> None:
    assert _keys([None, 7, " War "]) == {"War": ("war",)}


# --- what is asked reaches what was stored for the same words ------------------------------------------


@pytest.mark.parametrize("spelling", [*tag_maps.ALIAS_MAP, *tag_maps.COMBO_MAP])
def test_every_spelling_the_maps_know_reaches_what_is_stored_for_it(spelling: str) -> None:
    """Whatever the maps hold: a spelling added to them needs no change here. The one thing not
    reached is a tag that is no kind of book when the map gives another genre beside it."""
    stored = clean_genres([spelling])
    assert stored, "the cleaner stores nothing for it"
    (asked,) = asked_genres([spelling.title()])
    missed = {tag for tag in stored if genre_key(tag) not in asked.keys}
    assert missed == ({tag for tag in stored if tag in NOT_A_KIND} if len(stored) > 1 else set())
    # And the words themselves, for a tag stored before the maps knew them.
    assert asked.keys[0] == genre_key(spelling)
    assert asked.spelled == spelling.title() and not asked.passed_over


@pytest.mark.parametrize(
    ("asked", "keys"),
    [
        # Known spellings, whatever the case and the hyphens.
        ("Historical Fiction", ("historicalfiction", "historical")),
        ("SCI-FI", ("scifi", "sciencefiction")),
        ("Science Fiction Fantasy", ("sciencefictionfantasy", "sciencefiction", "fantasy")),
        # Every other text is looked for as it stands. The cleaner's guesses are for source tags:
        # they would read a wish for no romance as a wish for Romance.
        ("Fiction without romance", ("fictionwithoutromance",)),
        ("Fiction not fantasy", ("fictionnotfantasy",)),
        ("Audiobook", ("audiobook",)),
        ("Genre Fiction", ("genrefiction",)),
        ("7 Wonders", ("7wonders",)),
    ],
)
def test_only_the_maps_turn_a_spelling_into_another_genre(asked: str, keys: tuple[str, ...]) -> None:
    assert _keys([asked]) == {asked: keys}


# --- tags that are no kind of book ------------------------------------------------------------------------


@pytest.mark.parametrize("name", NOT_A_KIND)
def test_a_tag_that_is_no_kind_is_looked_for_when_it_is_the_whole_entry(name: str) -> None:
    assert _keys([name]) == _keys(name) == {name: (genre_key(name),)}
    assert _passed_over([name]) == []


@pytest.mark.parametrize("entry", ["Young Adult,", "/Young Adult", "[Young Adult, ]"])
def test_a_stray_separator_does_not_make_an_entry_a_part(entry: str) -> None:
    assert _keys([entry]) == {"Young Adult": ("youngadult",)} and _passed_over([entry]) == []


def test_a_spelling_stored_only_as_such_a_tag_is_looked_for_there() -> None:
    assert _keys(["Young Adult Fiction"]) == {"Young Adult Fiction": ("youngadultfiction", "youngadult")}
    assert _keys(["Adulte"]) == {"Adulte": ("adulte", "adult")}


def test_such_a_tag_is_not_looked_for_beside_another_genre_of_the_same_spelling() -> None:
    assert _keys(["Fantasy Young Adult"]) == {"Fantasy Young Adult": ("fantasyyoungadult", "fantasy")}


@pytest.mark.parametrize(
    ("entry", "keys", "passed_over"),
    [
        ("Fiction, Historical", {"Historical": ("historical", "fictionhistorical")}, ["Fiction"]),
        ("Juvenile Fiction/Humor", {"Humor": ("humor", "juvenilefictionhumor")}, ["Juvenile Fiction"]),
        (
            "Young Adult Fiction, War",
            {"War": ("war", "youngadultfictionwar")},
            ["Young Adult Fiction"],
        ),
    ],
)
def test_such_a_tag_is_passed_over_as_a_part_of_an_entry(entry: str, keys: dict, passed_over: list[str]) -> None:
    """It would lift every such book. It is marked, so that nobody calls it a genre no book carries."""
    assert _passed_over([entry]) == passed_over
    assert {spelled: found for spelled, found in _keys([entry]).items() if spelled not in passed_over} == keys
    for name in passed_over:
        assert not {"fiction", "youngadult", "juvenilefiction"} & set(_keys([entry])[name])


def test_such_a_tag_named_on_its_own_counts_beside_an_entry_that_holds_it() -> None:
    asked = asked_genres(["Fiction, Historical", "Fiction"])
    assert [(g.spelled, g.passed_over) for g in asked] == [("Fiction", True), ("Historical", False), ("Fiction", False)]
    assert asked[2].keys == ("fiction",)


# --- several genres in one text ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entry", "keys"),
    [
        ("Sci-Fi/Fantasy", {"Sci-Fi": ("scifi", "sciencefiction"), "Fantasy": ("fantasy",)}),
        ("Mystery/Thriller", {"Mystery": ("mystery",), "Thriller": ("thriller",)}),
        ("History / Biography", {"History": ("history",), "Biography": ("biography",)}),
        ("Gods, Greek", {"Gods": ("gods",), "Greek": ("greek",)}),
    ],
)
def test_an_entry_is_split_and_each_part_also_looks_for_the_whole(entry: str, keys: dict) -> None:
    """A stored tag can hold a comma ("Gods, Greek") or be the two words run together."""
    assert _keys([entry]) == _keys(entry) == {part: (*found, genre_key(entry)) for part, found in keys.items()}


@pytest.mark.parametrize(
    "value",
    [
        "History, Biography",
        ["History, Biography"],
        "[History, Biography]",
        "['History', 'Biography']",
        '["History", "Biography"]',
        ['["History", "Biography"]'],
        ("History", "Biography"),
        [["History"], ["Biography"]],
        [["History", ["Biography"]]],
        '[["History"], ["Biography"]]',
        ['[["History", "Biography"]]'],
    ],
)
def test_a_list_however_it_is_sent_is_read_as_the_list(value: object) -> None:
    asked = asked_genres(value)
    assert [genre.spelled for genre in asked] == ["History", "Biography"]
    assert [genre.keys[0] for genre in asked] == ["history", "biography"]


def test_the_entries_of_a_json_list_are_whole_entries() -> None:
    assert _keys('["Fiction", "Historical"]') == {"Fiction": ("fiction",), "Historical": ("historical",)}


def test_a_json_text_keeps_the_letters_it_escapes() -> None:
    text = json.dumps(["Ciencia Ficción"])
    assert "ó" not in text
    assert [genre.spelled for genre in asked_genres(text)] == ["Ciencia Ficción"]


@pytest.mark.parametrize("text", ["History", '"History"'])
def test_a_single_text_is_one_genre(text: str) -> None:
    """Iterating it would ask for its letters."""
    assert _keys(text) == {"History": ("history",)}


# --- the input is bounded ---------------------------------------------------------------------------------


@pytest.mark.parametrize("shape", ["text", "list", "nested", "json"])
def test_at_most_twenty_genres_are_read_and_the_rest_are_counted(
    shape: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    names = [f"Genre {n}" for n in range(10_000)]
    value = {"text": ", ".join(names), "list": names, "nested": [[name] for name in names], "json": json.dumps(names)}
    folded: list[str] = []
    monkeypatch.setattr(genre_match, "genre_key", lambda text: folded.append(text) or genre_key(text))
    caplog.set_level(logging.INFO, logger=genre_match.__name__)

    asked = asked_genres(value[shape])

    assert [genre.spelled for genre in asked] == names[:MAX_ASKED_GENRES] and MAX_ASKED_GENRES == 20
    # Folding the whole text again for each part made this take most of a minute.
    assert len(folded) <= 3 * MAX_ASKED_GENRES and max(len(text) for text in folded) < 20
    (line,) = [record.getMessage() for record in caplog.records]
    assert "10000" in line and "20" in line and "Genre" not in line


def test_twenty_genres_are_read_without_a_word(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=genre_match.__name__)
    assert len(asked_genres([f"Genre {n}" for n in range(20)])) == 20
    assert caplog.records == []


def test_a_text_longer_than_any_genre_is_never_looked_for() -> None:
    long = "x" * 5000
    # Named back to the caller, cut short.
    assert _keys([long, "War"]) == {long[:200]: (), "War": ("war",)}
    # The parts of a long text are; only the whole is not.
    parts = ", ".join(f"Genre {n}" for n in range(100))
    assert _keys(parts)["Genre 3"] == ("genre3",)


@pytest.mark.parametrize("depth", [50, 900, 100_000])
def test_a_deeply_nested_text_does_not_fail_the_search(depth: int) -> None:
    nested = "[" * depth + '"History"' + "]" * depth
    assert [genre.keys for genre in asked_genres(nested)] == [("history",)]


# --- a kind the reader wants to avoid (GH #182) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("wanted", "exclusion"),
    [
        # The exclusion starts with the genre.
        ("Fantasy", "FANTASY"),
        ("Fantasy", "fantasy elements"),
        ("Romance", "Romance-heavy plots"),
        ("Science Fiction", "science fiction setting"),
        ("High Fantasy", "high fantasy setting"),
        ("Grimdark Sagas", "grimdark sagas of any length"),  # a tag no list of ours names
        # The whole exclusion stands in the genre's name.
        ("Fantasy Romance", "romance"),
        ("Hard Science Fiction", "sci-fi"),
        ("Dark Academia", "Dark"),
        # Spellings the maps store as one genre are one, on either side.
        ("Sci-Fi", "science fiction setting"),
        ("Science Fiction", "sci-fi technology"),
        ("Humor", "humour throughout"),
        ("Fantasy", "science fiction & fantasy mashups"),  # stored as both
    ],
)
def test_a_genre_the_exclusion_is_about_is_not_moved_up(wanted: str, exclusion: str) -> None:
    assert without_avoided([wanted, "Travel"], ["gore", exclusion]) == (["Travel"], (wanted,))


@pytest.mark.parametrize(
    ("wanted", "exclusion"),
    [
        # A sub-kind to avoid leaves the kind alone: the reader may well want the rest of it.
        ("Fantasy", "Urban Fantasy"),
        ("Fantasy", "high fantasy setting"),
        ("Mystery", "cozy mystery"),
        ("Science Fiction", "soft science fiction"),
        ("Horror", "body horror"),
        # The exclusion starts with another genre, whose name is longer.
        ("Science", "science fiction"),
        ("Science", "science fiction setting"),
        ("Fantasy", "fantasy romance tropes"),
        ("Dark", "dark romance"),
        ("Space", "space opera"),
        # Not the genre's name.
        ("Fantasy", "phantasy elements"),
        ("War", "warm tone"),
        ("History", "historical setting"),
        ("Science Fiction", "literary fiction"),
        ("Fantasy", ""),
        ("Fantasy", "\u5947\u5e7b"),
    ],
)
def test_other_genres_stay_as_they_were_given(wanted: str, exclusion: str) -> None:
    given = [wanted]
    kept, dropped = without_avoided(given, [exclusion])
    assert kept is given and dropped == ()


def test_of_an_entry_that_names_several_genres_the_others_stay() -> None:
    assert without_avoided(["Fantasy/History", "Horror/War"], ["fantasy"]) == (["History", "Horror/War"], ("Fantasy",))
    assert without_avoided('["Fantasy", "History"]', ["fantasy"]) == (["History"], ("Fantasy",))
    assert without_avoided("Fantasy", ["fantasy"]) == ([], ("Fantasy",))
    # Fiction was passed over beside a genre that says more; left alone it would lift every novel.
    assert without_avoided(["Fiction, Fantasy"], ["fantasy"]) == ([], ("Fantasy",))


@pytest.mark.parametrize("wanted", [None, [], 5, [None, 3]])
def test_what_names_no_genre_is_left_alone(wanted: object) -> None:
    assert without_avoided(wanted, ["fantasy"]) == (wanted, ())
