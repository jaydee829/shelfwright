"""`find_books`: an idea that the catalog does not meet keeps up to two finds from the web (GH #414, ADR-124).

The owner, 30 December: "Two web finds for an idea with no catalog match: yes." It costs one more look-up, never
another web search. Whole searches over the made-up world of `find_books_harness.py`.
"""

from __future__ import annotations

import random
import threading
import time
from datetime import date

import pytest

from agentic_librarian.core import background
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.core.user_context import as_user
from agentic_librarian.ideas import cycle, finds
from agentic_librarian.ideas.finds import LANE_SESSIONS, MOST_KEPT_WITHOUT_CATALOG, SECOND_FIND_GRACE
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
from test.unit.ideas_harness import READER, Book, Library, key


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


@pytest.fixture
def ideas_here(monkeypatch) -> list[finds._OneIdea]:
    """The ideas' look-ups begun in this test. A probe on `_OneIdea` heeds only these: a late thread of an earlier test
    may still call into the class after its reply (GH #442)."""
    made: list[finds._OneIdea] = []
    real = finds._OneIdea.__init__

    def init(self, *args, **kwargs) -> None:
        real(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(finds._OneIdea, "__init__", init)
    return made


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


# --- review of PR #424: the order of places, a place given back, the grace, the catalog's answer ------------------------


def test_the_webs_best_find_is_not_displaced_by_its_second_when_the_turn_is_full(look, lines) -> None:
    """Best's sources answer a second later than its second's. Places go in the web's order, so Best holds the heist's
    first place whichever answers first, and the second finds no room (on main the heist kept Best alone)."""
    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("Best"), web_book("Second")],
            "siege story": [web_book("Siege Find")],
            "garden memoir": [web_book("Garden Find")],
        },
        sources=_new("Best", "Second", "Siege Find", "Garden Find"),
        before=lambda what, detail: time.sleep(1.0) if (what, detail) == ("sources", "Best") else None,
    )

    answer = look(world)

    assert sorted(world.stored) == ["Best", "Garden Find", "Siege Find"]
    assert titles(answer["books"]) == ["Best", "Garden Find", "Siege Find"] and "in_reserve" not in answer
    heist = lines()[0]["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"no_room": 1})


def test_a_place_given_back_lets_the_waiting_lane_take_it_at_once(look, lines) -> None:
    """The heist's first find takes the place and its write fails, while its second waits for the siege, whose look-up
    outlasts the heist's limit. The second takes the place given back at once (on main: Bad fails, then Good)."""

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("web", "siege story"):
            time.sleep(0.5)
        elif (what, detail) == ("sources", "Slow"):
            time.sleep(4)
        elif (what, detail) == ("sources", "Good"):
            time.sleep(0.1)
        elif (what, detail) == ("stored", "Bad"):
            time.sleep(0.3)
            raise RuntimeError("the write failed")

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Bad"), web_book("Good")], "siege story": [web_book("Slow")]},
        sources=_new("Bad", "Good", "Slow"),
        before=hooks,
    )
    look.limits(look_up=1.5)

    answer = look(world)

    assert titles(answer["books"]) == ["Good"] and world.stored == ["Good"] and world.queued == [str(key("Good"))]
    heist = lines()[0]["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"failed": 1})


def test_no_session_is_open_while_a_lane_waits_for_a_place(look, monkeypatch, ideas_here) -> None:
    """House rule 3, measured: the heist's second waits for the siege's first while holding no session. The order is
    pinned: the second asks once the first holds its place, and the siege's find answers only after that."""
    first_stored, further_asked = threading.Event(), threading.Event()

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("stored", "First"):
            first_stored.set()
        elif (what, detail) == ("sources", "Second"):
            assert first_stored.wait(5)
        elif (what, detail) == ("sources", "Siege Find"):
            assert further_asked.wait(5)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")], "siege story": [web_book("Siege Find")]},
        sources=_new("First", "Second", "Siege Find"),
        before=hooks,
    )
    at_the_wait: list[tuple[int, int]] = []
    real = finds._OneIdea.take_place

    def counted(self, place: int) -> bool:
        if self not in ideas_here:
            return real(self, place)
        at_the_wait.append((world._open[threading.get_ident()], self._places))
        if self.number == 0 and self._places:
            further_asked.set()
        return real(self, place)

    monkeypatch.setattr(finds._OneIdea, "take_place", counted)

    answer = look(world)

    assert sorted(titles(answer["books"])) == ["First", "Second", "Siege Find"]
    assert any(places for _, places in at_the_wait)  # a further place was waited for
    assert [open_ for open_, _ in at_the_wait] == [0] * len(at_the_wait)


