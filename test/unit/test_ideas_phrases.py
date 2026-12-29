"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122). Pure.

The phrases are the ones the model wrote in the trial of 2026-12-28, and the names are the catalog's own.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from agentic_librarian.ideas.phrases import (
    Dictionary,
    Tags,
    fold,
    own_names_show_what_is_refused,
    read_kind,
    read_request,
    refusals_missing,
    says_little,
    true_or_novel,
    words,
)

GENRES = {
    "Fantasy": 576,
    "Adventure": 418,
    "Science Fiction": 376,
    "Young Adult": 251,
    "Fiction": 241,
    "Thriller": 198,
    "Mystery": 178,
    "Romance": 171,
    "War": 108,
    "History": 59,
    "Literary": 72,
    "Epic": 44,
    "Humor": 38,
    "Murder": 32,
    "Historical": 27,
    "Dark Romance": 18,
    "Fantasyromance": 10,
    "Fantasy Romance": 23,
    "Epic Fantasy": 8,
    "Light Novels": 7,
    "Retellings": 7,
    "Science": 6,
    "Cozy Fantasy": 6,
    "Psychological Thriller": 5,
    "Psychological": 3,
    "Short Stories": 3,
    "Fairy Tales": 1,
}
MOODS = ("Funny", "Lighthearted", "Dark", "Sad", "Slow Paced", "Short")


def _id(n: int) -> UUID:
    return UUID(int=n)


TROPES = {
    "The Heist / Long Con": _id(1),
    "Locked Room / Siege Situation": _id(2),
    "War as Political Chess / The Unlikely General": _id(3),
    "Murder Mystery Within the Adventure": _id(4),
    "Forbidden Woman Warrior": _id(5),
    "Star-Crossed Romance / Love That Cannot Survive": _id(6),
    "Parental Love as Heroic Motivation": _id(7),
}
NAMES = Dictionary(GENRES, MOODS, TROPES, books=1186)


def _book(*genres: str, moods: tuple[str, ...] = (), tropes: tuple[int, ...] = ()) -> Tags:
    return Tags(frozenset(genres), frozenset(moods), frozenset(_id(n) for n in tropes))


def _known(phrase: str, book: Tags) -> bool:
    """Whether a book is known to have what was asked for."""
    return not read_request([phrase], (), NAMES).not_known_of(book)


def _left_out(phrase: str, book: Tags) -> bool:
    """Whether a book is left out because the reader refuses something."""
    return read_request((), [phrase], NAMES).has_what_is_refused(book)


# --- words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("a funny science fiction book", ("humor", "sciencefiction")),
        ("sci-fi", ("sciencefiction",)),
        ("Cosy Fantasies", ("cozy", "fantasy")),
        ("light-hearted", ("lighthearted",)),
        ("something light", ("lighthearted",)),
        ("a true story", ("nonfiction",)),
        ("non-fiction", ("nonfiction",)),
        ("love stories", ("romance",)),
        ("Comics", ("comic",)),  # a comic BOOK is not what "comic" says
        ("murders", ("murder",)),
        ("Star-Crossed Romance", ("star", "crossed", "romance")),
        ("the plot of a novel", ()),
        ("", ()),
    ],
)
def test_words_are_compared_as_a_reader_means_them(text: str, said: tuple[str, ...]) -> None:
    assert words(text) == said


def test_two_spellings_of_a_name_fold_to_one() -> None:
    assert fold("Small Town Gossip/Community Opposition") == fold("small-town gossip / Community opposition")
    assert fold("Méchant") != fold("Mchant")


# --- what was asked for and refused (which books come back: `test_ideas_requests.py`) ------------------------------------


@pytest.mark.parametrize(
    ("phrase", "book", "known"),
    [
        ("a funny science fiction book", _book("Science Fiction", "Humor"), True),
        ("a funny science fiction book", _book("Science Fiction", moods=("Funny",)), True),  # a mood says it as well
        ("a funny science fiction book", _book("Science Fiction"), False),
        ("science fiction", _book("Science", "Fiction"), False),
        ("a heist in it", _book("Mystery", tropes=(1,)), True),
        ("a locked-room mystery", _book("Mystery", tropes=(2,)), True),
        ("a locked-room mystery", _book(tropes=(2,)), False),
        ("murder mystery", _book(tropes=(4,)), True),  # one story element that holds both words
        ("epic fantasy", _book("Epic Fantasy"), True),
        ("epic fantasy", _book("Epic", "Fantasy"), True),
        ("epic fantasy", _book("Fantasy"), False),
        ("something light", _book(moods=("Lighthearted", "Sad")), True),
        # Nobody noted a mood, or others were noted: either way it is not known, and the book is not left out.
        ("something light", _book("Romance"), False),
        ("something light", _book("Romance", moods=("Sad",)), False),
    ],
)
def test_what_a_book_is_known_to_have(phrase: str, book: Tags, known: bool) -> None:
    assert _known(phrase, book) is known
    assert not read_request([phrase], (), NAMES).contradicts(book)


@pytest.mark.parametrize(
    ("phrase", "book", "left_out"),
    [
        ("romance subplot", _book("Dark Romance"), True),
        ("romance subplot", _book("Fantasyromance"), True),  # as some book spells "Fantasy Romance"
        ("romance subplot", _book("Thriller", tropes=(6,)), True),
        ("romance subplot", _book("Thriller", tropes=(7,)), False),  # a parent's love
        ("war books", _book("War"), True),
        ("war books", _book(tropes=(3,)), True),
        ("war books", _book("Fantasy", tropes=(5,)), False),  # a warrior is no war
        ("murder mysteries", _book("Mystery", "Murder"), True),
        ("murder mysteries", _book(tropes=(4,)), True),
        ("murder mysteries", _book("Mystery"), False),
    ],
)
def test_what_a_name_shows_a_book_to_have(phrase: str, book: Tags, left_out: bool) -> None:
    assert _left_out(phrase, book) is left_out


