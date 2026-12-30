"""The catalog searched for each idea: what is a good match, what is left out, when an idea is met (GH #347).

Over a made-up library (`ideas_harness.py`). Every book, series and reader here is invented.
"""

from __future__ import annotations

from datetime import date

import pytest

from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.ideas import search
from agentic_librarian.ideas.phrases import ToCheck
from test.unit.ideas_harness import TODAY, Book, Library, brainstorm, checker, idea, searcher, titles

HEIST, CREW, MASK, WAR, FAMILY = "The Heist / Long Con", "Assembling the Crew", "The Masquerade", "War", "Found Family"
WANTED = idea(HEIST, CREW, MASK)


@pytest.fixture
def ask(monkeypatch: pytest.MonkeyPatch):
    """``ask(library, brainstorm, **options)`` searches a made-up library."""
    return searcher(monkeypatch)


def _two(title: str, **more) -> Book:
    """A book with two of the wanted idea's story elements."""
    return Book(title, (HEIST, CREW), **more)


def _one(title: str, **more) -> Book:
    return Book(title, (HEIST,), **more)


def _first(answer: search.CatalogAnswer) -> search.IdeaResult:
    return answer.ideas[0]


# --- each idea by itself -------------------------------------------------------------------------------------------


def test_an_idea_is_met_by_two_books_that_carry_two_of_its_elements(ask) -> None:
    library = Library([_two("Vault"), Book("Gilt", (CREW, MASK)), _one("Ladder")])

    result = _first(ask(library, brainstorm(WANTED)))

    assert result.met and result.good_count == 2
    assert sorted(titles(result.good)) == ["Gilt", "Vault"]
    assert {book.title: book.shares for book in result.good} == {"Vault": (HEIST, CREW), "Gilt": (CREW, MASK)}
    assert result.nearest == () and result.re_reads == () and result.left_out == {}


def test_each_idea_is_answered_by_itself_and_in_order(ask) -> None:
    """One blended question returned books with one element of each (design, section 1)."""
    library = Library([_two("Vault"), Book("Siege", (WAR, "Last Stand")), Book("Blend", (HEIST, WAR))])

    answer = ask(library, brainstorm(WANTED, idea(WAR, "Last Stand", MASK, reach="stretch")))

    assert [titles(result.good) for result in answer.ideas] == [["Vault"], ["Siege"], []]
    assert [result.idea.reach for result in answer.ideas] == ["close", "stretch", "close"]
    assert not any(result.met for result in answer.ideas)


def test_an_unmet_idea_says_so_and_its_nearest_books_are_kept_apart(ask) -> None:
    """What is near must never read as a match."""
    library = Library([_two("Vault"), _one("Ladder"), _one("Rope"), _one("Lamp"), _one("Glove"), Book("Peace", (WAR,))])

    result = _first(ask(library, brainstorm(WANTED)))

    assert not result.met
    assert titles(result.good) == ["Vault"]
    assert len(result.nearest) == search.NEAREST_PER_IDEA
    assert set(titles(result.nearest)) < {"Ladder", "Rope", "Lamp", "Glove"}
    assert all(book.shares == (HEIST,) for book in result.nearest)


def test_an_element_that_a_third_of_the_books_carry_does_not_count(ask) -> None:
    library = Library([Book("Hearth", (FAMILY, HEIST)), Book("Home", (FAMILY,))], broad={FAMILY})

    result = _first(ask(library, brainstorm(idea(FAMILY, HEIST, MASK))))

    assert result.good == () and titles(result.nearest) == ["Hearth"]
    assert result.nearest[0].shares == (HEIST,)


def test_the_kind_counts_as_much_as_a_story_element(ask) -> None:
    library = Library(
        [
            _one("True Gold", genres=("History",)),
            _one("Dream Gold", genres=("History", "Fantasy")),
            _two("Fool's Gold", genres=("Fantasy",)),
        ]
    )

    result = _first(ask(library, brainstorm(idea(HEIST, CREW, MASK, kind="narrative history"))))

    assert titles(result.good) == ["True Gold"] and result.good[0].of_kind is True
    # A novel is no match for a reader of true stories, whatever it shares, and is not named as near either.
    assert result.nearest == () and result.left_out == {"another_kind": 1}


def test_a_kind_that_half_the_catalog_is_of_does_not_count(ask) -> None:
    library = Library([_one("Dragon", genres=("Fantasy",)), _one("Plain")])

    result = _first(ask(library, brainstorm(idea(HEIST, CREW, MASK, kind="epic fantasy"))))

    assert result.good == ()
    # "Fantasy" does not tell whether the book is an epic one.
    assert [(book.title, book.of_kind) for book in result.nearest] == [("Dragon", None), ("Plain", None)]