def test_a_lane_that_raises_holds_neither_the_other_ideas_nor_the_reply(look, monkeypatch) -> None:
    real = finds._look_up

    def breaks(find, *args, **kwargs):
        if find.title == "Breaks":
            time.sleep(0.3)
            raise RuntimeError("the lane broke")
        return real(find, *args, **kwargs)

    monkeypatch.setattr(finds, "_look_up", breaks)
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")], "siege story": [web_book("Breaks")]},
        sources=_new("First", "Second"),
    )
    started = time.monotonic()

    answer = look(world)

    assert time.monotonic() - started < 3
    assert titles(answer["books"]) == ["First", "Second"] and sorted(world.stored) == ["First", "Second"]


def test_an_idea_whose_web_failed_holds_no_place_open(look) -> None:
    """The siege's web fails before anything is looked up: the heist's second does not wait for it."""

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("web", "siege story"):
            raise RuntimeError("the web is down")
        if (what, detail) == ("sources", "Second"):
            time.sleep(0.2)  # the first takes the first place, so the second is a further one and would wait

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
        before=hooks,
    )
    started = time.monotonic()

    answer = look(world)

    assert time.monotonic() - started < 5
    assert titles(answer["books"]) == ["First", "Second"] and sorted(world.stored) == ["First", "Second"]


class _Closings:
    """When each idea's look-ups were closed (`_OneIdea.ended`), by its place in the search, and an event for each.
    Its late look-ups are counted by then, so a reply made afterwards has them in its record."""

    def __init__(self) -> None:
        self.at: dict[int, list[float]] = {number: [] for number in range(3)}
        self.event = {number: threading.Event() for number in range(3)}


@pytest.fixture
def closings(monkeypatch, ideas_here) -> _Closings:
    noted = _Closings()
    real = finds._OneIdea.ended

    def ended(self) -> None:
        real(self)
        if self not in ideas_here:
            return
        noted.at[self.number].append(time.monotonic())
        noted.event[self.number].set()

    monkeypatch.setattr(finds._OneIdea, "ended", ended)
    return noted


def test_the_wait_for_a_place_ends_with_the_ideas_time_when_another_idea_looks_past_it(look, lines, closings) -> None:
    """Each idea's time runs from its own web answer, so which idea's time ends first is pinned with events (GH #442:
    on a busy runner the siege's answer came first, its time ended while the heist's second still had some, and the
    second rightly took the place, as in the test below). Here the siege's web answers only once the heist's look-ups
    are closed, so the siege may need a place for its first find all through the heist's time."""
    first_stored, release = threading.Event(), threading.Event()
    heist_answered: list[float] = []

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("web", "heist novel"):
            heist_answered.append(time.monotonic())
        elif (what, detail) == ("stored", "First"):
            first_stored.set()
        elif (what, detail) == ("sources", "Second"):
            assert first_stored.wait(5)  # the first holds the first place, so the second's is a further one
        elif (what, detail) == ("web", "siege story"):
            assert closings.event[0].wait(5)
        elif (what, detail) == ("sources", "Siege Slow"):
            release.wait(10)  # far past both limits: a wait that ran to it would take this long

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")], "siege story": [web_book("Siege Slow")]},
        sources=_new("First", "Second", "Siege Slow"),
        before=hooks,
    )
    look.limits(look_up=1.0)

    try:
        answer = look(world)
    finally:
        release.set()

    # The heist's wait ran to its limit (1 s) and ended with it: a wide margin for a busy host, far short of the siege's.
    (heist_closed,) = closings.at[0]
    assert 1.0 <= heist_closed - heist_answered[0] < 1.0 + 1.5
    assert titles(answer["books"]) == ["First"] and world.stored == ["First"] and world.queued == [str(key("First"))]
    heist, siege_, _ = lines()[0]["ideas"]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"late": 1})  # late, not no_room
    # Not the siege's late count: the reply does not wait for its look-ups to be closed (`_what_came`).
    assert siege_["kept"] is None


