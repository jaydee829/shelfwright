"""Persona files: what loads, and what is refused with the offending field named."""

import tomllib
from datetime import date, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentic_librarian.evals.personas import HistoryEntry, Persona, load_personas, template_email
from agentic_librarian.reader_profile import ranking

_PERSONA = """
key = "{key}"
description = "Reads cosy mysteries and the odd space opera."
likes = ["found family", "village settings"]
dislikes = ["gore"]

[[history]]
title = "The Thursday Murder Club"
author = "Richard Osman"
rating = 5
days_ago = 30
format = "audiobook"

[[history]]
title = "Leviathan Wakes"
author = "James S. A. Corey"
days_ago = 800

[[to_read]]
title = "Legends & Lattes"
author = "Travis Baldree"

[[dismissed]]
title = "American Psycho"
author = "Bret Easton Ellis"
"""


def _write(directory: Path, key: str, body: str | None = None) -> Path:
    path = directory / f"{key}.toml"
    path.write_text(body if body is not None else _PERSONA.format(key=key), encoding="utf-8")
    return path


def _history(**overrides: object) -> dict[str, object]:
    entry: dict[str, object] = {"title": "Dune", "author": "Frank Herbert", "days_ago": 10}
    entry.update(overrides)
    return entry


def _persona(history: list[dict[str, object]]) -> dict[str, object]:
    return {"key": "p", "description": "d", "likes": [], "dislikes": [], "history": history}


def _error_locations(exc: ValidationError) -> list[tuple[object, ...]]:
    return [error["loc"] for error in exc.errors()]


def test_persona_file_round_trip(tmp_path: Path) -> None:
    _write(tmp_path, "cosy_reader")

    personas = load_personas(tmp_path)

    assert list(personas) == ["cosy_reader"]
    persona = personas["cosy_reader"]
    assert persona.description == "Reads cosy mysteries and the odd space opera."
    assert persona.likes == ["found family", "village settings"]
    assert persona.dislikes == ["gore"]
    assert persona.history == [
        HistoryEntry(
            title="The Thursday Murder Club", author="Richard Osman", rating=5, days_ago=30, format="audiobook"
        ),
        HistoryEntry(title="Leviathan Wakes", author="James S. A. Corey", rating=None, days_ago=800, format="ebook"),
    ]
    assert [(b.title, b.author) for b in persona.to_read] == [("Legends & Lattes", "Travis Baldree")]
    assert [(b.title, b.author) for b in persona.dismissed] == [("American Psycho", "Bret Easton Ellis")]


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"rating": 6}, "rating"),
        ({"rating": 0}, "rating"),
        ({"days_ago": -1}, "days_ago"),
        ({"format": "scroll"}, "format"),
    ],
)
def test_bad_history_entry_is_rejected_with_the_field_named(overrides: dict[str, object], field: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([_history(**overrides)]))

    assert ("history", 0, field) in _error_locations(caught.value)


def test_format_spelling_is_canonicalised() -> None:
    persona = Persona.model_validate(_persona([_history(format="Audible Audiobook")]))

    assert persona.history[0].format == "audiobook"


def test_duplicate_history_entry_is_rejected_with_the_field_named() -> None:
    # Same book on the same day, spelled with different case and spacing: the same read twice.
    entries = [_history(), _history(title="  dune ", author="FRANK  HERBERT", format="paperback")]

    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona(entries))

    assert ("history",) in _error_locations(caught.value)
    assert "Dune" in str(caught.value)


def test_a_reread_on_another_day_is_not_a_duplicate() -> None:
    persona = Persona.model_validate(_persona([_history(days_ago=10), _history(days_ago=400)]))

    assert len(persona.history) == 2


@pytest.mark.parametrize("field", ["to_read", "dismissed"])
def test_duplicate_book_reference_is_rejected(field: str) -> None:
    data = _persona([]) | {
        field: [{"title": "Dune", "author": "Frank Herbert"}, {"title": "DUNE", "author": "frank herbert"}]
    }

    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(data)

    assert (field,) in _error_locations(caught.value)