def test_the_best_match_comes_first(ask) -> None:
    library = Library(
        [
            _two("Far"),
            _two("Near"),
            Book("All Three", (HEIST, CREW, MASK)),
            _one("Of The Kind", genres=("Thriller",)),
            Book("Close Call", (CREW, MASK, "Disguise")),
        ],
        near={("Disguise", HEIST): 0.1},
    )
    library.books[1].tropes = (HEIST, CREW, "Disguise")
    library.near = {("Disguise", MASK): 0.12, ("Disguise", HEIST): 0.2}

    result = _first(ask(library, brainstorm(idea(HEIST, CREW, MASK, kind="thriller"))))

    assert titles(result.good) == ["All Three", "Near", "Close Call", "Far", "Of The Kind"]


def test_more_good_matches_than_are_returned_are_counted(ask) -> None:
    result = _first(ask(Library([_two(f"Vault {n}") for n in range(9)]), brainstorm(WANTED)))

    assert result.good_count == 9 and len(result.good) == search.GOOD_PER_IDEA


@pytest.mark.parametrize("copy", ["Fourth Vault (The Vaults, #1)", "Fourth Vault: A Novel", "The Fourth Vault"])
def test_one_book_stored_twice_is_one_match_and_no_choice(ask, copy) -> None:
    library = Library([_two("Fourth Vault"), Book(copy, (HEIST, CREW, MASK), authors=("ada vane",))])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == [copy]  # the better of the two
    assert result.good_count == 1 and not result.met and result.nearest == ()


def test_two_books_of_one_title_are_two(ask) -> None:
    library = Library([_two("Vault"), _two("Vault (Poems)", authors=("Bo Reed",)), _two("vault", authors=("Cy Reed",))])

    assert _first(ask(library, brainstorm(WANTED))).good_count == 3


@pytest.mark.parametrize("why", ["read", "read long ago", "held", "refused", "later volume"])
def test_what_leaves_out_one_copy_of_a_book_leaves_out_the_other(ask, why) -> None:
    """The reader refused the book, or has read it, whichever row says so."""
    one, other = _two("Fourth Vault (The Vaults, #4)"), _two("Fourth Vault")
    library = Library([one, other])
    if why.startswith("read"):
        library.read = [(one.title, date(2010, 1, 1) if why == "read long ago" else date(2026, 1, 1), 5)]
    elif why == "held":
        library.held = {one.title}
    elif why == "refused":
        one.genres = ("Romance",)
    else:
        one.series = ("Vaults", 4)

    result = _first(ask(library, brainstorm(WANTED, avoid=["romance"])))

    assert (result.good, result.nearest) == ((), ())
    assert titles(result.re_reads) == ([one.title] if why == "read long ago" else [])


def test_a_copy_of_a_book_read_long_ago_is_not_new_though_it_matches_better(ask) -> None:
    library = Library([_one("Fourth Vault (The Vaults, #4)"), _two("Fourth Vault")])
    library.read = [("Fourth Vault (The Vaults, #4)", date(2010, 1, 1), 5)]

    result = _first(ask(library, brainstorm(WANTED)))

    assert (result.good, result.re_reads, result.nearest) == ((), (), ())


def test_the_elements_we_have_no_name_for_are_named(ask) -> None:
    library = Library([_two("Vault")])

    answer = ask(library, brainstorm(idea("the heist/long con", CREW, "A Talking Spoon")))

    assert _first(answer).unknown_tropes == ("A Talking Spoon",)
    assert titles(_first(answer).good) == ["Vault"]  # case and spaces are no difference
    assert answer.ideas[1].unknown_tropes == ("nothing we hold", "nor this", "nor that 0")


def test_ideas_we_know_no_word_of_cost_no_statement(ask) -> None:
    library = Library([_two("Vault")])

    answer = ask(library, brainstorm(asked_for=["for a long flight"]))

    assert library.asked == []
    assert [(result.met, result.good, result.nearest) for result in answer.ideas] == [(False, (), ())] * 3
    assert answer.to_check == (ToCheck("for a long flight", False, "nothing"),)


def test_a_book_comes_with_what_the_librarian_needs_to_present_it(ask) -> None:
    library = Library([_two("Vault", genres=("Thriller",))])

    (book,) = _first(ask(library, brainstorm(WANTED))).good

    assert (book.title, book.authors, book.genres) == ("Vault", ("Ada Vane",), ("Thriller",))  # no narrator
    assert book.description == "About Vault."
    assert (book.re_read, book.last_read, book.rating, book.stands_in_for, book.not_known) == (
        False,
        None,
        None,
        None,
        (),
    )