def test_once_another_ideas_time_is_up_a_further_find_takes_the_place(look, lines, closings) -> None:
    """The other order of the test above (GH #442): the siege's time ends before the heist's second asks. The siege
    needs no place any more (its look-up is closed and stores nothing), so the second takes one within its own time."""
    release = threading.Event()

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("web", "heist novel"):
            assert closings.event[1].wait(5)  # the heist's time starts once the siege's has ended
        elif (what, detail) == ("sources", "Siege Slow"):
            release.wait(10)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")], "siege story": [web_book("Siege Slow")]},
        sources=_new("First", "Second", "Siege Slow"),
        before=hooks,
    )
    look.limits(look_up=1.0)
    started = time.monotonic()

    try:
        answer = look(world)
    finally:
        release.set()

    assert time.monotonic() - started < 1.0 + 2.5  # the siege's limit, then the heist's two finds at once
    assert titles(answer["books"]) == ["First", "Second"] and sorted(world.stored) == ["First", "Second"]
    assert sorted(world.queued) == sorted([str(key("First")), str(key("Second"))])
    heist, siege_, _ = lines()[0]["ideas"]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", ["new"], {})
    assert (siege_["kept"], siege_["dropped"]) == (None, {"late": 1})


def test_once_the_rest_is_settled_a_slow_second_find_has_only_its_grace(look, lines) -> None:
    """The heist keeps a book of ours at once; its second's sources take long. The reply waits the grace, not the
    look-up: on main it answered when the other ideas were done."""
    known = Book("Known", ("War",), authors=("Wil Webb",))
    world = World(
        Library([UNRELATED, known]),
        THREE,
        web={"heist novel": [web_book("Known"), web_book("Slow New")]},
        sources=_new("Slow New"),
        before=lambda what, detail: time.sleep(4) if (what, detail) == ("sources", "Slow New") else None,
    )
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started

    assert SECOND_FIND_GRACE <= took < SECOND_FIND_GRACE + 1.5
    assert titles(answer["books"]) == ["Known"]
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("find-books")])
    assert world.stored == [] and world.queued == []  # closed: its sources answered after the grace, nothing stored
    (record,) = lines()
    assert (record["ideas"][0]["also_kept"], record["ideas"][0]["dropped"]) == ([], {"late": 1})
    assert record["late"] == ["look_up_1"]  # an idea that kept a book counts as late for its second (unlike main)


def test_the_lanes_of_a_search_hold_at_most_their_share_of_the_pool(look) -> None:
    """Six lanes, each with a session at the same moment: they hold no more than `LANE_SESSIONS` at once. A lane's
    session is held until the share is full (or 2 s), so that a slow start of some lanes does not keep them apart."""

    def hold(what: str, detail: str) -> None:
        if what == "session" and detail.startswith("find-books-look-up"):
            wait_for(lambda: world.most_lane_sessions >= LANE_SESSIONS, 2.0)
            time.sleep(0.2)  # room for a lane past the share, if the share leaked, to be counted

    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            kind: [web_book(f"{kind} 1"), web_book(f"{kind} 2")]
            for kind in ("heist novel", "siege story", "garden memoir")
        },
        sources=_new(*(f"{kind} {n}" for kind in ("heist novel", "siege story", "garden memoir") for n in (1, 2))),
        before=hold,
    )

    look(world)

    assert LANE_SESSIONS == 5 and world.most_lane_sessions == LANE_SESSIONS
    assert len(world.looked_up) == 6


