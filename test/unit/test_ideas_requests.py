"""What a reader asks for and refuses, by the books that come back (GH #347, ADR-122).

Every book of the made-up shelf matches the idea equally well, so a book is missing only because of the
request. "Offered" is among the good matches. A book that is neither offered nor left out is one of which it is
not known whether it has what was asked for: it may be named among the nearest, with a note.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import NamedTuple

import pytest

from agentic_librarian.ideas import search
from agentic_librarian.ideas.phrases import ToCheck
from test.unit.ideas_harness import Book, Library, brainstorm, idea, searcher

HEIST, CREW, MASK = "The Heist / Long Con", "Assembling the Crew", "The Masquerade"

SHELF = {
    "Romance": ("Romance",),
    "Dark Romance": ("Dark Romance",),
    "Horror": ("Horror",),
    "War": ("War",),
    "Thriller": ("Thriller",),
    "Fantasy": ("Fantasy",),
    "Comedy": ("Humor",),
    "Mystery": ("Mystery",),
    "Murder Mystery": ("Mystery", "Murder"),
    "Space Story": ("Science Fiction",),
    "Popular Science": ("Science", "Nonfiction"),
    "Memoir": ("Memoir",),
    "Chronicle": ("History",),
    "Novel of the Past": ("History", "Fiction"),
    "What If": ("Alternate History", "Fiction"),
    "Untagged": (),
}
TRUE_STORIES = {"Popular Science", "Memoir", "Chronicle"}
ALL = set(SHELF)


class Outcome(NamedTuple):
    """What became of the shelf: the good matches, the books left out, and what is still to be checked."""

    offered: set[str]
    left_out: set[str]
    to_check: tuple[ToCheck, ...]


@pytest.fixture
def request_books(monkeypatch: pytest.MonkeyPatch):
    """``request_books(asked_for=..., avoid=...)`` asks the shelf, with every book returned that may be."""
    monkeypatch.setattr(search, "GOOD_PER_IDEA", 99)
    monkeypatch.setattr(search, "NEAREST_PER_IDEA", 99)
    monkeypatch.setattr(search, "CHECKED_NEAREST", 99)
    monkeypatch.setattr(search, "MATCHES_NEEDED", 99)
    # An idea of a novel's kind would leave out the true stories by itself, and the other way round.
    monkeypatch.setattr(search, "read_kind", lambda *_: SimpleNamespace(of=lambda _genres: "unknown"))
    ask = searcher(monkeypatch)
    left_out: dict = {}

    def run(
        shelf: dict[str, tuple[str, ...]] = SHELF, *, moods: dict | None = None, tropes: dict | None = None, **request
    ) -> Outcome:
        books = [
            Book(title, (HEIST, CREW, *(tropes or {}).get(title, ())), genres=genres) for title, genres in shelf.items()
        ]
        for book in books:
            book.moods = (moods or {}).get(book.title, ())
        answer = ask(Library(books), brainstorm(idea(HEIST, CREW, MASK), **request))
        result = answer.ideas[0]
        left_out.update(result.left_out)
        offered = {book.title for book in result.good}
        near = {book.title for book in result.nearest}
        assert all(book.not_known for book in result.nearest)
        return Outcome(offered, set(shelf) - offered - near, answer.to_check)

    run.why = left_out  # the reasons the search gave for the books it left out, by count
    return run


# --- a refusal is a promise -------------------------------------------------------------------------------------------

ROMANCES = {"Romance", "Dark Romance"}


@pytest.mark.parametrize(
    "avoid",
    [
        ["romance", "horror"],
        ["romance or horror"],
        ["romance and horror"],
        ["romance, horror"],
        ["romance/horror"],
        ["romance nor horror"],
        ["romance, no horror"],
        ["no romance, and no horror please"],
        ["neither romance nor horror"],
        ["don't want any romance or horror"],
        ["romance", "anything but horror"],
        ["romance", "any genre but horror"],
    ],
)
def test_every_thing_refused_leaves_its_books_out(request_books, avoid) -> None:
    outcome = request_books(avoid=avoid)

    assert outcome.left_out == {*ROMANCES, "Horror"}
    assert outcome.offered == ALL - outcome.left_out


@pytest.mark.parametrize("asked", ["no romance or horror", "without romance or horror", "neither romance nor horror"])
def test_a_refusal_under_what_was_asked_for_reaches_every_thing_joined_by_or(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == {*ROMANCES, "Horror"} and outcome.offered == ALL - outcome.left_out


@pytest.mark.parametrize(
    "asked",
    [
        "no romance",
        "no romance subplot at all",
        "without romance",
        "zero romance",
        "minimal romance",
        "little romance",
        "with very little romance",
        "as little romance as possible",
        "light on romance",
        "skip the romance",
        "cannot have romance",
        "don’t like romance",
        "doesn't have any romance",
        "anything but romance",
        "something other than romance",
        "a break from romance",
        "anything except romance",
        "non-romance books",
        "something away from romance",
    ],
)
def test_a_refusal_is_never_read_as_a_wish(request_books, asked) -> None:
    """Read as a wish it returned romances alone to a reader who wants none."""
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == ROMANCES and outcome.offered == ALL - ROMANCES
    assert outcome.to_check == (ToCheck(asked, refused=True, names_say="all"),)


@pytest.mark.parametrize(
    "asked",
    [
        "leave romance out",
        "tired of romance",
        "any genre but romance",
        "can't stand romance",
        "the opposite of romance",
        "enough romance for now",
        "hates romance",
        "a romance-free book",
        "romance free",
        "fewer romances",
    ],
)
def test_a_refusal_we_cannot_place_offers_no_romances_and_is_handed_on(request_books, asked) -> None:
    """What is refused may stand before the word that refuses it. Nothing is made of the entry."""
    outcome = request_books(asked_for=[asked])

    assert outcome.offered == ALL
    assert [(check.said, check.names_say) for check in outcome.to_check] == [(asked, "nothing")]


@pytest.mark.parametrize("asked", ["romance is a no-go", "romance is not for me", "romance: none"])
def test_what_stands_before_a_refusal_may_be_the_thing_refused(request_books, asked) -> None:
    """So it leaves nothing out, and no book is known to be what was asked for."""
    outcome = request_books(asked_for=[asked])

    assert (outcome.offered, outcome.left_out) == (set(), set())
    assert outcome.to_check == (ToCheck(asked, True, "nothing"),)


@pytest.mark.parametrize("asked", ["a thriller with no romance", "a thriller, minimal romance", "funny but no romance"])
def test_a_wish_beside_a_refusal_is_not_read_and_so_not_known_of_any_book(request_books, asked) -> None:
    """A fantasy was a good match for "a thriller with no romance", and nothing said that nobody had looked."""
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == ROMANCES and outcome.offered == set()
    assert outcome.to_check == (ToCheck(asked, True, "part"),)


@pytest.mark.parametrize("asked", ["a novel with no romance", "a quirky book without romance"])
def test_a_wish_beside_a_refusal_that_no_name_could_say_costs_no_match(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.offered == ALL - ROMANCES and outcome.to_check == (ToCheck(asked, True, "part"),)


def test_a_refusal_the_analyst_wrote_as_a_wish_in_the_first_look_of_the_critic_leaves_only_war_out(
    request_books,
) -> None:
    """GH #360, first look of the Critic's step: "non-war books" was read as a wish for war, so no book of ours could
    be a good match, war being refused, and the reader got the web's two finds alone."""
    asked = ["non-war books", "fresh fiction away from military or historical war conflicts"]
    outcome = request_books(asked_for=asked, avoid=["war", "military conflict"])

    assert outcome.left_out == {"War"} and outcome.offered == ALL - {"War"}
    assert [check.refused for check in outcome.to_check] == [True, True, True, True]
    assert outcome.to_check[0] == ToCheck("non-war books", True, "all")