# --- the kind of book -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("genres", "true"),
    [
        (("History", "War"), True),
        (("Biography & Autobiography",), True),
        (("History", "Thriller"), False),  # a novel set in the past
        (("History", "Science Fiction", "Adventure", "Nonfiction"), True),  # the stray one is the novel's
        (("Science Fiction",), False),
        (("Science", "Philosophy"), True),
        (("Fiction",), False),
        (("Historical", "Romance"), False),
        (("Alternate History",), False),
        (("Young Adult",), None),
        ((), None),
    ],
)
def test_a_true_story_is_told_from_a_novel(genres: tuple[str, ...], true: bool | None) -> None:
    assert true_or_novel(genres) is true


@pytest.mark.parametrize(
    ("kind", "genres", "says"),
    [
        # What the reader of true stories must not be given, and must.
        ("narrative history", ("History",), "same"),
        ("historical biography", ("History",), "same"),
        ("narrative history", ("History", "Fantasy", "Adventure"), "other"),
        ("nature essay collection", ("Fiction",), "other"),
        ("memoir", (), "unknown"),
        ("memoir", ("Humor",), "unknown"),
        ("memoir", ("Young Adult", "Literary"), "unknown"),
        ("historical fiction", ("Historical", "Biography"), "other"),
        ("heist novel", ("Nonfiction",), "other"),
        ("alternate history", ("History",), "other"),
        ("popular science", ("Science",), "same"),
        ("true crime", ("True Crime", "Thriller"), "same"),
        ("time travel romance", ("Travel",), "other"),
        # The last word that names a kind is the kind.
        ("science fiction thriller", ("Science Fiction",), "other"),
        # A second genre counts as well, where the catalog uses its name steadily.
        ("science fiction thriller", ("Thriller",), "broadly"),
        ("science fiction thriller", ("Thriller", "Science Fiction"), "same"),
        ("science fiction comedy", ("Humor",), "broadly"),
        ("psychological thriller", ("Thriller",), "same"),  # three books carry "Psychological"
        ("comic science fiction", ("Science Fiction",), "broadly"),
        ("satirical historical fiction", ("Historical",), "broadly"),
        ("satirical historical fiction", ("Historical", "Humor"), "same"),
        ("cosy fantasy novel", ("Cozy Fantasy", "Fantasy"), "same"),
        ("cosy fantasy novel", ("Fantasy",), "broadly"),
        # Genres that do not tell are no reason to refuse a book.
        ("cosy fantasy novel", ("Fiction",), "unknown"),
        ("cosy fantasy novel", ("Young Adult",), "unknown"),
        ("heist novel", ("Fantasy",), "unknown"),
        ("psychological novel", ("Science Fiction",), "unknown"),  # three books carry it: used at random
        ("literary novel", ("Romance",), "unknown"),  # says how it is written
        ("", ("Romance",), "unknown"),
    ],
)
def test_what_a_books_genres_say_of_an_ideas_kind(kind: str, genres: tuple[str, ...], says: str) -> None:
    assert read_kind(kind, NAMES).of(genres) == says


def test_tags_in_other_scripts_are_not_taken_for_one_another() -> None:
    """They fold to nothing by `genre_key`, all alike."""
    names = Dictionary({"Русская проза": 9, "Фантастика": 9, "科幻小说": 9}, (), {}, books=100)

    assert read_kind("Фантастика", names).of(("Фантастика",)) == "same"
    assert read_kind("Фантастика", names).of(("Русская проза",)) == "other"


def test_a_name_on_more_than_a_fifth_of_all_books_says_little() -> None:
    assert says_little(408, 1186)
    assert not says_little(201, 1186)
    assert not says_little(20, 100)
    assert not says_little(0, 0)


# --- a limit that must hold ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("limits", "asked_for", "avoid", "missing"),
    [
        (["romance"], [], ["romance"], []),
        (["no romance", "Love stories"], [], ["Romance"], []),  # the same thing in other words
        (["romance"], [], [], ["romance"]),
        (["romance"], [], ["explicit romance"], ["romance"]),  # the Analyst made less of it
        (["gore", "romance"], [], ["gore"], ["romance"]),
        (["romance"], ["no romance"], [], []),
        (["romance"], ["romance"], [], ["romance"]),  # a wish for it is no refusal
        (["romance"], ["a thriller with no romance"], [], ["romance"]),  # twice does no harm
        (["romance", "no romance", " "], [], [], ["romance"]),
        (["fiction"], [], ["fiction"], []),
    ],
)
def test_a_limit_the_analyst_dropped_is_found_out(limits, asked_for, avoid, missing) -> None:
    assert refusals_missing(limits, asked_for, avoid) == missing


def test_a_book_brings_names_of_its_own() -> None:
    """The dictionary is five minutes old at most, and the book came in a second ago."""
    brought = {"genres": ["Paranormal Romance"], "moods": ["Gory"], "tropes": {"Fake Dating": _id(99)}}

    def refused(*avoid: str, asked_for: tuple[str, ...] = ()) -> bool:
        return own_names_show_what_is_refused(asked_for, avoid, **brought)

    assert (
        refused("romance")
        and refused("anything gory")
        and refused("fake dating")
        and refused(asked_for=("no romance",))
    )
    assert not refused("horror") and not refused() and not refused(asked_for=("romance",))