def test_two_spellings_of_one_book_in_two_lanes_are_kept_once(look, lines) -> None:
    """The catalog's creation lock gives both one work: the second is the same book, not a second find."""
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Le Livre"), web_book("The Book")]},
        sources=_new("Le Livre"),
    )
    real = world.find_existing

    def one_work(session, title: str, author: str):
        return real(session, "Le Livre" if title == "The Book" else title, author)

    world.find_existing = one_work
    world.sources["The Book"] = SOURCE

    answer = look(world)

    assert titles(answer["books"]) == ["Le Livre"]
    heist = lines()[0]["ideas"][0]
    assert (heist["kept"], heist["also_kept"], heist["dropped"]) == ("new", [], {"same_book": 1})


def test_a_catalog_that_answers_too_late_leaves_the_idea_one_find(look, lines) -> None:
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
        before=lambda what, detail: time.sleep(1.0) if (what, detail) == ("session", "find-books-catalog") else None,
    )
    look.limits(catalog=0.3)

    answer = look(world)

    assert titles(answer["books"]) == ["First"] and world.looked_up == ["First"] and world.stored == ["First"]
    assert lines()[0]["ideas"][0]["also_kept"] == []


def test_a_catalog_whose_search_failed_leaves_the_idea_two_finds(look, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise RuntimeError("the catalog is down")

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
    )
    with look.turn(world):
        monkeypatch.setattr(cycle, "search_for_ideas", broken)
        answer = cycle.find_books("One.")

    assert titles(answer["books"]) == ["First", "Second"] and sorted(world.stored) == ["First", "Second"]


# --- recheck of PR #424: an idea that is settled, the order of further places, the grace, the share of the pool ---------


def test_an_idea_whose_finds_all_fall_does_not_hold_the_others_seconds_for_the_whole_limit(look, lines) -> None:
    """The garden's finds are found by no source. It is settled once both have fallen, so the heist's and the siege's
    seconds do not wait for it; the third place goes to the heist's second, the idea before (on main: 0.02 s)."""
    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("A1"), web_book("A2")],
            "siege story": [web_book("B1"), web_book("B2")],
            "garden memoir": [web_book("C1"), web_book("C2")],
        },
        sources=_new("A1", "A2", "B1", "B2"),
    )
    started = time.monotonic()

    answer = look(world)

    assert time.monotonic() - started < 3
    assert sorted(world.stored) == ["A1", "A2", "B1"]
    assert titles(answer["books"]) == ["A1", "B1", "A2"] and "in_reserve" not in answer
    heist, siege, stretch = lines()[0]["ideas"]
    assert (heist["also_kept"], heist["dropped"]) == (["new"], {})
    assert (siege["also_kept"], siege["dropped"]) == ([], {"no_room": 1})
    assert (stretch["kept"], stretch["dropped"]) == (None, {"not_found": 2})


def test_a_second_lane_waiting_for_a_slow_catalog_gives_up_when_its_idea_has_nothing_left(look, lines) -> None:
    """The heist's one find falls while its second lane still waits for the catalog's answer: the idea is settled and
    its look-ups end then, not when the catalog answers."""
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Nowhere")]},
        before=lambda what, detail: time.sleep(2.0) if (what, detail) == ("session", "find-books-catalog") else None,
    )

    look(world)

    (record,) = lines()
    assert record["seconds"]["look_up"] < 1.0 and record["ideas"][0]["dropped"] == {"not_found": 1}


def test_a_second_find_after_a_known_first_does_not_take_another_ideas_only_place(look, lines) -> None:
    """One place left in the turn. The heist keeps a book of ours first; its second, new, waits as a further place and
    leaves the place to the siege's only find."""
    known = Book("Known", ("War",), authors=("Wil Webb",))
    world = World(
        Library([UNRELATED, known]),
        THREE,
        web={"heist novel": [web_book("Known"), web_book("Heist New")], "siege story": [web_book("Siege New")]},
        sources=_new("Heist New", "Siege New"),
        before=lambda what, detail: time.sleep(0.5) if (what, detail) == ("sources", "Siege New") else None,
    )
    with look.turn(world) as state:
        state._new_books = 2
        answer = cycle.find_books("Their next book.")

    assert world.stored == ["Siege New"] and titles(answer["books"]) == ["Known", "Siege New"]
    assert lines()[0]["ideas"][0]["dropped"] == {"no_room": 1}