def test_a_book_deleted_meanwhile_is_passed_over(ask) -> None:
    library = Library([_two("Vault"), _two("Gilt")], gone={"Gilt"})

    assert titles(_first(ask(library, brainstorm(WANTED))).good) == ["Vault"]


# --- what the reader asked for ----------------------------------------------------------------------------------------


def test_what_is_asked_for_goes_with_every_idea(ask) -> None:
    """A wish ranks and informs: a book not known to be a mystery is no match, and is named with that note."""
    library = Library(
        [
            _two("Vault", genres=("Mystery",)),
            _two("Gilt", genres=("Romance",)),
            Book("Siege", (WAR, "Last Stand"), genres=("Romance",)),
        ]
    )

    answer = ask(library, brainstorm(WANTED, idea(WAR, "Last Stand", MASK), asked_for=["a mystery"]))

    assert [titles(result.good) for result in answer.ideas[:2]] == [["Vault"], []]
    assert [[(book.title, book.not_known) for book in result.nearest] for result in answer.ideas[:2]] == [
        [("Gilt", ("a mystery",))],
        [("Siege", ("a mystery",))],
    ]
    assert [dict(result.left_out) for result in answer.ideas[:2]] == [{}, {}]


def test_a_book_known_to_have_what_was_asked_for_is_nearer_than_one_that_shares_more(ask) -> None:
    library = Library([_two("Rich Romance", genres=("Romance",)), _one("Thin Mystery", genres=("Mystery",))])

    result = _first(ask(library, brainstorm(WANTED, asked_for=["a mystery"])))

    assert [(book.title, book.not_known) for book in result.nearest] == [
        ("Thin Mystery", ()),
        ("Rich Romance", ("a mystery",)),
    ]


def test_a_true_story_is_left_out_when_a_novel_was_asked_for(ask) -> None:
    library = Library([_two("Vault", genres=("Thriller",)), _two("True Vault", genres=("Memoir",)), _two("Bare")])

    result = _first(ask(library, brainstorm(idea(HEIST, CREW, MASK, kind="caper"), asked_for=["a novel"])))

    assert titles(result.good) == ["Vault"] and result.left_out == {"not_as_asked": 1}
    assert [(book.title, book.not_known) for book in result.nearest] == [("Bare", ("a novel",))]


def test_a_story_element_can_be_asked_for_and_avoided(ask) -> None:
    library = Library(
        [Book("Vault", (CREW, MASK, HEIST)), Book("Ball", (CREW, MASK)), Book("Siege", (CREW, MASK, HEIST, WAR))]
    )

    answer = ask(library, brainstorm(idea(CREW, MASK, "x"), asked_for=["with a heist in it"], avoid=["war books"]))

    assert titles(_first(answer).good) == ["Vault"]
    assert titles(_first(answer).nearest) == ["Ball"] and _first(answer).left_out == {"to_avoid": 1}
    assert "asked" in library.asked


def test_a_book_not_known_to_have_a_mood_is_no_match_for_it_but_may_be_near(ask) -> None:
    library = Library([_two("Feather", moods=("Lighthearted",)), _two("Stone", moods=("Dark",)), _two("Box")])

    result = _first(ask(library, brainstorm(WANTED, asked_for=["something light"])))

    assert titles(result.good) == ["Feather"]
    assert {(book.title, book.not_known) for book in result.nearest} == {
        ("Box", ("something light",)),
        ("Stone", ("something light",)),
    }


def test_new_means_this_year_or_the_last_and_an_unknown_year_is_not_known_to_be(ask) -> None:
    library = Library(
        [_two("Now", year=2026), _two("Just", year=2025), _two("Old", year=2024), _two("When", year=None)]
    )

    result = _first(ask(library, brainstorm(WANTED, recent=True)))

    assert sorted(titles(result.good)) == ["Just", "Now"]
    assert result.left_out == {"not_new": 1}

    library.books[0].year = 2024
    (near,) = _first(ask(library, brainstorm(WANTED, recent=True))).nearest
    assert (near.title, near.not_known) == ("When", ("a new book",))


def test_that_new_books_were_asked_for_is_handed_on(ask) -> None:
    """Also when it is all that was asked for, and when no idea could be looked for."""
    known, unknown = (
        ask(Library([_two("Now")]), brainstorm(WANTED, recent=True)),
        ask(Library([]), brainstorm(recent=True)),
    )

    assert known.to_check == unknown.to_check == (ToCheck("a new book", False, "all"),)


def test_a_standalone_is_in_no_series(ask) -> None:
    library = Library([_two("Alone"), _two("Part One", series=("Coast", 1)), _two("Part Two", series=("Coast", 2))])

    result = _first(ask(library, brainstorm(WANTED, asked_for=["a standalone"])))

    assert titles([*result.good, *result.nearest]) == ["Alone"]