@pytest.mark.parametrize("key", ["Has-Caps", "with space", "", "dash-ed"])
def test_persona_key_must_be_a_plain_identifier(key: str) -> None:
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([]) | {"key": key})

    assert ("key",) in _error_locations(caught.value)


def test_unknown_field_is_rejected() -> None:
    # A typo such as "day_ago" must not silently fall back to a default.
    with pytest.raises(ValidationError) as caught:
        Persona.model_validate(_persona([_history(day_ago=3)]))

    assert ("history", 0, "day_ago") in _error_locations(caught.value)


def test_file_name_must_match_the_key(tmp_path: Path) -> None:
    _write(tmp_path, "file_name", _PERSONA.format(key="other_key"))

    with pytest.raises(ValueError, match="file_name.toml"):
        load_personas(tmp_path)


def test_load_personas_reads_every_toml_file_in_order(tmp_path: Path) -> None:
    _write(tmp_path, "zed")
    _write(tmp_path, "alpha")
    (tmp_path / "README.md").write_text("not a persona\n", encoding="utf-8")

    assert list(load_personas(tmp_path)) == ["alpha", "zed"]


def test_template_email() -> None:
    assert template_email("cosy_reader") == "eval-template+cosy_reader@example.invalid"


def test_template_email_refuses_a_malformed_key() -> None:
    with pytest.raises(ValueError):
        template_email("Bad Key")


def test_readme_example_is_a_valid_persona() -> None:
    readme = Path(__file__).resolve().parents[2] / "evals" / "personas" / "README.md"
    text = readme.read_text(encoding="utf-8")
    example = text.split("```toml\n", 1)[1].split("```", 1)[0]

    persona = Persona.model_validate(tomllib.loads(example))

    assert persona.key == "thriller_no_romance"
    assert [entry.days_ago for entry in persona.history] == [40, 800]


def test_a_persona_file_that_breaks_the_format_is_named_in_the_error(tmp_path: Path) -> None:
    from agentic_librarian.evals.cli_db import describe_error
    from agentic_librarian.evals.personas import PersonaFileError

    (tmp_path / "bad_one.toml").write_text(
        'key = "bad_one"\ndescription = "d"\nlikes = []\ndislikes = []\n[[history]]\ntitle = "T"\nauthor = "A"\n',
        encoding="utf-8",
    )
    with pytest.raises(PersonaFileError) as raised:
        load_personas(tmp_path)
    text = describe_error(raised.value)
    assert text.startswith("PersonaFileError: bad_one.toml: field 'history.0.days_ago'")


def test_a_persona_file_that_is_not_toml_is_named(tmp_path: Path) -> None:
    from agentic_librarian.evals.personas import PersonaFileError

    (tmp_path / "broken.toml").write_text("key = [", encoding="utf-8")
    with pytest.raises(PersonaFileError, match="broken.toml: not valid TOML"):
        load_personas(tmp_path)


# --- the shipped made-up readers --------------------------------------------------------------
# GH #258: eight readers whose ratings carry a signal, or pointedly none. Each test reads the
# persona's history the way the reader profile does (reader_profile/ranking.py), so a persona
# that stops having the habit its file describes fails here, before a paid run measures nothing.

_SHIPPED = Path(__file__).resolve().parents[2] / "evals" / "personas"
_SEEDED_ON = date(2027, 1, 1)


def _profile_books(persona: Persona) -> dict:
    """The persona's books as the reader profile collapses a history: one entry per book."""
    return ranking.collapse_reads(
        ((entry.title, entry.author), _SEEDED_ON - timedelta(days=entry.days_ago), entry.rating)
        for entry in persona.history
    )


def _habits(key: str) -> tuple[dict, float, list, list]:
    books = _profile_books(load_personas(_SHIPPED)[key])
    level = ranking.baseline(books)
    liked = [book for book in books.values() if ranking.is_liked(book.rating, level)]
    low = [book for book in books.values() if ranking.is_rated_low(book.rating, level)]
    return books, level, liked, low