def test_a_second_find_being_checked_when_the_grace_ends_is_waited_for_and_offered(look) -> None:
    stored = threading.Event()

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("stored", "Second"):
            stored.set()
        elif what == "session" and "second" in detail and stored.is_set():
            time.sleep(3)  # the check after the write

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
        before=hooks,
    )

    answer = look(world)

    shown = titles(answer["books"]) + titles(answer.get("in_reserve", []))
    assert sorted(world.stored) == sorted(shown)


def test_the_reply_waits_at_most_the_grace_for_a_second_whose_sources_are_slow(look) -> None:
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Slow")]},
        sources=_new("First", "Slow"),
        before=lambda what, detail: time.sleep(6) if (what, detail) == ("sources", "Slow") else None,
    )
    started = time.monotonic()

    answer = look(world)

    assert titles(answer["books"]) == ["First"] and time.monotonic() - started < SECOND_FIND_GRACE + 1.5


def test_the_grace_begins_only_once_the_other_ideas_are_settled(look) -> None:
    """The siege's find takes 2 s, longer than the grace, and the heist's second answers once the siege's is stored: the
    grace runs from the siege's, so the second is kept (a grace from the heist's first would have ended at 1.5 s)."""
    siege_stored = threading.Event()

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("sources", "Siege Find"):
            time.sleep(2.0)
        elif (what, detail) == ("stored", "Siege Find"):
            siege_stored.set()
        elif (what, detail) == ("sources", "Second"):
            assert siege_stored.wait(5)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")], "siege story": [web_book("Siege Find")]},
        sources=_new("First", "Second", "Siege Find"),
        before=hooks,
    )

    answer = look(world)

    assert sorted(world.stored) == ["First", "Second", "Siege Find"]
    assert titles(answer["books"]) == ["First", "Siege Find", "Second"]


def test_the_close_stops_a_second_find_between_its_two_questions(look, monkeypatch) -> None:
    """The grace ends while the second find's series are planned, after its place was taken: it is not stored."""
    from agentic_librarian.enrichment import two_phase

    planned = two_phase._plan_series

    def slow_for_second(row: dict) -> None:
        if row.get("Title") == "Second":
            time.sleep(3)
        planned(row)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("First"), web_book("Second")]},
        sources=_new("First", "Second"),
    )
    look.install(world)  # outside a chat no turn ends with the reply, so only the close can stop it
    monkeypatch.setattr(two_phase, "_plan_series", slow_for_second)
    with as_user(READER):
        answer = cycle.find_books("One.")

    assert titles(answer["books"]) == ["First"]
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("find-books")])
    assert world.stored == ["First"] and world.queued == [str(key("First"))]


def test_a_place_given_back_puts_its_idea_back_among_those_that_need_one(look, lines) -> None:
    """Two places left. The heist's first write fails and gives its place back; the siege's second, asking then, must
    wait for the heist's next find instead of taking the place."""

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("stored", "Bad"):
            time.sleep(0.3)
            raise RuntimeError("the write failed")
        if (what, detail) == ("sources", "Good"):
            time.sleep(1.0)
        if (what, detail) == ("sources", "B2"):
            time.sleep(0.6)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Bad"), web_book("Good")], "siege story": [web_book("B1"), web_book("B2")]},
        sources=_new("Bad", "Good", "B1", "B2"),
        before=hooks,
    )
    with look.turn(world) as state:
        state._new_books = 1
        answer = cycle.find_books("One.")

    assert sorted(world.stored) == ["B1", "Good"] and titles(answer["books"]) == ["Good", "B1"]
    assert lines()[0]["ideas"][1]["dropped"] == {"no_room": 1}


@pytest.mark.parametrize("seed", range(12))
def test_the_same_finds_give_the_same_books_whatever_the_latencies(look, seed) -> None:
    rng = random.Random(seed)
    delays = {title: rng.uniform(0, 0.4) for title in ("A1", "A2", "A3", "S1", "G1")}
    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("A1"), web_book("A2"), web_book("A3")],
            "siege story": [web_book("S1")],
            "garden memoir": [web_book("G1")],
        },
        sources=_new(*delays),
        before=lambda what, detail: time.sleep(delays[detail]) if what == "sources" and detail in delays else None,
    )

    answer = look(world)

    assert titles(answer["books"]) == ["A1", "G1", "S1"], delays
    assert sorted(world.stored) == ["A1", "G1", "S1"]


