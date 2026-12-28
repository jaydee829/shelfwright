"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122). Pure.

The phrases are the ones the model wrote in the trial of 2026-12-28, and the names are the catalog's own.
"""

from __future__ import annotations

from uuid import UUID

import pytest

from agentic_librarian.ideas.phrases import (
    Dictionary,
    Reading,
    Tags,
    fold,
    is_true_story,
    read_kind,
    read_request,
    says_little,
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


def _asked(*phrases: str) -> Reading:
    return read_request(phrases, (), NAMES)


def _avoided(*phrases: str) -> Reading:
    return read_request((), phrases, NAMES)


def _has(reading: Reading, book: Tags) -> bool:
    """Whether a book is known to have all that was asked for."""
    return not reading.lacks_what_is_asked(book) and not reading.not_known_of(book)


# --- words ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("a funny science fiction book", ("humor", "science", "fiction")),
        ("sci-fi", ("science", "fiction")),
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


# --- what was asked for ----------------------------------------------------------------------------------------------


def test_a_book_must_have_every_word_that_names_can_say() -> None:
    reading = _asked("a funny science fiction book")

    assert _has(reading, _book("Science Fiction", "Humor"))
    assert _has(reading, _book("Science Fiction", moods=("Funny",)))  # a mood says it as well as a genre
    assert not _has(reading, _book("Science Fiction", moods=("Dark",)))
    assert not _has(reading, _book("Humor", moods=("Funny",)))
    assert reading.unchecked == ()


def test_popular_science_is_no_science_fiction() -> None:
    assert not _has(_asked("science fiction"), _book("Science", "Fiction", moods=("Dark",)))


def test_a_story_element_says_what_no_genre_does() -> None:
    reading = _asked("a heist in it", "a locked-room mystery")

    assert reading.tropes() == {_id(1), _id(2)}
    assert _has(reading, _book("Mystery", tropes=(1, 2)))
    assert not _has(reading, _book("Mystery", tropes=(1,)))
    assert not _has(reading, _book(tropes=(1, 2)))  # locked in a room, but no mystery


def test_part_of_a_phrase_is_checked_and_the_rest_is_reported() -> None:
    reading = _asked("a twisty thriller")

    assert _has(reading, _book("Thriller"))
    assert not _has(reading, _book("Romance"))
    assert reading.unchecked == ("a twisty thriller",)


@pytest.mark.parametrize("phrase", ["for a long flight", "nowhere to be", "short", "a quick read", "about the sea"])
def test_what_no_name_says_rules_nothing_out_and_is_reported(phrase: str) -> None:
    """ "Short" is about length: one book has it for a mood, and must not be the only one left."""
    reading = _asked(phrase)

    assert _has(reading, _book("Fantasy"))
    assert reading.unchecked == (phrase,)


def test_a_book_named_to_compare_with_is_not_read_as_a_wish() -> None:
    """The title holds "murder" and "war", and the reader asked for neither."""
    reading = _asked("something like The Thursday Murder Club", "similar to War of the Worlds")

    assert reading.wishes == ()
    assert reading.unchecked == ("something like The Thursday Murder Club", "similar to War of the Worlds")


@pytest.mark.parametrize(
    "phrase",
    [
        "a thriller with no romance subplot",
        "a thriller without romance",
        "a romance-free thriller",
        "a thriller that doesn't have any romance",
        "a thriller, minimal romance",
        "a thriller light on romance",
    ],
)
def test_what_an_entry_says_no_to_is_avoided_not_asked_for(phrase: str) -> None:
    """The model writes it under what the reader wants. Read as a wish it would offer romances alone to a
    reader who wants none."""
    reading = _asked(phrase)

    assert reading.has_what_to_avoid(_book("Thriller", "Romance"))
    assert not reading.has_what_to_avoid(_book("Thriller"))
    assert not reading.lacks_what_is_asked(_book("Thriller"))


@pytest.mark.parametrize("phrase", ["no romance", "don't want romance", "romance"])
def test_what_to_avoid_may_itself_say_no(phrase: str) -> None:
    assert _avoided(phrase).has_what_to_avoid(_book("Romance"))
    assert not _avoided(phrase).has_what_to_avoid(_book("Thriller"))


def test_what_is_to_be_avoided_with_a_no_inside_is_not_turned_round() -> None:
    """To avoid "books that are not funny" is to want funny ones."""
    assert not _avoided("books that are not funny").has_what_to_avoid(_book("Humor"))


def test_a_mood_nobody_noted_is_not_known_and_one_that_was_left_out_is_missing() -> None:
    """Nearly half of the catalog has no mood at all. Of the others the moods are a full list."""
    reading = _asked("something light")

    assert _has(reading, _book("Romance", moods=("Lighthearted", "Sad")))
    assert reading.lacks_what_is_asked(_book("Romance", moods=("Sad",)))
    unnoted = _book("Romance")
    assert not reading.lacks_what_is_asked(unnoted)
    assert reading.not_known_of(unnoted) == ("something light",)


def test_a_mood_nobody_noted_does_not_excuse_a_missing_genre() -> None:
    reading = _asked("a funny mystery")

    assert reading.not_known_of(_book("Mystery")) == ("a funny mystery",)
    assert reading.lacks_what_is_asked(_book("Romance"))


@pytest.mark.parametrize(
    ("asked", "avoid", "true_story"),
    [
        (("a true story about the sea",), (), True),
        (("a memoir",), (), True),
        (("a history book",), (), True),
        ((), ("fiction",), True),
        (("non-fiction",), (), True),
        (("a novel about real history",), (), False),
        (("a mystery with some history in it",), (), None),
        (("a wedding novel",), (), False),
        ((), ("non-fiction",), False),
        # Science fiction is not all fiction: to avoid it is not to ask for true stories.
        ((), ("science fiction",), None),
        ((), ("historical fiction",), None),
        (("a heist",), (), None),
    ],
)
def test_whether_it_must_be_true(asked: tuple[str, ...], avoid: tuple[str, ...], true_story: bool | None) -> None:
    assert read_request(asked, avoid, NAMES).true_story is true_story


def test_a_true_story_is_asked_for_and_a_novel_set_in_the_past_is_none() -> None:
    true, novel = _asked("a true story about the sea"), _asked("a novel")

    assert true.unchecked == ("a true story about the sea",)
    assert not true.lacks_what_is_asked(_book("History"))
    assert true.lacks_what_is_asked(_book("History", "Fantasy"))
    assert true.lacks_what_is_asked(_book())  # asked for by the reader, so it has to be known
    assert novel.lacks_what_is_asked(_book("History")) and not novel.lacks_what_is_asked(_book())


@pytest.mark.parametrize(
    ("asked", "avoid"),
    [(("a standalone epic fantasy",), ()), (("epic fantasy", "not another series"), ()), ((), ("a series",))],
)
def test_a_standalone_is_asked_for_in_three_ways(asked: tuple[str, ...], avoid: tuple[str, ...]) -> None:
    reading = read_request(asked, avoid, NAMES)

    assert reading.standalone
    assert not reading.has_what_to_avoid(_book("Fantasy"))
    assert reading.unchecked == ()


def test_the_next_book_of_a_series_is_no_standalone_and_one_series_named_is_not_all_series() -> None:
    assert not _asked("the next in the series").standalone
    named = _avoided("the Marrow Coast series")
    assert not named.standalone and named.unchecked == ("the Marrow Coast series",)


def test_a_closer_name_does_not_stand_for_the_wider_one() -> None:
    reading = _asked("epic fantasy")

    assert _has(reading, _book("Epic Fantasy"))
    assert _has(reading, _book("Epic", "Fantasy"))
    assert not _has(reading, _book("Fantasy"))


# --- what to avoid ------------------------------------------------------------------------------------------------------


def test_every_name_that_holds_the_word_is_avoided() -> None:
    reading = _avoided("romance subplot")

    assert reading.has_what_to_avoid(_book("Dark Romance"))
    assert reading.has_what_to_avoid(_book("Fantasyromance"))  # as some book spells "Fantasy Romance"
    assert reading.has_what_to_avoid(_book("Thriller", tropes=(6,)))
    assert not reading.has_what_to_avoid(_book("Thriller", tropes=(7,)))  # a parent's love
    assert reading.unchecked == ()


def test_a_word_is_a_whole_word() -> None:
    """Else "war" would rule out every book with a warrior."""
    reading = _avoided("war books")

    assert reading.has_what_to_avoid(_book("War")) and reading.has_what_to_avoid(_book(tropes=(3,)))
    assert not reading.has_what_to_avoid(_book("Fantasy", tropes=(5,)))


def test_more_than_the_names_can_say_rules_nothing_out() -> None:
    """ "No explicit romance" is not "no romance": the reader may want a romance."""
    reading = _avoided("explicit romance")

    assert not reading.has_what_to_avoid(_book("Romance"))
    assert reading.unchecked == ("explicit romance",)


def test_names_that_say_a_phrase_only_together_are_avoided_together() -> None:
    reading = _avoided("murder mysteries")

    assert reading.has_what_to_avoid(_book("Mystery", "Murder"))
    assert reading.has_what_to_avoid(_book(tropes=(4,)))
    assert not reading.has_what_to_avoid(_book("Mystery"))


def test_an_empty_request_asks_nothing_of_a_book() -> None:
    reading = read_request(("", "  ", "a book"), ("", "no"), NAMES)

    assert reading == Reading()
    assert _has(reading, _book()) and not reading.has_what_to_avoid(_book("Romance", "War"))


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
        ((), False),
    ],
)
def test_a_true_story_is_told_from_a_novel(genres: tuple[str, ...], true: bool) -> None:
    assert is_true_story(genres) is true


@pytest.mark.parametrize(
    ("kind", "genres", "says"),
    [
        # What the reader of true stories must not be given, and must.
        ("narrative history", ("History",), "same"),
        ("historical biography", ("History",), "same"),
        ("narrative history", ("History", "Fantasy", "Adventure"), "other"),
        ("nature essay collection", ("Fiction",), "other"),
        ("memoir", (), "unknown"),
        ("historical fiction", ("Historical", "Biography"), "other"),
        ("heist novel", ("Nonfiction",), "other"),
        ("alternate history", ("History",), "other"),
        ("popular science", ("Science",), "same"),
        ("true crime", ("True Crime", "Thriller"), "same"),
        ("time travel romance", ("Travel",), "other"),
        # The last word that names a kind is the kind.
        ("science fiction thriller", ("Science Fiction",), "other"),
        ("science fiction thriller", ("Thriller",), "same"),
        ("comic science fiction", ("Science Fiction",), "broadly"),
        ("satirical historical fiction", ("Historical",), "same"),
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