def _rated(books: dict) -> int:
    return sum(1 for book in books.values() if book.rating is not None)


def test_the_shipped_personas_are_fourteen_made_up_readers() -> None:
    from agentic_librarian.evals.constants import REAL_READERS

    personas = load_personas(_SHIPPED)

    assert set(personas) == {
        "book_club_rare_kind",
        "book_club_romantasy",
        "book_club_sff",
        "commute_listener",
        "cradle_midseries",
        "history_rereader",
        "new_reader",
        "rates_all_five",
        "rates_nothing",
        "rates_one_in_ten",
        "sff_omnivore",
        "ten_books",
        "three_to_five",
        "thriller_no_romance",
    }
    assert not set(personas) & set(REAL_READERS)


# Two readers show the fault, each on its own pair of kinds (romantasy rated low and mysteries
# liked; science fiction and fantasy rated low and narrative history liked), so the comparison
# does not rest on one genre pair.
_RATED_LOW_READERS = ("book_club_romantasy", "book_club_sff")


# The rare-kind reader has the same habit; what it likes is rare in the catalog (ADR-108).
@pytest.mark.parametrize("key", [*_RATED_LOW_READERS, "book_club_rare_kind"])
def test_the_book_club_reader_rated_their_most_read_kind_low_and_a_smaller_kind_high(key: str) -> None:
    from agentic_librarian.evals import holdout

    books, level, liked, low = _habits(key)

    assert ranking.basis(len(books), _rated(books)) == ranking.BASIS_RATINGS
    # Every book is inside the baseline's window, so the baseline is the average over all of them.
    assert len(books) <= ranking.BASELINE_WINDOW
    # More books rated low than liked: counting books read points at the kind they did not enjoy.
    assert len(low) > len(liked)
    assert len(low) >= len(books) / 2
    # Their ones and twos are the low ratings and their fours and fives the likes; a three is neither.
    assert {book.rating for book in low} == {1, 2} and {book.rating for book in liked} == {4, 5}
    assert sum(1 for book in books.values() if book.rating == 3) == len(books) - len(low) - len(liked) - (
        len(books) - _rated(books)
    )
    # The hold-out variant hides ten favourites and must leave liked books for the profile to show.
    favourites = [b for b in books.values() if b.rating is not None and b.rating >= holdout.HOLDOUT_MIN_RATING]
    assert len(favourites) - holdout.HOLDOUT_COUNT >= 5
    assert len(favourites) == len(liked)


def test_the_two_book_club_readers_share_no_book() -> None:
    """The second reader stands on a different pair of kinds, so none of its books is the first's."""
    personas = load_personas(_SHIPPED)
    first, second = ({(e.title, e.author) for e in personas[key].history} for key in _RATED_LOW_READERS)

    assert not first & second, sorted(first & second)


def test_the_reader_who_never_rates_has_a_full_history_and_no_rating() -> None:
    books, level, liked, low = _habits("rates_nothing")

    assert _rated(books) == 0 and level == ranking.UNRATED_STARS
    assert ranking.basis(len(books), 0) == ranking.BASIS_READS_ONLY
    assert liked == [] and low == []


def test_the_reader_who_gives_every_book_five_stars_shows_no_like_and_no_dislike() -> None:
    books, level, liked, low = _habits("rates_all_five")

    assert {book.rating for book in books.values()} == {5} and level == 5.0
    assert ranking.basis(len(books), _rated(books)) == ranking.BASIS_RATINGS
    assert liked == [] and low == []
    assert {ranking.rating_modifier(book.rating, level) for book in books.values()} == {1.0}


def test_the_reader_with_ten_books_has_a_thin_profile() -> None:
    persona = load_personas(_SHIPPED)["ten_books"]
    books = _profile_books(persona)

    assert len(persona.history) == len(books) == 10
    assert ranking.basis(len(books), _rated(books)) == ranking.BASIS_THIN