@pytest.mark.parametrize("seed", range(8))
def test_the_third_place_goes_to_the_earlier_ideas_second_whatever_the_latencies(look, seed) -> None:
    rng = random.Random(100 + seed)
    delays = {title: rng.uniform(0, 0.4) for title in ("A1", "A2", "B1", "B2", "C1", "C2")}
    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("A1"), web_book("A2")],
            "siege story": [web_book("B1"), web_book("B2")],
            "garden memoir": [web_book("C1"), web_book("C2")],
        },
        sources=_new("A1", "A2", "B1", "B2"),
        before=lambda what, detail: time.sleep(delays[detail]) if what == "sources" and detail in delays else None,
    )

    look(world)

    assert sorted(world.stored) == ["A1", "A2", "B1"], delays


def test_three_seconds_after_books_of_ours_all_end_in_time(look) -> None:
    known = [Book(f"K{n}", ("War",), authors=("Wil Webb",)) for n in "ABC"]
    world = World(
        Library([UNRELATED, *known]),
        THREE,
        web={
            "heist novel": [web_book("KA"), web_book("NA")],
            "siege story": [web_book("KB"), web_book("NB")],
            "garden memoir": [web_book("KC"), web_book("NC")],
        },
        sources=_new("NA", "NB", "NC"),
        before=lambda what, _detail: time.sleep(0.3) if what == "sources" else None,
    )
    started = time.monotonic()

    look(world)

    assert time.monotonic() - started < 4 and sorted(world.stored) == ["NA", "NB", "NC"]
    assert wait_for(lambda: not [t for t in threading.enumerate() if t.name.startswith("find-books")])


def test_the_share_of_the_pool_is_given_back_when_a_session_fails() -> None:
    """`DatabaseManager.get_session` holds the share for the session alone, also when the work inside it raises, and a
    session inside another takes none of its own."""
    from unittest.mock import MagicMock

    from agentic_librarian.db.session import DatabaseManager, sessions_within

    manager = DatabaseManager.__new__(DatabaseManager)
    manager._initialize = lambda: None
    manager._SessionFactory = MagicMock
    share = threading.BoundedSemaphore(1)

    with sessions_within(share):
        with pytest.raises(RuntimeError), manager.get_session():
            assert not share.acquire(blocking=False)
            raise RuntimeError("the statement failed")
        nested = background.start(lambda: _nested(manager), "nested-session")
        # A nested session that took a share of its own would block on a share of one: fail at once, not hang.
        assert TimeLeft(5).wait(nested), "a session inside another waited for a share"
        nested.result()

    assert share.acquire(blocking=False)


def _nested(manager) -> None:
    with manager.get_session(), manager.get_session():
        pass


def _manager(events: list[str], *, commit_raises: bool = False, factory_raises: bool = False):
    """A `DatabaseManager` whose sessions note what is done with them."""
    from unittest.mock import MagicMock

    from agentic_librarian.db.session import DatabaseManager

    manager = DatabaseManager.__new__(DatabaseManager)
    manager._initialize = lambda: events.append("init")

    def commit() -> None:
        events.append("commit")
        if commit_raises:
            raise RuntimeError("the commit failed")

    def factory():
        if factory_raises:
            raise ConnectionError("no connection")
        session = MagicMock()
        session.commit.side_effect = commit
        session.rollback.side_effect = lambda: events.append("rollback")
        session.close.side_effect = lambda: events.append("close")
        return session

    manager._SessionFactory = factory
    return manager