# --- the reader's side ------------------------------------------------------------------------------------------------


def test_a_book_held_back_is_nowhere(ask) -> None:
    """On the To Read list, "Not for me", or pitched lately: one rule, and it holds for a re-read too."""
    library = Library(
        [_two("Held"), _one("Held Too"), _two("Held And Read")],
        held={"Held", "Held Too", "Held And Read"},
        read=[("Held And Read", date(2010, 1, 1), 5)],
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert (result.good, result.re_reads, result.nearest) == ((), (), ())
    assert result.left_out == {"held_back": 2}


@pytest.mark.parametrize(
    ("finished", "years", "offered"),
    [
        (date(2021, 12, 27), 5.0, True),
        (date(2022, 1, 15), 5.0, False),
        (date(2024, 6, 1), 5.0, False),
        (date(2024, 6, 1), 2.0, True),  # the reader asks for re-reads
        (date(2026, 1, 1), 2.0, False),
    ],
)
def test_a_reread_is_offered_five_years_after_it_was_finished(ask, finished, years, offered) -> None:
    library = Library([_two("Old Friend"), _two("New")], read=[("Old Friend", finished, None)])

    result = _first(ask(library, brainstorm(WANTED), reread_years=years))

    assert titles(result.good) == ["New"]
    assert titles(result.re_reads) == (["Old Friend"] if offered else [])
    assert result.left_out == ({} if offered else {"already_read": 1})


def test_a_reread_is_marked_and_never_makes_an_idea_met(ask) -> None:
    """A book the reader is known to like looks like the best fit there is (design 2.2)."""
    read = [("Old Friend", date(2015, 3, 1), 4), ("Old Friend", date(2018, 3, 1), 5)]
    library = Library([_two("Old Friend"), _two("New"), Book("Older Friend", (CREW, MASK))], read=read)
    library.read.append(("Older Friend", date(2012, 1, 1), None))

    result = _first(ask(library, brainstorm(WANTED)))

    assert not result.met and result.good_count == 1
    by_title = {book.title: book for book in result.re_reads}
    assert by_title.keys() == {"Old Friend", "Older Friend"}
    assert by_title["Old Friend"].re_read
    assert (by_title["Old Friend"].last_read, by_title["Old Friend"].rating) == (date(2018, 3, 1), 5)
    assert not result.good[0].re_read


def test_a_book_read_long_ago_is_not_named_as_near(ask) -> None:
    library = Library([_one("Old Friend"), _one("Ladder")], read=[("Old Friend", date(2010, 1, 1), 5)])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.nearest) == ["Ladder"] and result.re_reads == ()


def test_a_book_rated_low_is_not_offered_again(ask) -> None:
    read = [("Bore", date(2015, 1, 1), 2), ("Joy", date(2015, 1, 1), 4), ("Other", date(2016, 1, 1), 5)]
    library = Library([_two("Bore"), _two("Joy"), Book("Other", (WAR,))], read=read)

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.re_reads) == ["Joy"] and result.left_out == {"already_read": 1}