def test_the_reader_who_uses_three_to_five_has_their_threes_read_as_low() -> None:
    books, level, liked, low = _habits("three_to_five")

    assert _rated(books) == len(books)
    assert {book.rating for book in books.values()} == {3, 4, 5}
    assert ranking.basis(len(books), _rated(books)) == ranking.BASIS_RATINGS
    assert ranking.UNRATED_STARS < level < 5
    # Against their own level a three is a disappointment and a five a favourite; a four is neither.
    assert {book.rating for book in low} == {3} and {book.rating for book in liked} == {5}
    assert len(low) == sum(1 for book in books.values() if book.rating == 3)
    assert len(liked) == sum(1 for book in books.values() if book.rating == 5)


def test_the_reader_who_rates_one_book_in_ten_rated_only_books_they_liked() -> None:
    books, level, liked, low = _habits("rates_one_in_ten")

    assert len(books) == 10 * _rated(books)
    # Too few ratings for the profile to rest on them, yet each one still counts as a like.
    assert ranking.basis(len(books), _rated(books)) == ranking.BASIS_READS_ONLY
    assert len(liked) == _rated(books) and low == []
    assert ranking.UNRATED_STARS < level < ranking.UNRATED_STARS + ranking.LIKED_MARGIN


@pytest.mark.parametrize(
    "key",
    [
        "book_club_rare_kind",
        "book_club_romantasy",
        "book_club_sff",
        "rates_all_five",
        "rates_nothing",
        "rates_one_in_ten",
        "ten_books",
        "three_to_five",
    ],
)
def test_a_new_persona_names_only_books_an_earlier_made_up_persona_already_names(key: str) -> None:
    """A persona may only name books the catalog snapshot holds, and no test can ask the catalog.
    The six personas shipped with the first eval were seeded against it, which allows at most 5%
    of a history to be missing, so the books they name are the ones this repository has
    evidence for; the new personas draw on those, spelled the same. Seeding is still the check."""
    earlier = (
        "commute_listener",
        "cradle_midseries",
        "history_rereader",
        "new_reader",
        "sff_omnivore",
        "thriller_no_romance",
    )
    personas = load_personas(_SHIPPED)
    known = {
        (book.title, book.author)
        for name in earlier
        for book in (*personas[name].history, *personas[name].to_read, *personas[name].dismissed)
    }

    named = {(entry.title, entry.author) for entry in personas[key].history}

    assert named <= known, sorted(named - known)
    assert not personas[key].to_read and not personas[key].dismissed


_EARLIER = (
    "commute_listener",
    "cradle_midseries",
    "history_rereader",
    "new_reader",
    "sff_omnivore",
    "thriller_no_romance",
)


@pytest.mark.parametrize(
    "key",
    [
        "book_club_rare_kind",
        "book_club_romantasy",
        "book_club_sff",
        "rates_all_five",
        "rates_nothing",
        "rates_one_in_ten",
        "ten_books",
        "three_to_five",
    ],
)
def test_a_new_personas_ratings_and_dates_are_its_own(key: str) -> None:
    """The new personas borrow their books from the earlier ones, and only their books: no read
    carries the rating or the date an earlier persona gives the same book. The one exception is
    the reader who gives every book five stars, whose rating is the habit under test."""
    personas = load_personas(_SHIPPED)
    ratings: dict[tuple[str, str], set[int]] = {}
    dates: dict[tuple[str, str], set[int]] = {}
    for name in _EARLIER:
        for entry in personas[name].history:
            dates.setdefault((entry.title, entry.author), set()).add(entry.days_ago)
            if entry.rating is not None:
                ratings.setdefault((entry.title, entry.author), set()).add(entry.rating)

    history = personas[key].history
    same_date = [e.title for e in history if e.days_ago in dates.get((e.title, e.author), set())]
    same_rating = [e.title for e in history if e.rating in ratings.get((e.title, e.author), set())]

    assert same_date == []
    if key == "rates_all_five":
        assert {e.rating for e in history} == {5}
    else:
        assert same_rating == []
