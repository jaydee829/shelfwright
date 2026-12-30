"""Which books the Librarian is given, and in what order (GH #347, ADR-124). Pure.

The order within an idea is the owner's decision of 2026-12-28 (PR #364): for a close idea our best good match first and
the web's find second, for the stretch the other way round, until a Critic ranks both (GH #360).
"""

from __future__ import annotations

import itertools
from dataclasses import replace
from datetime import date
from uuid import uuid4

import pytest

from agentic_librarian.ideas.finds import Kept
from agentic_librarian.ideas.reply import IN_RESERVE, ForIdea, Pick, choose, found_something, shown
from agentic_librarian.ideas.search import FoundBook, IdeaResult
from test.unit.find_books_harness import THREE, web_book

CLOSE, OTHER, STRETCH = 0, 1, 2


def _book(title: str, **more) -> FoundBook:
    return FoundBook(uuid4(), title, (f"{title} Author",), (), "", (), (), None, **more)


def _ideas(good: tuple[int, int, int], web: tuple[bool, bool, bool] = (True, True, True), re_reads: int = 0):
    """The three ideas with this many good matches of ours and a find of the web each."""
    return [
        ForIdea(
            number=n + 1,
            idea=THREE.ideas[n],
            catalog=IdeaResult(
                THREE.ideas[n],
                good=tuple(_book(f"ours {n}.{i}") for i in range(good[n])),
                good_count=good[n],
                re_reads=tuple(
                    _book(f"again {n}.{i}", re_read=True, last_read=date(2010, 1, 1)) for i in range(re_reads)
                ),
            ),
            web=Kept(_book(f"web {n}"), web_book(f"web {n}"), True) if web[n] else None,
        )
        for n in (CLOSE, OTHER, STRETCH)
    ]


def _titles(ideas: list[ForIdea], count: int, *, rereads: bool = False) -> tuple[list[str], list[str]]:
    books, reserve = shown(choose(ideas, rereads=rereads, given=[]), count)
    return [pick.book.title for pick in books], [pick.book.title for pick in reserve]


def test_a_close_idea_begins_with_ours_and_the_stretch_with_the_webs() -> None:
    books, reserve = _titles(_ideas((2, 2, 2)), 3)

    assert books == ["ours 0.0", "web 2", "ours 1.0"]
    assert reserve == ["web 0", "ours 2.0", "web 1"]


def test_where_we_hold_nothing_the_webs_book_leads() -> None:
    assert _titles(_ideas((0, 1, 0)), 3) == (["web 0", "web 2", "ours 1.0"], ["web 1"])


@pytest.mark.parametrize("count", [1, 2, 3, 5])
def test_every_find_that_was_looked_up_is_in_the_answer(count) -> None:
    """Three were stored and are being analysed: with two good matches of ours for each idea all three were lost."""
    for good in itertools.product((0, 1, 2, 4), repeat=3):
        books, reserve = _titles(_ideas(good), count)
        told = [*books, *reserve]

        assert {"web 0", "web 1", "web 2"} <= set(told), good
        assert len(told) == len(set(told)) and len(books) == min(count, sum(good) + 3), good
        # The reserve grows for the web's finds alone.
        assert all(title.startswith("web") for title in reserve[IN_RESERVE:]), good


def test_a_find_is_in_the_answer_behind_any_number_of_re_reads() -> None:
    books, reserve = _titles(_ideas((4, 4, 4), re_reads=4), 3, rereads=True)

    assert books == ["again 0.0", "again 2.0", "again 1.0"]
    assert {"web 0", "web 1", "web 2"} <= set(reserve)


