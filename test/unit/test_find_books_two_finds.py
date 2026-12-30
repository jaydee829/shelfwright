"""`find_books`: an idea that the catalog does not meet keeps up to two finds from the web (GH #414, ADR-124).

The owner, 30 December: "Two web finds for an idea with no catalog match: yes." It costs one more look-up, never
another web search. Whole searches over the made-up world of `find_books_harness.py`.
"""

from __future__ import annotations

import threading
import time
from datetime import date

import pytest

from agentic_librarian.ideas.finds import MOST_KEPT_WITHOUT_CATALOG
from agentic_librarian.ideas.turn_state import MAX_NEW_BOOKS
from test.unit.find_books_harness import (
    SOURCE,
    THREE,
    UNRELATED,
    FindBooks,
    World,
    garden,
    log_lines,
    siege,
    titles,
    vault,
    wait_for,
    web_book,
)
from test.unit.ideas_harness import Book, Library, key


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


def _new(*names: str) -> dict[str, dict]:
    return dict.fromkeys(names, SOURCE)


def test_the_rule_is_two_and_leaves_room_for_every_idea_of_a_search() -> None:
    """Two finds for each of three ideas could take six places of a turn's three: the room rule below holds that."""
    assert MOST_KEPT_WITHOUT_CATALOG == 2 and MAX_NEW_BOOKS == 3


def test_an_idea_the_catalog_does_not_meet_keeps_two_finds_and_never_looks_up_a_third(look, lines) -> None:
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second"), web_book("Third")]},
        sources=_new("First", "Second", "Third"),
    )

    answer = look(world)

    # The other two ideas found nothing: the second find fills the place in the asked count.
    assert titles(answer["books"]) == ["First", "Second"] and "in_reserve" not in answer
    assert [book["idea"] for book in answer["books"]] == [1, 1]
    assert all(book["from"] == "the web" for book in answer["books"])
    # The two lanes run side by side: which source was asked first is chance.
    assert sorted(world.looked_up) == ["First", "Second"]
    assert sorted(world.stored) == ["First", "Second"]
    assert sorted(world.queued) == sorted([str(key("First")), str(key("Second"))])
    (record,) = lines()
    heist = record["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["looked_up"], heist["dropped"]) == ("new", ["new"], 2, {})
    assert [each["came_to"] for each in heist["look_ups"]] == ["new", "new"]
    assert heist["web_problem"] is None and "missing" not in answer
    assert record["books"]["presented"] == 2 and record["books"]["from_web_alone"] == 2
    assert record["books"]["new_this_turn"] == 2


def test_a_second_find_stands_behind_every_other_ideas_best_book(look, lines) -> None:
    """Round by round: each idea's best book comes first, so the second find goes to the reserve here."""
    world = World(
        Library([siege(), garden()]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second"), web_book("Third")]},
        sources=_new("First", "Second", "Third"),
    )

    answer = look(world)

    assert titles(answer["books"]) == ["First", "Garden", "Siege"]
    assert titles(answer["in_reserve"]) == ["Second"]
    assert answer["in_reserve"][0]["idea"] == 1 and answer["in_reserve"][0]["from"] == "the web"
    assert sorted(world.stored) == sorted(world.looked_up) == ["First", "Second"]
    assert lines()[0]["books"] == {
        "presented": 3,
        "in_reserve": 1,
        "from_web_alone": 2,
        "new_to_us": 2,
        "re_reads": 0,
        "new_this_turn": 2,
    }


def test_with_one_usable_find_an_idea_keeps_that_one(look, lines) -> None:
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Real"), web_book("Invented")]},
        sources=_new("Real"),
    )

    answer = look(world)

    assert titles(answer["books"]) == ["Real"] and "in_reserve" not in answer
    assert world.looked_up == ["Real", "Invented"] and world.stored == ["Real"] and world.queued == [str(key("Real"))]
    heist = lines()[0]["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"not_found": 1})
    assert answer["left_out"] == {"was named by the web, and no such book was found": 1}


def test_an_idea_the_catalog_meets_keeps_one_find_as_before(look, lines) -> None:
    world = World(
        Library([vault()]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second"), web_book("Third")]},
        sources=_new("First", "Second", "Third"),
    )

    answer = look(world)

    assert titles(answer["books"]) == ["Vault", "First"] and "in_reserve" not in answer
    assert world.looked_up == ["First"] and world.stored == ["First"] and world.queued == [str(key("First"))]
    heist = lines()[0]["ideas"][0]
    assert (heist["good"], heist["kept"], heist["also_kept"], heist["looked_up"]) == (1, "new", [], 1)


def test_the_same_book_for_two_ideas_is_kept_once_and_the_other_idea_takes_its_next_two(look, lines) -> None:
    claimed = threading.Event()

    def heist_first(what: str, detail: str) -> None:
        if (what, detail) == ("sources", "Same"):
            claimed.set()
        elif (what, detail) == ("web", "siege story"):
            claimed.wait(10)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("Same")],
            "siege story": [web_book("Same: A Novel"), web_book("Walls"), web_book("Gate")],
        },
        sources=_new("Same", "Same: A Novel", "Walls", "Gate"),
        before=heist_first,
    )

    answer = look(world)

    assert titles(answer["books"]) == ["Same", "Walls", "Gate"] and "in_reserve" not in answer
    assert [book["idea"] for book in answer["books"]] == [1, 2, 2]
    assert sorted(world.looked_up) == ["Gate", "Same", "Walls"]
    assert sorted(world.stored) == ["Gate", "Same", "Walls"]
    heist, other, _ = lines()[0]["ideas"]
    assert (heist["kept"], heist["also_kept"]) == ("new", [])
    assert (other["kept"], other["also_kept"], other["dropped"]) == ("new", ["new"], {"same_book": 1})