def test_a_book_read_in_another_copy_is_not_new(ask) -> None:
    """The presenting tool would refuse it, or call a book the reader knows a discovery."""
    library = Library(
        [_two("Twin"), _two("Long Ago Twin"), _one("Near Twin"), _two("Old Friend")],
        copies={
            "Twin": date(2026, 5, 1),
            "Long Ago Twin": date(2001, 5, 1),
            "Near Twin": date(2026, 5, 1),
            "Old Friend": date(2026, 6, 1),  # the other copy was read again this year
        },
        read=[("Old Friend", date(2010, 1, 1), 5)],
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert (result.good, result.re_reads, result.nearest) == ((), (), ())
    assert result.left_out == {"already_read": 3}


def test_today_is_the_turns_date_unless_given(ask) -> None:
    library = Library([_two("Old Friend")], read=[("Old Friend", date(2020, 1, 1), None)])

    with as_turn(None, None, today=date(2023, 1, 1)):
        early = _first(ask(library, brainstorm(WANTED), today=None))
    with as_turn(None, None, today=TODAY):
        late = _first(ask(library, brainstorm(WANTED), today=None))

    assert (titles(early.re_reads), titles(late.re_reads)) == ([], ["Old Friend"])


# --- series ----------------------------------------------------------------------------------------------------------------


def test_a_later_volume_is_left_out_and_the_next_one_counts_only_by_itself(ask) -> None:
    library = Library(
        [
            _two("Coast One", series=("Coast", 1)),
            Book("Coast Two", (HEIST, CREW, MASK), series=("Coast", 2)),
            _two("Coast Three", series=("Coast", 3)),
        ],
        read=[("Coast One", date(2026, 1, 1), 5)],
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == ["Coast Two"] and result.good[0].stands_in_for is None
    assert not result.met  # one good match, however good its sequels
    assert result.left_out == {"already_read": 1, "later_volume": 1}


def test_a_first_volume_that_merely_shares_something_is_named_as_near_with_the_volume_it_stands_for(
    ask,
) -> None:
    """A heist in the fifteenth volume does not make the first one a heist."""
    library = Library(
        [_one("Case One", series=("Cases", 1)), _two("Case Fifteen", series=("Cases", 15)), _one("Ladder")]
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert result.good == () and not result.met
    assert [(book.title, book.stands_in_for) for book in result.nearest] == [
        ("Case One", "Case Fifteen"),
        ("Ladder", None),
    ]
    assert result.left_out == {"later_volume": 1}


@pytest.mark.parametrize(
    "changes",
    [
        {"held": {"Case One"}},
        {"copies": {"Case One": date(2026, 2, 1)}},
        {"books": [Book("Case One", (WAR,), series=("Cases", 1))]},  # shares nothing with the idea
        {"books": []},  # no book is linked to that place
        {"books": [_one("Case One", series=("Cases", 1), genres=("History",))]},  # a true story, for a novel
    ],
)
def test_the_volume_to_read_first_is_held_against_the_same_rules(ask, changes) -> None:
    books = changes.pop("books", [_one("Case One", series=("Cases", 1))])
    library = Library([*books, _two("Case Nine", series=("Cases", 9))], **changes)

    result = _first(ask(library, brainstorm(WANTED)))

    assert (result.good, result.nearest) == ((), ())
    assert result.left_out == {"later_volume": 1}


def test_the_volume_to_read_first_is_not_named_when_another_series_holds_it_back(ask, monkeypatch) -> None:
    """Said by the place of the later volume, for a next one that was not looked at itself."""
    monkeypatch.setattr(search, "CHECKED_NEAREST", 0)
    library = Library([_one("Case One", series=("Cases", 1)), _two("Case Nine", series=("Cases", 9))])
    library.also_in["Case One"] = ("The Whole Shelf", 7)

    assert _first(ask(library, brainstorm(WANTED))).nearest == ()


@pytest.mark.parametrize("why", ["held", "refused", "read long ago"])
def test_the_volume_to_read_first_is_not_named_when_its_other_copy_is_left_out(ask, why) -> None:
    """Marked "Not for me", it came back under the title with the series label."""
    copy, first = _one("Case One"), _one("Case One (Cases, #1)", series=("Cases", 1))
    library = Library([copy, first, _two("Case Nine", series=("Cases", 9))])
    if why == "held":
        library.held = {"Case One"}
    elif why == "refused":
        copy.genres = ("Romance",)
    else:
        library.read = [("Case One", date(2010, 1, 1), 5)]

    result = _first(ask(library, brainstorm(WANTED, avoid=["romance"])))

    assert (result.good, result.re_reads, result.nearest) == ((), (), ())


def test_the_volume_to_read_first_is_named_once(ask) -> None:
    """Not beside the copy of it that is a match, nor beside one that is merely near."""
    first, later = _one("Case One (Cases, #1)", series=("Cases", 1)), _two("Case Nine", series=("Cases", 9))

    match = _first(ask(Library([_two("Case One"), first, later]), brainstorm(WANTED)))
    near = _first(ask(Library([_one("Case One"), first, later]), brainstorm(WANTED)))

    assert (titles(match.good), match.nearest) == (["Case One"], ())
    assert [(book.title, book.stands_in_for) for book in near.nearest] == [("Case One (Cases, #1)", "Case Nine")]
    first.authors = ()  # then no other row can be told to be the same book, and it is still one
    assert titles(_first(ask(Library([first, later]), brainstorm(WANTED))).nearest) == ["Case One (Cases, #1)"]


def test_the_books_left_out_are_not_compared_with_each_other(ask, monkeypatch) -> None:
    """There can be thousands, and only a few remain: it took 8.6 seconds for 5,900 books."""
    compared: list[tuple] = []
    real = search._same_title
    monkeypatch.setattr(search, "_same_title", lambda one, other: compared.append((one, other)) or real(one, other))
    refused = [_two(f"Volume {n}", genres=("Romance",)) for n in range(50)]

    result = _first(ask(Library([*refused, _two("Vault"), _two("Gilt")]), brainstorm(WANTED, avoid=["romance"])))

    assert result.good_count == 2 and len(compared) <= 2 * 50 + 1


def test_a_book_that_was_not_looked_at_closely_is_not_offered(ask, monkeypatch) -> None:
    """Else a later volume, or a second copy, would come through behind the ones that were."""
    monkeypatch.setattr(search, "CHECKED", 1)
    library = Library([Book("All Three", (HEIST, CREW, MASK)), _two("Coast Nine", series=("Coast", 9))])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == ["All Three"] and not result.met


def test_a_later_volume_is_not_named_as_near_either(ask) -> None:
    library = Library([Book("Coast One", (WAR,), series=("Coast", 1)), _one("Coast Two", series=("Coast", 2))])

    assert _first(ask(library, brainstorm(WANTED))).nearest == ()


# --- what it costs ------------------------------------------------------------------------------------------------------------


def test_the_number_of_statements_does_not_grow_with_what_is_found(ask) -> None:
    few, many = Library([_two("Vault")]), Library([_two(f"Vault {n}", series=("Coast", n)) for n in range(1, 60)])

    ask(few, brainstorm(WANTED))
    ask(many, brainstorm(WANTED, idea(WAR, HEIST, CREW), idea(MASK, CREW, WAR)))

    assert few.asked == many.asked
    assert few.asked == ["likeness", "facts", "history", "holds", "places", "completions", "copies", "load"]


# --- a copy of the reader's that shares nothing with the idea ----------------------------------------------------------------


@pytest.mark.parametrize("why", ["read", "read long ago", "held", "somebody else's"])
def test_a_copy_that_shares_nothing_with_the_idea_still_leaves_the_book_out(ask, why) -> None:
    """The reader's own copy came from an import and has no story elements: "Not for me" stands on it all the same."""
    mine = Book(
        "Fourth Vault (The Vaults, #4)", (), authors=("ada vane",) if why != "somebody else's" else ("Bo Reed",)
    )
    library = Library([mine, _two("Fourth Vault")])
    if why == "held":
        library.held = {mine.title}
    else:
        library.read = [(mine.title, date(2010, 1, 1) if why == "read long ago" else date(2026, 1, 1), 5)]

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == (["Fourth Vault"] if why == "somebody else's" else [])
    assert result.re_reads == ()
    assert result.left_out == {"held": {"held_back": 1}, "somebody else's": {}}.get(why, {"already_read": 1})


def test_a_book_is_not_offered_again_when_another_copy_of_it_was_read_lately(ask) -> None:
    library = Library(
        [_two("Old Friend"), Book("Old Friend (Friends, #1)", ())],
        read=[("Old Friend", date(2010, 1, 1), 5), ("Old Friend (Friends, #1)", date(2024, 1, 1), 5)],
    )

    assert _first(ask(library, brainstorm(WANTED))).re_reads == ()


# --- two volumes of one bare title (GH #378) ----------------------------------------------------------------------------------
# Since stored titles lost their series labels (ADR-129), volume 1 may be the bare "Hollow Tide" while volume 2 keeps its
# label, because the short title is taken. The lookup tells them apart by volume 1's links; so must the search.

TIDE_TWO = "Hollow Tide (Marrow Coast, #2)"


@pytest.mark.parametrize("first_matches", [True, False], ids=["volume 1 matches too", "volume 1 shares nothing"])
def test_the_next_volume_is_offered_to_a_reader_who_finished_the_first_of_one_bare_title(ask, first_matches) -> None:
    first = Book("Hollow Tide", (HEIST, CREW) if first_matches else (), series=("Marrow Coast", 1))
    library = Library([first, _two(TIDE_TWO, series=("Marrow Coast", 2))], read=[("Hollow Tide", date(2026, 3, 1), 5)])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == [TIDE_TWO]
    assert result.left_out == ({"already_read": 1} if first_matches else {})
    assert library.asked.count("links") == 1


@pytest.mark.parametrize("bare_links", [("Marrow Coast", 1), None], ids=["linked as volume 1", "not linked"])
def test_a_true_second_copy_of_the_first_volume_is_still_left_out(ask, bare_links) -> None:
    """Read under its bare title; the copy with the label "#1" is the same book, and so is one the links say nothing of."""
    library = Library(
        [_one("Hollow Tide", series=bare_links), _two("Hollow Tide (Marrow Coast, #1)")],
        read=[("Hollow Tide", date(2026, 3, 1), 5)],
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert (result.good, result.re_reads, result.nearest) == ((), (), ())


def test_the_web_may_bring_the_next_volume_of_one_bare_title(check) -> None:
    library = Library(
        [Book("Hollow Tide", (), series=("Marrow Coast", 1)), Book(TIDE_TWO, (), series=("Marrow Coast", 2))],
        read=[("Hollow Tide", date(2026, 3, 1), 5)],
    )

    assert check(library, TIDE_TWO, brainstorm(WANTED)).title == TIDE_TWO
    library.books.append(Book("Hollow Tide (Marrow Coast, #1)", (), series=("Marrow Coast", 1)))
    assert check(library, "Hollow Tide (Marrow Coast, #1)", brainstorm(WANTED)) == "already_read"


# --- a volume read under another title (GH #413) --------------------------------------------------------------------------------
# The regression pair is the real one from GH #413: readers who had finished "Midnight Riot" were offered "Rivers of London",
# its other title, which the web look-up had stored as a new work. Both are volume 1 of one series that is read in order. The
# title rule cannot see it; the place can (`series.place.same_volume_read`).

RIVERS = "Rivers of London"


def _rivers(riot_tropes: tuple[str, ...] = (), **more) -> Library:
    by = ("Ben Aaronovitch",)
    return Library(
        [
            Book("Rivers of London", (HEIST, CREW), series=(RIVERS, 1), authors=by),
            Book("Midnight Riot", riot_tropes, series=(RIVERS, 1), authors=by),
            _two("Moon Over Soho", series=(RIVERS, 2), authors=by),
        ],
        **more,
    )


@pytest.mark.parametrize("finished", [date(2026, 3, 1), date(2010, 3, 1)], ids=["lately", "long ago"])
def test_a_first_volume_read_under_its_other_title_is_not_new(ask, finished) -> None:
    library = _rivers(read=[("Midnight Riot", finished, 5)])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == ["Moon Over Soho"]  # the reader's next volume
    assert (result.re_reads, result.nearest) == ((), ())
    assert result.left_out == {"already_read": 1}


@pytest.mark.parametrize(
    ("finished", "re_reads", "left_out"),
    [(date(2010, 3, 1), ["Midnight Riot"], 1), (date(2024, 3, 1), [], 2)],
    ids=["long ago", "lately"],
)
def test_a_re_read_comes_back_as_the_copy_the_reader_finished_and_never_as_its_other_title(
    ask, finished, re_reads, left_out
) -> None:
    """As for a second copy of one title: the read, and its rating, stand with the copy that was read."""
    library = _rivers(riot_tropes=(HEIST, CREW), read=[("Midnight Riot", finished, 5)])

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.re_reads) == re_reads
    assert titles(result.good) == ["Moon Over Soho"]
    assert result.left_out == {"already_read": left_out}


@pytest.mark.parametrize(
    "changes",
    [
        {},  # nobody has finished the other one: started, abandoned and saved are no finish
        {"read": [("Midnight Riot", date(2026, 3, 1), 5)], "unordered": {RIVERS}},
    ],
    ids=["other_not_finished", "order_does_not_matter"],
)
def test_the_same_number_is_another_book_unless_one_is_finished_in_a_series_read_in_order(ask, changes) -> None:
    result = _first(ask(_rivers(**changes), brainstorm(WANTED)))

    assert set(titles(result.good)) >= {"Rivers of London"}
    assert "already_read" not in result.left_out


def test_a_finished_volume_one_of_another_series_does_not_count(ask) -> None:
    library = _rivers(read=[("Midnight Riot", date(2026, 3, 1), 5)])
    library.books[1].series = ("Peter Grant Shorts", 1)

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == ["Rivers of London"]  # Moon Over Soho is ahead of it again
    assert result.left_out == {"later_volume": 1}


def test_a_book_wrongly_linked_at_a_finished_place_is_left_out_and_the_next_match_takes_its_place(ask) -> None:
    """The cost of a wrong link: two books at one place. The unread one is not offered; nothing else is lost."""
    library = Library(
        [Book("Coast One", (), series=("Coast", 1)), _two("Tide Unaware", series=("Coast", 1)), _two("Vault")],
        read=[("Coast One", date(2026, 1, 1), 5)],
    )

    result = _first(ask(library, brainstorm(WANTED)))

    assert titles(result.good) == ["Vault"]
    assert result.left_out == {"already_read": 1}


@pytest.mark.parametrize("finished", [date(2026, 3, 1), date(2010, 3, 1)], ids=["lately", "long ago"])
def test_the_web_does_not_bring_a_first_volume_read_under_its_other_title(check, finished) -> None:
    library = _rivers(read=[("Midnight Riot", finished, 5)])

    assert check(library, "Rivers of London", brainstorm(WANTED)) == "already_read"
    assert library.asked == ["load", "history", "holds", "places", "completions", "copies"]  # no statement more


@pytest.mark.parametrize(
    "changes",
    [{}, {"read": [("Midnight Riot", date(2026, 3, 1), 5)], "unordered": {RIVERS}}],
    ids=["other_not_finished", "order_does_not_matter"],
)
def test_the_web_may_bring_the_same_number_when_the_rule_does_not_hold(check, changes) -> None:
    assert check(_rivers(**changes), "Rivers of London", brainstorm(WANTED)).title == "Rivers of London"


# --- what the Librarian can say of a book --------------------------------------------------------------------------------------


def test_a_found_book_says_its_year_and_where_the_reader_stands_in_its_series(ask) -> None:
    library = Library(
        [
            Book("Coast One", (WAR,), series=("Coast", 1)),
            _two("Coast Two", series=("Coast", 2), year=1999),
            _two("Alone"),
        ],
        read=[("Coast One", date(2026, 1, 1), 5)],
    )

    found = {book.title: book for book in _first(ask(library, brainstorm(WANTED))).good}

    place = found["Coast Two"].place
    assert (found["Coast Two"].year, place.series, place.position, place.is_next) == (1999, "Coast", 2, True)
    assert found["Alone"].place is None


# --- a book the web found ------------------------------------------------------------------------------------------------------


NEW = Book("New Arrival", (), genres=("Thriller",), year=2026)


@pytest.fixture
def check(monkeypatch):
    return checker(monkeypatch)


def test_a_book_from_the_web_need_share_nothing_we_know_of(check) -> None:
    """Our analysis of it takes a minute or two, and the web was asked for this very idea."""
    found = check(Library([NEW]), "New Arrival", brainstorm(WANTED))

    assert (found.title, found.shares, found.of_kind, found.year, found.re_read) == (
        "New Arrival",
        (),
        None,
        2026,
        False,
    )


def test_a_book_of_ours_that_the_web_names_says_what_it_shares(check) -> None:
    found = check(Library([_two("Vault")]), "Vault", brainstorm(WANTED))

    assert found.shares == (HEIST, CREW) and found.tropes


@pytest.mark.parametrize(
    ("library", "asked", "reason"),
    [
        (Library([NEW], held={"New Arrival"}), {}, "held_back"),
        (Library([NEW], read=[("New Arrival", date(2026, 5, 1), 5)]), {}, "already_read"),
        (Library([NEW], read=[("New Arrival", date(2010, 5, 1), 5)]), {}, "already_read"),  # new books are wanted
        (Library([NEW], copies={"New Arrival": date(2010, 5, 1)}), {}, "already_read"),
        (
            Library([NEW, Book("New Arrival (Arrivals, #1)", ())], held={"New Arrival (Arrivals, #1)"}),
            {},
            "held_back",
        ),
        (Library([Book("New Arrival", (), genres=("Thriller", "Romance"))]), {"avoid": ["romance"]}, "to_avoid"),
        (Library([Book("New Arrival", (WAR,))]), {"avoid": ["war"]}, "to_avoid"),
        (Library([Book("New Arrival", (), genres=("History",))]), {"asked_for": ["a novel"]}, "not_as_asked"),
        (Library([Book("New Arrival", (), year=2019)]), {"recent": True}, "not_new"),
        (Library([Book("New Arrival", (), series=("Arrivals", 1))]), {"asked_for": ["standalone"]}, "not_as_asked"),
        (
            Library([Book("Arrival One", (), series=("Arrivals", 1)), Book("New Arrival", (), series=("Arrivals", 2))]),
            {},
            "later_volume",
        ),
    ],
)
def test_a_book_from_the_web_is_held_against_the_rules_of_the_search(check, library, asked, reason) -> None:
    assert check(library, "New Arrival", brainstorm(WANTED, **asked)) == reason


def test_a_refusal_is_seen_in_a_name_that_only_the_new_book_has(check) -> None:
    """The catalog's names were read before the book came in, and it brought "Paranormal Romance" with it."""
    library = Library([Book("New Arrival", (), genres=("Paranormal Romance",))])
    before = Library([_two("Vault")]).names()

    assert check(library, "New Arrival", brainstorm(WANTED, avoid=["romance"]), names=before) == "to_avoid"
    assert check(library, "New Arrival", brainstorm(WANTED, avoid=["horror"]), names=before).title == "New Arrival"


def test_a_book_whose_year_only_the_web_knows_is_new_by_that_year(check) -> None:
    library = Library([Book("New Arrival", (), year=None)])
    recent = brainstorm(WANTED, recent=True)

    assert check(library, "New Arrival", recent, year=2026).not_known == ()
    assert check(library, "New Arrival", recent, year=2011) == "not_new"
    assert check(library, "New Arrival", recent).not_known == ("a new book",)


def test_a_book_that_was_deleted_meanwhile_is_none(check) -> None:
    assert check(Library([NEW], gone={"New Arrival"}), "New Arrival", brainstorm(WANTED)) is None


def test_checking_one_book_costs_the_same_whatever_it_is(check) -> None:
    library = Library([NEW])
    check(library, "New Arrival", brainstorm(WANTED))

    assert library.asked == ["load", "history", "holds", "places", "completions", "copies"]