@pytest.mark.parametrize("asked", ["a non-romance mystery", "a non‑romance mystery"])
def test_a_wish_beside_a_non_refusal_is_read_and_the_name_is_held(request_books, asked) -> None:
    """Second review of PR #388: "a non-romance mystery" asks for a mystery and refuses romance."""
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == ROMANCES and outcome.offered == {"Mystery", "Murder Mystery"}
    assert outcome.to_check == (ToCheck(asked, True, "all"),)


@pytest.mark.parametrize("asked", ["running away from home", "a quiet life away from the city", "non-human narrator"])
def test_what_only_looks_like_a_refusal_leaves_no_book_out(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == set() and not outcome.to_check[0].refused


def test_what_follows_a_refusal_and_may_be_a_wish_hides_nothing(request_books) -> None:
    """ "No romance, set in the war": the war may be wanted. The entry goes on whole."""
    outcome = request_books(asked_for=["no romance, set in the war"])

    assert outcome.left_out == ROMANCES and "War" in outcome.offered
    assert outcome.to_check == (ToCheck("no romance, set in the war", True, "part"),)


@pytest.mark.parametrize(
    "avoid",
    ["books that are not funny", "anything without humour", "comedy without heart", "comedies like Bridget Jones"],
)
def test_a_narrower_refusal_hides_nothing_and_is_handed_on(request_books, avoid) -> None:
    """To avoid books that are NOT funny is to want funny ones."""
    outcome = request_books(avoid=[avoid])

    assert outcome.offered == ALL
    assert outcome.to_check == (ToCheck(avoid, True, "nothing"),)


def test_every_refusal_is_handed_on_whatever_the_names_could_say(request_books) -> None:
    """One odd name is no proof, and nearly half of the catalog has no mood noted at all."""
    avoid = ["romance", "nothing sad", "explicit romance", "romance or clowns", "a book by my uncle"]

    outcome = request_books(avoid=avoid, moods={"Horror": ("Sad",), "Thriller": ("Funny",)})

    assert outcome.left_out == {*ROMANCES, "Horror"}
    assert outcome.to_check == (
        ToCheck("romance", True, "all"),
        ToCheck("nothing sad", True, "all"),
        ToCheck("explicit romance", True, "nothing"),
        ToCheck("romance or clowns", True, "part"),
        ToCheck("a book by my uncle", True, "nothing"),
    )


def test_two_things_that_are_one_name_are_refused_as_one(request_books) -> None:
    shelf = {"Chase": ("Cat and Mouse",), "Cat Book": ("Cat",), "Both": ("Crime",), "Rest": ("Crime Thriller",)}

    # "Cat" is a name of its own and "mouse" is none, so this is the chase.
    assert request_books(shelf, avoid=["cat and mouse"]).left_out == {"Chase"}


def test_a_name_that_holds_both_does_not_stand_for_either(request_books) -> None:
    """ "Romantasy" says "romance and fantasy" in one word. Who refuses both wants neither."""
    shelf = {**SHELF, "Dragon Kiss": ("Romantasy",)}

    outcome = request_books(shelf, avoid=["romance and fantasy"])

    assert outcome.left_out == {*ROMANCES, "Fantasy", "Dragon Kiss"}


@pytest.mark.parametrize(
    "request_", [{"asked_for": ["a standalone"]}, {"asked_for": ["not another series"]}, {"avoid": ["a series"]}]
)
def test_a_standalone_is_asked_for_in_three_ways(monkeypatch, request_) -> None:
    library = Library([Book("Alone", (HEIST, CREW)), Book("Part One", (HEIST, CREW), series=("Coast", 1))])

    answer = searcher(monkeypatch)(library, brainstorm(idea(HEIST, CREW, MASK), **request_))

    assert [book.title for book in (*answer.ideas[0].good, *answer.ideas[0].nearest)] == ["Alone"]
    # A book can be in a series that nobody has linked it to.
    assert [check.names_say for check in answer.to_check] == ["part"]


def test_one_series_refused_by_its_name_is_not_every_series(monkeypatch) -> None:
    library = Library([Book("Part One", (HEIST, CREW), series=("Coast", 1))])

    answer = searcher(monkeypatch)(library, brainstorm(idea(HEIST, CREW, MASK), avoid=["the Marrow Coast series"]))

    assert [book.title for book in answer.ideas[0].good] == ["Part One"]
    assert answer.to_check == (ToCheck("the Marrow Coast series", True, "nothing"),)


def test_an_empty_request_asks_nothing(request_books) -> None:
    outcome = request_books(asked_for=["", "  "], avoid=[""])

    assert outcome == Outcome(ALL, set(), ())
    assert request_books(asked_for=["a book"], avoid=["nothing"]).offered == ALL


def test_no_science_is_not_no_science_fiction(request_books) -> None:
    assert request_books(avoid=["science"]).left_out == {"Popular Science"}
    assert request_books(avoid=["science fiction"]).left_out == {"Space Story"}


# --- a wish ranks and informs, it does not hide -------------------------------------------------------------------------


def test_a_rare_name_makes_no_other_book_known_to_lack_it(request_books) -> None:
    """ "Murder" is on 32 books of the catalog and "Mystery" on 178: *Death on the Nile* has the second alone."""
    outcome = request_books(asked_for=["a murder mystery"])

    assert outcome.offered == {"Murder Mystery"} and outcome.left_out == set()


@pytest.mark.parametrize(
    ("asked", "name"),
    [("political intrigue", "Power Vacuum and Political Intrigue"), ("a detective story", "The Hardboiled Detective")],
)
def test_a_name_that_holds_the_words_meets_a_wish(monkeypatch, asked, name) -> None:
    library = Library(
        [Book("Odd", (HEIST, CREW, asked)), Book("Court", (HEIST, CREW, name)), Book("Rest", (HEIST, CREW))]
    )

    result = searcher(monkeypatch)(library, brainstorm(idea(HEIST, CREW, MASK), asked_for=[asked])).ideas[0]

    assert {book.title for book in result.good} == {"Odd", "Court"} and result.left_out == {}


def test_a_thing_that_only_longer_names_hold_is_refused_and_wished_for_by_them(monkeypatch) -> None:
    """No name of the catalog says "ghost" and nothing else."""
    library = Library(
        [Book("Haunted", (HEIST, CREW, "The Ghost as Active Agent")), Book("Machine", (HEIST, CREW, MASK))]
    )
    ask = searcher(monkeypatch)

    refused = ask(library, brainstorm(idea(HEIST, CREW, "x"), avoid=["ghosts"]))
    wished = ask(library, brainstorm(idea(HEIST, CREW, "x"), asked_for=["ghosts"]))

    assert [book.title for book in refused.ideas[0].good] == ["Machine"]
    assert [book.title for book in wished.ideas[0].good] == ["Haunted"]
    assert refused.to_check == (ToCheck("ghosts", True, "all"),)


@pytest.mark.parametrize("asked", ["mystery or thriller", "a mystery, or a thriller", "thriller/mystery"])
def test_either_of_two_wishes_will_do(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.offered == {"Mystery", "Murder Mystery", "Thriller"} and outcome.left_out == set()


@pytest.mark.parametrize("asked", ["short or funny", "a novel or a memoir", "a standalone or a thriller"])
def test_an_or_with_a_side_no_name_can_say_is_handed_on(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.offered == ALL and outcome.to_check == (ToCheck(asked, False, "nothing"),)


@pytest.mark.parametrize("asked", [["funny", "mystery"], ["funny, a mystery"], ["funny and a mystery"]])
def test_all_of_several_wishes_must_be_known(request_books, asked) -> None:
    shelf = {**SHELF, "Comic Mystery": ("Humor", "Mystery")}

    outcome = request_books(shelf, asked_for=asked)

    assert outcome.offered == {"Comic Mystery"} and outcome.left_out == set()


def test_a_length_is_no_mood_though_one_book_is_tagged_so(request_books) -> None:
    outcome = request_books(asked_for=["a short one"], moods={"Horror": ("Short",)})

    assert outcome.offered == ALL and outcome.to_check == (ToCheck("a short one", False, "nothing"),)


def test_what_no_name_says_changes_nothing_and_is_handed_on(request_books) -> None:
    outcome = request_books(asked_for=["for a long flight", "a twisty thriller"])

    assert outcome.offered == {"Thriller"} and outcome.left_out == set()
    assert outcome.to_check == (
        ToCheck("for a long flight", False, "nothing"),
        ToCheck("a twisty thriller", False, "part"),
    )


@pytest.mark.parametrize("asked", ["something like Romance and Fantasy", "funny, like The Thursday Murder Club"])
def test_a_book_named_to_compare_with_is_no_wish_whatever_its_title_says(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.offered == ALL and outcome.to_check == (ToCheck(asked, False, "nothing"),)


# --- true stories and novels ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "asked", [["novel"], ["a novel about real history"], ["a wedding novel"], ["a mystery novel"], ["science fiction"]]
)
def test_a_novel_asked_for_leaves_out_true_stories_and_nothing_else(request_books, asked) -> None:
    assert request_books(asked_for=asked).left_out == TRUE_STORIES


@pytest.mark.parametrize("asked", [["a true story"], ["non-fiction"], ["a memoir"], ["a true story about the sea"]])
def test_a_true_story_asked_for_leaves_out_what_is_known_to_be_a_novel(request_books, asked) -> None:
    outcome = request_books(asked_for=asked)

    assert outcome.left_out == ALL - TRUE_STORIES - {"Untagged", "War", "Comedy"}
    assert outcome.offered == ({"Memoir"} if asked == ["a memoir"] else TRUE_STORIES)


def test_a_mystery_among_journalists_is_no_true_story(request_books) -> None:
    assert request_books(asked_for=["a journalism mystery"]).left_out == set()


@pytest.mark.parametrize("asked", [["novel", "real history"], ["real history", "novel"]])
def test_history_beside_a_novel_is_a_subject(request_books, asked) -> None:
    outcome = request_books(asked_for=asked)

    assert outcome.offered == {"Novel of the Past"}
    assert outcome.left_out == TRUE_STORIES


@pytest.mark.parametrize("asked", ["alternate history", "a town with a dark history", "history"])
def test_the_word_history_does_not_ask_for_true_stories_alone(request_books, asked) -> None:
    outcome = request_books(asked_for=[asked])

    assert outcome.left_out == set()
    if asked == "alternate history":
        assert outcome.offered == {"What If"}


@pytest.mark.parametrize("asked", [["novel", "a true story"], ["a true story", "novel"]])
def test_a_novel_and_a_true_story_at_once_is_not_for_us_to_settle(request_books, asked) -> None:
    outcome = request_books(asked_for=asked)

    assert outcome.offered == ALL
    assert outcome.to_check == tuple(ToCheck(said, False, "nothing") for said in asked)


@pytest.mark.parametrize("request_", [{"avoid": ["fiction"]}, {"avoid": ["novels"]}, {"asked_for": ["no fiction"]}])
def test_to_refuse_fiction_is_to_ask_for_true_stories(request_books, request_) -> None:
    outcome = request_books(**request_)

    assert outcome.offered == TRUE_STORIES and outcome.left_out == ALL - TRUE_STORIES - {"Untagged", "War", "Comedy"}
    assert [check.names_say for check in outcome.to_check] == ["all"]


def test_to_refuse_nonfiction_leaves_out_every_true_story_and_what_is_tagged_so(request_books) -> None:
    """By the tag "Nonfiction" alone, 19 of the 57 known true stories were left out."""
    shelf = {**SHELF, "Odd": ("Juvenile Nonfiction", "Fantasy")}

    outcome = request_books(shelf, avoid=["non-fiction"])

    assert outcome.left_out == {*TRUE_STORIES, "Odd"} and outcome.offered == ALL - TRUE_STORIES - {
        "Untagged",
        "War",
        "Comedy",
    }


def test_no_historical_fiction_is_not_no_fiction(request_books) -> None:
    assert request_books(avoid=["historical fiction"]).offered == ALL


@pytest.mark.parametrize("misread", ["non war books", "non -war books", "war books"])
def test_a_wish_misread_as_needing_a_refused_name_leaves_only_that_name_out(request_books, misread) -> None:
    """The guard of PR #388: the run's entries with the wish misread. A refused name is never what a good match must
    have; the wish's other names still count."""
    asked = [misread, "fresh fiction away from military or historical war conflicts"]
    outcome = request_books(asked_for=asked, avoid=["war"])

    assert outcome.left_out == {"War"} and outcome.offered == ALL - {"War"}


def test_the_other_names_of_a_wish_still_count_beside_a_refused_one(request_books) -> None:
    outcome = request_books(asked_for=["murder mystery or romance"], avoid=["romance"])

    assert outcome.offered == {"Murder Mystery"} and outcome.left_out >= ROMANCES


@pytest.mark.parametrize(
    ("asked", "avoid", "shelf", "moods", "offered", "left_out"),
    [
        (
            "a romance",
            "dark romance",
            {"Romance": ("Romance",), "Dark Romance": ("Dark Romance",), "Thriller": ("Thriller",)},
            {},
            {"Romance"},
            {"Dark Romance"},
        ),
        (
            "a fantasy",
            "epic fantasy",
            {"Fantasy": ("Fantasy",), "Epic Fantasy": ("Epic Fantasy",), "Thriller": ("Thriller",)},
            {},
            {"Fantasy"},
            {"Epic Fantasy"},
        ),
        (
            "science fiction",
            "military science fiction",
            {"Space Story": ("Science Fiction",), "Soldiers": ("Military Science Fiction",), "Fantasy": ("Fantasy",)},
            {},
            {"Space Story"},
            {"Soldiers"},
        ),
        (
            "a humorous fantasy",
            "fantasy romance",
            {"Funny Fantasy": ("Fantasy", "Humor"), "Comedy": ("Humor",), "Fae Love": ("Fantasy Romance",)},
            {},
            {"Funny Fantasy"},
            {"Fae Love"},
        ),
        (
            "a dark fantasy",
            "dark romance",
            {"Dark Fantasy": ("Fantasy",), "Fantasy": ("Fantasy",), "Dark Romance": ("Dark Romance",)},
            {"Dark Fantasy": ("Dark",)},
            {"Dark Fantasy"},
            {"Dark Romance"},
        ),
    ],
)
def test_a_part_of_a_refused_phrase_still_counts_in_a_wish(
    request_books, asked, avoid, shelf, moods, offered, left_out
):
    """Third review of PR #388: with "dark romance" refused, "a romance" asked nothing of a book and every book was a
    good match. Only a name that holds the whole refused phrase is taken out of a wish."""
    outcome = request_books(shelf, moods=moods, asked_for=[asked], avoid=[avoid])

    assert outcome.offered == offered and outcome.left_out == left_out


def test_a_story_element_held_beside_a_wish_leaves_its_books_out_of_the_search(request_books) -> None:
    """GH #407, finding 1 of the automated review of PR #388: the search loads only the story elements of
    `Reading.tropes()`, so a refused one held beside a wish would never be loaded and its books would come through."""
    shelf = {"Kin": ("Fantasy",), "Alone": ("Fantasy",), "Case": ("Mystery",)}

    outcome = request_books(shelf, tropes={"Kin": ("Found Family",)}, asked_for=["non-found family fantasy"])

    assert outcome.offered == {"Alone"} and outcome.left_out == {"Kin"}
    assert request_books.why == {"to_avoid": 1}
    assert outcome.to_check == (ToCheck("non-found family fantasy", True, "all"),)