@pytest.mark.parametrize(
    ("between", "why", "told"),
    [
        ("Read", "already_read", "read already"),
        ("Turned Down", "held_back", "on their To Read list, marked Not for me, or offered lately"),
        ("Love Story", "to_avoid", "has something they want to avoid"),
    ],
    ids=["read", "turned-down", "refused"],
)
def test_a_find_the_reader_may_not_be_offered_does_not_count_and_the_next_is_taken(
    look, lines, between, why, told
) -> None:
    """The web names three at most (`web.FINDS_PER_IDEA`): one that falls between two good ones costs no place."""
    ours = [Book("Read", ("x",), authors=("Wil Webb",)), Book("Turned Down", ("y",), authors=("Wil Webb",)), UNRELATED]
    world = World(
        Library(ours, held={"Turned Down"}, read=[("Read", date(2020, 1, 1), 2)]),
        THREE,
        web={"heist novel": [web_book("Good One"), web_book(between), web_book("Good Two")]},
        sources={**_new("Good One", "Good Two"), "Love Story": {"genres": ["Romance"]}},
    )

    answer = look(world, avoid=["romance"])

    assert titles(answer["books"]) == ["Good One", "Good Two"] and "in_reserve" not in answer
    asked_the_sources = ["Good One", "Love Story", "Good Two"] if between == "Love Story" else ["Good One", "Good Two"]
    assert sorted(world.looked_up) == sorted(asked_the_sources)  # a book of ours needs no source
    assert sorted(world.stored) == ["Good One", "Good Two"]
    assert sorted(world.queued) == sorted([str(key("Good One")), str(key("Good Two"))])
    heist = lines()[0]["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["looked_up"], heist["dropped"]) == ("new", ["new"], 3, {why: 1})
    assert answer["left_out"] == {told: 1}


def test_a_second_find_never_takes_the_place_another_ideas_first_find_needs(look, lines) -> None:
    """Three new books a turn: the stretch's only find comes late, and the heist's second must leave it a place."""
    second_decided = threading.Event()

    def stretch_last(what: str, detail: str) -> None:
        if (what, detail) == ("stored", "Heist Two"):
            second_decided.set()
        elif (what, detail) == ("sources", "Garden Find"):
            second_decided.wait(1.0)  # a heist second that took the place would be stored by now

    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("Heist One"), web_book("Heist Two")],
            "siege story": [web_book("Siege Find")],
            "garden memoir": [web_book("Garden Find")],
        },
        sources=_new("Heist One", "Heist Two", "Siege Find", "Garden Find"),
        before=stretch_last,
    )

    answer = look(world)

    assert sorted(world.stored) == ["Garden Find", "Heist One", "Siege Find"]
    assert titles(answer["books"]) == ["Heist One", "Garden Find", "Siege Find"] and "in_reserve" not in answer
    heist, _, stretch = lines()[0]["ideas"]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"no_room": 1})
    assert (stretch["kept"], stretch["dropped"]) == ("new", {})
    assert "Heist Two" in world.looked_up and len(world.queued) == 3


def test_a_known_book_takes_no_place_and_may_be_the_second_find_when_the_turn_is_full(look, lines) -> None:
    known = Book("Known", ("War",), authors=("Wil Webb",))
    world = World(
        Library([UNRELATED, known]),
        THREE,
        web={
            "heist novel": [web_book("Heist One"), web_book("Known")],
            "siege story": [web_book("Siege Find")],
            "garden memoir": [web_book("Garden Find")],
        },
        sources=_new("Heist One", "Siege Find", "Garden Find"),
    )

    answer = look(world)

    assert sorted(world.stored) == ["Garden Find", "Heist One", "Siege Find"]
    assert titles(answer["books"]) == ["Heist One", "Garden Find", "Siege Find"]
    assert titles(answer["in_reserve"]) == ["Known"] and answer["in_reserve"][0]["from"] == "the web"
    assert lines()[0]["ideas"][0]["also_kept"] == ["known"]


def test_a_second_find_that_does_not_come_in_time_is_dropped_and_the_answer_is_not_later(look, lines) -> None:
    released = threading.Event()
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Quick"), web_book("Slow")]},
        sources=_new("Quick", "Slow"),
        before=lambda what, detail: released.wait(20) if (what, detail) == ("sources", "Slow") else None,
    )
    look.limits(look_up=0.6)
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 5
    assert titles(answer["books"]) == ["Quick"] and "in_reserve" not in answer
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("find-books")])
    assert sorted(world.looked_up) == ["Quick", "Slow"]
    assert world.stored == ["Quick"] and world.queued == [str(key("Quick"))]
    (record,) = lines()
    heist = record["ideas"][0]
    assert (heist["kept"], heist["also_kept"]) == ("new", [])
    assert record["late"] == ["look_up_1"]
    # The idea has its book: the Librarian is not told that its finds could not be looked up.
    assert not any("idea 1" in line for line in answer.get("missing", []))


def test_the_two_look_ups_of_an_idea_run_side_by_side_not_one_after_the_other(look) -> None:
    """Each source request of the first find waits for the second's: one after the other, neither would come."""
    both = threading.Barrier(2, timeout=5)
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
        before=lambda what, _detail: both.wait() if what == "sources" else None,
    )
    started = time.monotonic()

    answer = look(world)

    assert time.monotonic() - started < 3 and not both.broken
    assert titles(answer["books"]) == ["First", "Second"] and sorted(world.stored) == ["First", "Second"]
