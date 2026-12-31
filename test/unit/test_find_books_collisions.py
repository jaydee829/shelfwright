"""A refusal that a wish also names (GH #409, gap 2; ADR-143).

Wherever the refusal was written (the Librarian's `avoid`, the Analyst's avoid list, or a refusal among its wishes), it
may be questioned only when the reader's latest message plainly asks for the thing: then it is held in the first search,
the Librarian is told, and a second search that leaves it out lets it go. In every other case it holds for the whole
reply, the Librarian is told that it holds, and its silence in a second search does not let it go.
"""

from __future__ import annotations

import json

import pytest

from agentic_librarian.ideas.cycle import find_books
from test.unit.find_books_harness import CLOSE, OTHER, STRETCH, FindBooks, World, log_lines, titles, vault
from test.unit.ideas_harness import Library, brainstorm

ASKED = "search again without it in avoid"
HELD = "holds for this whole reply"


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    return log_lines(capsys)


def _all(answer: dict) -> list[str]:
    return titles(answer["books"]) + titles(answer.get("in_reserve", []))


def _avoided(answer: dict) -> list[str]:
    return [entry["words"] for entry in answer.get("to_avoid", [])]


def _wished(answer: dict) -> list[str]:
    return [entry["words"] for entry in answer.get("asked_for", [])]


def _counts(line: dict) -> tuple[int, int]:
    return line["request"]["collisions_held"], line["request"]["collisions_asked"]


def _must_not(world: World, thing: str) -> list[bool]:
    return [f"MUST NOT HAVE\n- {thing}" in request.text for request in world.requests_to("Explorer")]


# --- S7: "No war novels, but something set in post-war Britain" --------------------------------------------------------


def _war_world(**analyst) -> World:
    return World(
        Library([vault("Trenches", genres=("War",)), vault("Clean")]), brainstorm(CLOSE, OTHER, STRETCH, **analyst)
    )


S7 = "No war novels, but something set in post-war Britain"
WAR_PATHS = {
    "analyst's avoid": {"asked_for": ["set in post-war Britain"], "avoid": ["war"]},
    "among the wishes": {"asked_for": ["no war", "set in post-war Britain"]},
}


@pytest.mark.parametrize("path", WAR_PATHS)
@pytest.mark.parametrize("passed_first", [[], ["war"]], ids=["S7 never passed", "S7b passed once"])
def test_a_refusal_the_message_makes_holds_beside_a_wish_that_names_its_word(look, lines, path, passed_first) -> None:
    """The reviewer's S7 and S7b. On main, with war under the Analyst's avoid, "post-war" put war in doubt and the
    Librarian's silence in the second search let it go: the war book was offered."""
    world = _war_world(**WAR_PATHS[path])

    with look.turn(world, S7):
        first = find_books("Something set in post-war Britain, no war.", avoid=passed_first)
        second = find_books("Another.", avoid=[])

    assert "Trenches" not in json.dumps([first, second])
    assert _all(first) == ["Clean"] and _all(second) == []  # Clean was given by the first search
    assert _avoided(first) == ["war"] == _avoided(second)
    for answer in (first, second):
        assert len(answer["unsettled"]) == 1 and '"war"' in answer["unsettled"][0]
        assert HELD in answer["unsettled"][0] and ASKED not in answer["unsettled"][0]
    assert all(_must_not(world, "war")) and len(_must_not(world, "war")) == 6
    one, two = lines()
    assert _counts(one) == (1, 0) == _counts(two)
    assert one["request"]["unsettled"] == 1 and one["request"]["ideas_refused"] == 0
    assert "war" not in json.dumps(one["request"]) and "Trenches" not in json.dumps([one, two])


# --- S8b: "No romance please", then a search for fantasy -----------------------------------------------------------------


def _fantasy_romance() -> Library:
    return Library([vault("Stolen Hearts", genres=("Fantasy", "Romance")), vault("Dragons", genres=("Fantasy",))])


@pytest.mark.parametrize(
    "analyst",
    [
        {"asked_for": ["no romance", "fantasy or romantic suspense"]},
        {"asked_for": ["fantasy or romantic suspense"], "avoid": ["romance"]},
    ],
    ids=["among the wishes", "analyst's avoid"],
)
def test_s8b_a_refusal_holds_when_a_kind_shares_its_word(look, lines, analyst) -> None:
    world = World(_fantasy_romance(), brainstorm(CLOSE, OTHER, STRETCH, **analyst))

    with look.turn(world, "No romance please"):
        first = find_books("Fantasy, no romance.")
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["fantasy"])
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second]) and _all(first) == ["Dragons"]
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert len(first["unsettled"]) == 1 and HELD in first["unsettled"][0]
    assert "unsettled" not in second  # no wish names it there: it is held without a word
    one, two = lines()
    assert _counts(one) == (1, 0) and _counts(two) == (0, 0)
    assert two["request"]["refusals_put_back"] == 1  # the turn held it; the Analyst had dropped it


# --- M1: the reader is torn, and the Analyst wrote both a refusal and a wish -------------------------------------------


def _torn_world() -> World:
    # A good match must have every wish: only a fantasy that is a romance or a mystery is one.
    books = [vault("Stolen Hearts", genres=("Fantasy", "Romance")), vault("Fae Clue", genres=("Fantasy", "Mystery"))]
    books.append(vault("Dragons", genres=("Fantasy",)))
    wishes = ["non-romance fantasy", "a romance or a mystery"]
    return World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=wishes))