def test_without_a_share_the_order_and_the_errors_are_as_before() -> None:
    """Production's path everywhere but the search's lanes: no share is set, and a session is what it was on main."""
    from agentic_librarian.db import session as db_session

    assert db_session._pool_share.get() is None
    events: list[str] = []
    with _manager(events).get_session():
        events.append("body")
    assert events == ["init", "body", "commit", "close"]

    events.clear()
    error = ValueError("in the body")
    with pytest.raises(ValueError) as raised, _manager(events).get_session():
        raise error
    assert raised.value is error and events == ["init", "rollback", "close"]

    events.clear()
    with pytest.raises(RuntimeError, match="the commit failed"), _manager(events, commit_raises=True).get_session():
        pass
    assert events == ["init", "commit", "rollback", "close"]

    events.clear()
    with pytest.raises(ConnectionError), _manager(events, factory_raises=True).get_session():
        pass
    assert events == ["init"]

    events.clear()
    with pytest.raises(KeyboardInterrupt), _manager(events).get_session():
        raise KeyboardInterrupt
    assert events == ["init", "close"]  # a cancel is not rolled back, as before


@pytest.mark.parametrize(
    ("write", "fails", "stored"),
    [(0.0, False, ["A1", "A2", "B1"]), (0.6, False, ["A1", "A2", "B1"]), (0.6, True, ["A2", "B1", "B2"])],
    ids=["quick-write", "slow-write", "slow-write-fails"],
)
def test_an_earlier_idea_with_its_first_write_under_way_keeps_its_turn_for_a_further_place(
    look, write, fails, stored
) -> None:
    """Codex, PR #424: the heist holds its first place while A1 is written, so the siege's second waits for the heist's
    second whatever the write takes. When that write fails, the place is given back and the waits go on at once."""

    def hooks(what: str, detail: str) -> None:
        if (what, detail) == ("stored", "A1"):
            time.sleep(write)
            if fails:
                raise RuntimeError("the write failed")
        elif (what, detail) == ("sources", "A2"):
            time.sleep(0.3)

    world = World(
        Library([UNRELATED]),
        THREE,
        web={
            "heist novel": [web_book("A1"), web_book("A2")],
            "siege story": [web_book("B1"), web_book("B2")],
            "garden memoir": [web_book("C1")],
        },
        sources=_new("A1", "A2", "B1", "B2"),
        before=hooks,
    )
    started = time.monotonic()

    look(world)

    assert sorted(world.stored) == stored and time.monotonic() - started < 3


def test_a_known_first_find_is_kept_before_its_look_up_stops_holding_back_the_second(
    look, lines, monkeypatch, ideas_here
) -> None:
    """Codex, PR #424: between the known first find's look-up ending and its being kept, the second lane must not read
    "nothing kept, no place, nothing earlier under way" and take a first place. The second is made to wait for its place
    behind the first, and the gap is held open until the second has answered, so that it is tested, not hoped for."""
    known = Book("Known", ("War",), authors=("Wil Webb",))
    second_asked = threading.Event()
    world = World(
        Library([UNRELATED, known]),
        THREE,
        web={"heist novel": [web_book("Known"), web_book("Heist New")], "siege story": [web_book("Siege New")]},
        sources=_new("Heist New", "Siege New"),
        before=lambda what, detail: time.sleep(1.0) if (what, detail) == ("sources", "Siege New") else None,
    )
    real_existing = world.find_existing

    def existing(session, title: str, author: str):
        if title == "Known":
            assert second_asked.wait(5), "the second never asked for its place"
        return real_existing(session, title, author)

    world.find_existing = existing
    answered = threading.Event()
    real_place, real_keep = finds._OneIdea.take_place, finds.LookedUp.keep

    def place(self, at: int) -> bool:
        heist = self.number == 0 and self in ideas_here
        if heist:
            second_asked.set()
        try:
            return real_place(self, at)
        finally:
            if heist:
                answered.set()

    def keep(self, at: int, kept) -> None:
        if kept.book.title == "Known":
            answered.wait(1.0)  # a second that took a place in the gap has answered by now
        real_keep(self, at, kept)

    monkeypatch.setattr(finds._OneIdea, "take_place", place)
    monkeypatch.setattr(finds.LookedUp, "keep", keep)
    with look.turn(world) as state:
        state._new_books = 2  # one place left in the turn, which the siege's only find needs
        answer = cycle.find_books("Their next book.")

    assert world.stored == ["Siege New"] and titles(answer["books"]) == ["Known", "Siege New"]
    assert lines()[0]["ideas"][0]["dropped"] == {"no_room": 1}