@pytest.mark.parametrize(("place", "first_two"), [(0, ["ours 0.0", "ours 0.1"]), (3, ["ours 0.0", "ours 0.3"])])
def test_a_book_that_both_found_stands_where_the_better_of_the_two_would(place, first_two) -> None:
    """Behind three better ones of ours it stands second, as any find does: it was looked up as well."""
    (close, *_others) = _ideas((4, 0, 0), web=(False, False, False))
    twin = close.catalog.good[place]
    both = ForIdea(1, close.idea, close.catalog, Kept(twin, web_book(twin.title), False))

    picks = list(choose([both], rereads=False, given=[]))

    assert [pick.book.title for pick in picks][:2] == first_two and len(picks) == 4
    (told,) = (pick for pick in picks if pick.find is not None)
    assert told.book is twin and told.in_catalog_search


def test_the_stretch_keeps_its_place_when_only_two_books_are_wanted() -> None:
    assert _titles(_ideas((4, 4, 0)), 2)[0] == ["ours 0.0", "web 2"]


def test_what_was_given_before_is_not_given_again() -> None:
    ideas = _ideas((1, 0, 0), web=(True, False, False))
    first = next(iter(choose(ideas, rereads=False, given=[])))

    left = [pick.book.title for pick in choose(ideas, rereads=False, given=[first.given])]

    assert left == ["web 0"] and isinstance(first, Pick)


@pytest.mark.parametrize("ours", [1, 4])
@pytest.mark.parametrize("count", [1, 3])
def test_a_find_that_is_a_good_match_for_another_idea_keeps_what_the_pages_say(ours, count) -> None:
    """As the last of our matches for the first idea it was cut, or told without a word of the web."""
    ideas = _ideas((ours, 4, 4), web=(False, False, False))
    shared = ideas[CLOSE].catalog.good[-1]
    ideas[OTHER] = ForIdea(2, THREE.ideas[OTHER], IdeaResult(THREE.ideas[OTHER]), Kept(shared, web_book("x"), False))

    books, reserve = shown(choose(ideas, rereads=False, given=[]), count)

    (told,) = (pick for pick in [*books, *reserve] if pick.book is shared)
    assert told.find is not None
    assert found_something(ideas[OTHER])  # told under the first idea, and no reason to say that this one has none


def test_every_find_is_told_with_its_pages_whichever_idea_has_it_too() -> None:
    """Every mix for one idea that lies close and the stretch."""
    kinds = (None, "its own", "ours for it", "ours for the other idea")
    for close, stretch, *webs in itertools.product((0, 1, 3), (0, 1, 3), kinds, kinds):
        ideas = _ideas((close, 0, stretch), web=(webs[0] == "its own", False, webs[1] == "its own"))
        for n, other, web in ((CLOSE, STRETCH, webs[0]), (STRETCH, CLOSE, webs[1])):
            held = ideas[other if web == "ours for the other idea" else n].catalog.good
            if web not in (None, "its own") and held:
                ideas[n] = replace(ideas[n], web=Kept(held[-1], web_book("x"), False))
        finds = {one.web.book.work_id for one in ideas if one.web}
        books, reserve = shown(choose(ideas, rereads=False, given=[]), 1)
        told = [*books, *reserve]
        assert finds == {pick.book.work_id for pick in told if pick.find is not None}, (close, stretch, webs)
        assert len({pick.book.work_id for pick in told}) == len(told)


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (CLOSE, ["ours 0.0", "web 0", "ours 0.1", "second 0"]),
        (STRETCH, ["web 2", "ours 2.0", "ours 2.1", "second 2"]),
    ],
)
def test_a_second_find_comes_behind_every_other_book_of_its_idea(number, expected) -> None:
    """Without a Critic (GH #414). Only an idea that our catalog does not meet keeps a second, so with books of ours this
    is the rule's edge: the second never stands before a book of ours nor the first find."""
    ideas = _ideas((0, 0, 0), web=(False, False, False))
    one = replace(
        _ideas((2, 2, 2))[number], more_web=(Kept(_book(f"second {number}"), web_book(f"second {number}"), True),)
    )
    ideas[number] = one

    books, reserve = _titles(ideas, 10)

    assert books == expected and reserve == []