def test_m1_a_refusal_the_reader_never_made_is_asked_about_when_they_ask_for_the_thing(look, lines) -> None:
    """The issue's own case. On main romance was held for the whole reply and the Librarian heard of it only in the
    second search: the reader got no romance at all."""
    world = _torn_world()

    with look.turn(world, "I'm torn between a fantasy and a romance. Surprise me!"):
        first = find_books("A fantasy or a romance.")
        second = find_books("A romance after all.", avoid=[])

    assert _all(first) == ["Fae Clue"] and "Stolen Hearts" not in json.dumps(first) and _avoided(first) == ["romance"]
    assert len(first["unsettled"]) == 1 and '"romance"' in first["unsettled"][0] and ASKED in first["unsettled"][0]
    assert _all(second) == ["Stolen Hearts"] and _avoided(second) == [] and "unsettled" not in second
    assert _wished(second) == ["fantasy", "a romance or a mystery"]
    assert not any(_must_not(world, "romance")[3:])  # the second search's web is not told to refuse it
    one, two = lines()
    assert _counts(one) == (0, 1) and _counts(two) == (0, 0)
    assert one["request"]["ideas_refused"] == 0


def test_m1_the_same_wishes_hold_the_refusal_when_the_message_refuses_the_thing(look, lines) -> None:
    world = _torn_world()

    with look.turn(world, "Fantasy, but no romance"):
        first = find_books("Fantasy without romance.")
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second]) and _all(first) == ["Fae Clue"]
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert HELD in first["unsettled"][0] and HELD in second["unsettled"][0]
    assert _counts(lines()[0]) == (1, 0)


# --- M3, M4, M5: a romantic city ------------------------------------------------------------------------------------------

PARIS = "set in Paris, a romantic city"
ROMANCE_PATHS = {
    "analyst's avoid": {"asked_for": [PARIS], "avoid": ["romance"]},
    "among the wishes": {"asked_for": ["no romance", PARIS]},
}


def _paris_world(path: str) -> World:
    books = [vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]
    return World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, **ROMANCE_PATHS[path]))


@pytest.mark.parametrize("path", ROMANCE_PATHS)
@pytest.mark.parametrize(
    ("message", "passed_first"),
    [
        # M3: the message names romance twice before its refusal, and once after it.
        ("Loved the romance in that one! But no romance this time. Something set in Paris, a romantic city.", []),
        # M4: the refusal was made earlier in the chat; the Librarian passes it once.
        ("Something set in Paris, please.", ["romance"]),
    ],
    ids=["M3", "M4"],
)
def test_a_refusal_holds_for_the_whole_reply_when_the_message_does_not_plainly_ask(
    look, lines, path, message, passed_first
) -> None:
    world = _paris_world(path)

    with look.turn(world, message):
        first = find_books("Something set in Paris.", avoid=passed_first)
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second])
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert all(HELD in answer["unsettled"][0] and len(answer["unsettled"]) == 1 for answer in (first, second))
    assert all(_must_not(world, "romance"))
    assert [_counts(line) for line in lines()] == [(1, 0), (1, 0)]


def test_m5_a_refusal_the_analyst_invents_among_the_wishes_holds_and_the_librarian_is_told(look, lines) -> None:
    """Nobody refused romance. Held all the same, as on main: romance books are lost for this reply, and now the
    Librarian hears it and can ask."""
    world = _paris_world("among the wishes")

    answer = look(world, "Something set in Paris.", message="Something set in Paris, please.")

    assert "Stolen Hearts" not in json.dumps(answer) and _avoided(answer) == ["romance"]
    assert len(answer["unsettled"]) == 1 and HELD in answer["unsettled"][0]
    assert _counts(lines()[0]) == (1, 0)


# --- the reader plainly asks: questioned, as before ---------------------------------------------------------------------


@pytest.mark.parametrize("path", ROMANCE_PATHS)
@pytest.mark.parametrize(
    "message", ["A romance set in Paris would be lovely", "I'd like a romance set in Paris", "I would like a romance"]
)
def test_a_refusal_is_asked_about_when_the_message_plainly_asks_for_the_thing(look, lines, path, message) -> None:
    """ "I'd like" asks: only "like" before what it compares with ("something like X") compares."""
    world = _paris_world(path)

    with look.turn(world, message):
        first = find_books("A romance in Paris.", avoid=["romance"])
        second = find_books("They want a romance after all.", avoid=[])

    assert "Stolen Hearts" not in json.dumps(first) and _avoided(first) == ["romance"]
    assert len(first["unsettled"]) == 1 and ASKED in first["unsettled"][0]
    assert _all(second) == ["Stolen Hearts"] and _avoided(second) == [] and "unsettled" not in second
    assert [_counts(line) for line in lines()] == [(0, 1), (0, 0)]


def test_a_refusal_asked_about_stands_when_the_librarian_passes_it_again(look) -> None:
    world = _paris_world("analyst's avoid")

    with look.turn(world, "A romance set in Paris would be lovely"):
        find_books("A romance in Paris.", avoid=["romance"])
        second = find_books("They meant no romance.", avoid=["romance"])

    assert "Stolen Hearts" not in json.dumps(second) and _avoided(second) == ["romance"]
    assert "unsettled" not in second


def test_something_like_a_romance_is_a_comparison_and_holds(look) -> None:
    world = _paris_world("analyst's avoid")

    with look.turn(world, "Something like a romance, set in Paris"):
        first = find_books("Something in Paris.", avoid=["romance"])
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second])
    assert HELD in first["unsettled"][0]
