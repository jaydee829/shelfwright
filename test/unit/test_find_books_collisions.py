"""A refusal that a wish also names (GH #409, gap 2; ADR-143).

A refusal on an avoid list (the Librarian's `avoid`, the Analyst's avoid list) may be questioned only when the reader's
latest message plainly asks for the thing (`phrases.reader_asks_for`): then it is held in the first search, the Librarian
is told, and a second search that leaves it out lets it go. A refusal the Analyst wrote among its wishes is never
questioned, as on main. In every other case it holds for the whole reply, the Librarian is told that it holds, and
nothing in the turn lets it go: not its silence in a second search, not the give-up at once.
"""

from __future__ import annotations

import json

import pytest

from agentic_librarian.ideas.cycle import find_books
from test.unit.find_books_harness import CLOSE, OTHER, STRETCH, FindBooks, World, log_lines, titles, vault
from test.unit.ideas_harness import Library, brainstorm

ASKED = "search again without it in avoid"
HELD = "holds for this whole reply"
GIVEN_UP = "the reader asks for it in this message"
NOT_ASKED = "the reader's latest message does not plainly ask for it"
AMONG_WISHES = "is both asked for and written among what the reader refuses"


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


def _counts(line: dict) -> tuple[int, int, int]:
    """Held, asked, given up at once: each refusal counted in the first search of the turn where it collided."""
    asked = line["request"]
    return asked["collisions_held"], asked["collisions_asked"], asked["collisions_given_up"]


def _must_not(world: World, thing: str) -> list[bool]:
    return [f"MUST NOT HAVE\n- {thing}" in request.text for request in world.requests_to("Explorer")]


WAR_PATHS = {
    "analyst's avoid": {"asked_for": ["set in post-war Britain"], "avoid": ["war"]},
    "among the wishes": {"asked_for": ["no war", "set in post-war Britain"]},
}
PARIS = "set in Paris, a romantic city"
ROMANCE_PATHS = {
    "analyst's avoid": {"asked_for": [PARIS], "avoid": ["romance"]},
    "among the wishes": {"asked_for": ["no romance", PARIS]},
}
LIBRARIAN = {"never passed": [], "passed once": ["{thing}"]}


def _world(thing: str, path: str) -> tuple[World, str]:
    """The refused book and a clean one, and the Analyst's two lists with the refusal in one of them."""
    refused = "Trenches" if thing == "war" else "Stolen Hearts"
    lists = (WAR_PATHS if thing == "war" else ROMANCE_PATHS)[path]
    books = [vault(refused, genres=(thing.title(),)), vault("Clean")]
    return World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, **lists)), refused


def _two_searches(look, world: World, message: str, passed_first: list[str], request: str = "One.") -> tuple:
    with look.turn(world, message):
        first = find_books(request, avoid=passed_first)
        second = find_books("Another.", avoid=[])
    return first, second


def _assert_held(
    world: World, refused: str, thing: str, first: dict, second: dict, lines: list[dict], *, among_wishes: bool = False
) -> None:
    """Held for the whole reply, and the Librarian told so in words that are true of where the refusal was written."""
    said, not_said = (AMONG_WISHES, NOT_ASKED) if among_wishes else (NOT_ASKED, AMONG_WISHES)
    assert refused not in json.dumps([first, second])
    assert _all(first) == ["Clean"] and _all(second) == []  # Clean was given by the first search
    assert _avoided(first) == [thing] == _avoided(second)
    for answer in (first, second):
        assert len(answer["unsettled"]) == 1 and f'"{thing}"' in answer["unsettled"][0]
        assert HELD in answer["unsettled"][0] and ASKED not in answer["unsettled"][0]
        assert said in answer["unsettled"][0] and not_said not in answer["unsettled"][0]
    assert all(_must_not(world, thing)) and len(_must_not(world, thing)) == 6
    one, two = lines
    assert _counts(one) == (1, 0, 0) and _counts(two) == (0, 0, 0)  # once a turn
    assert one["request"]["unsettled"] == 1 == two["request"]["unsettled"]
    assert thing not in json.dumps(one["request"]) and refused not in json.dumps([one, two])


def _assert_asked(refused: str, thing: str, first: dict, second: dict, lines: list[dict]) -> None:
    assert refused not in json.dumps(first) and _avoided(first) == [thing]
    assert len(first["unsettled"]) == 1 and ASKED in first["unsettled"][0]
    assert _all(second) == [refused] and _avoided(second) == [] and "unsettled" not in second
    assert [_counts(line) for line in lines] == [(0, 1, 0), (0, 0, 0)]


# --- what holds: the reviewer's S7 and the holes the review of PR #446 found --------------------------------------------

HOLDS = [
    ("war", "No war novels, but something set in post-war Britain"),  # S7, S7b
    ("war", "I would like to stay away from war. Something set in post-war Britain."),
    ("war", "I'd like to steer clear of war, thanks. Post-war Britain."),
    ("war", "I'd like something set in post-war Britain. War novels, I've had my fill."),
    ("romance", "I'd like to give romance a miss. Something set in Paris, a romantic city."),
    ("romance", "We'd like to stay clear of romance. Something set in Paris, a romantic city."),
    ("romance", "I'd like a thriller over a romance. Something set in Paris, a romantic city."),
    ("war", "War? No thanks. Something set in post-war Britain."),
    ("war", "War novels: hard pass. Post-war Britain please."),
    ("war", "I'm sick of war. Post-war Britain please."),
    ("war", "I loved War and Peace. Something set in post-war Britain."),  # earlier refusal; a title asks for nothing
    # M3: romance named twice before its refusal and once after.
    ("romance", "Loved the romance in that one! But no romance this time. Something set in Paris, a romantic city."),
    ("romance", "Something like a romance, set in Paris"),  # a comparison
]


@pytest.mark.parametrize("librarian", LIBRARIAN)
@pytest.mark.parametrize("path", WAR_PATHS)
@pytest.mark.parametrize(("thing", "message"), HOLDS)
def test_a_refusal_holds_for_the_whole_reply_unless_the_message_plainly_asks(
    look, lines, thing, message, path, librarian
) -> None:
    """On main, with the refusal under the Analyst's avoid, a wish that shared the word put it in doubt and the
    Librarian's silence in the second search let it go. The first version of this rule let most of these go on the
    other path, among the wishes (review of PR #446)."""
    world, refused = _world(thing, path)
    passed = [entry.format(thing=thing) for entry in LIBRARIAN[librarian]]

    first, second = _two_searches(look, world, message, passed)

    _assert_held(world, refused, thing, first, second, lines(), among_wishes=path == "among the wishes")


@pytest.mark.parametrize("path", WAR_PATHS)
def test_m4_a_refusal_from_earlier_in_the_chat_holds_when_the_librarian_passes_it_once(look, lines, path) -> None:
    """Never passed and never in the message, the Analyst's own refusal is one that nobody gave (GH #433)."""
    world, refused = _world("romance", path)

    first, second = _two_searches(look, world, "Something set in Paris, please.", ["romance"])

    _assert_held(world, refused, "romance", first, second, lines(), among_wishes=path == "among the wishes")


def test_m5_a_refusal_the_analyst_invents_among_the_wishes_holds_and_the_librarian_is_told(look, lines) -> None:
    """Nobody refused romance. Held all the same, as on main: romance books are lost for this reply, and now the
    Librarian hears it and can ask."""
    world, _ = _world("romance", "among the wishes")

    answer = look(world, "Something set in Paris.", message="Something set in Paris, please.")

    assert "Stolen Hearts" not in json.dumps(answer) and _avoided(answer) == ["romance"]
    assert len(answer["unsettled"]) == 1 and HELD in answer["unsettled"][0]
    assert _counts(lines()[0]) == (1, 0, 0)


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
    assert _counts(one) == (1, 0, 0) and _counts(two) == (0, 0, 0)
    assert two["request"]["refusals_put_back"] == 1  # the turn held it; the Analyst had dropped it


# --- what is questioned: an asking phrase right before the thing, and no refusal anywhere in the message --------------

ASKS = [
    ("romance", "I'd like a romance"),
    ("romance", "Actually, give me a romance"),
    ("war", "I want a war novel this time"),
    ("romance", "I'd like a romance set in Paris"),
]


@pytest.mark.parametrize("librarian", LIBRARIAN)
@pytest.mark.parametrize(("thing", "message"), ASKS)
def test_a_refusal_on_an_avoid_list_is_asked_about_when_the_message_plainly_asks_for_the_thing(
    look, lines, thing, message, librarian
) -> None:
    world, refused = _world(thing, "analyst's avoid")
    passed = [entry.format(thing=thing) for entry in LIBRARIAN[librarian]]

    first, second = _two_searches(look, world, message, passed)

    _assert_asked(refused, thing, first, second, lines())


@pytest.mark.parametrize("librarian", LIBRARIAN)
@pytest.mark.parametrize(("thing", "message"), ASKS)
def test_a_refusal_among_the_wishes_holds_even_when_the_message_asks_for_the_thing(
    look, lines, thing, message, librarian
) -> None:
    """As on main: a refusal the Analyst wrote among its wishes is never questioned. Now the Librarian is told, and can
    ask the reader; it costs them a second message (the recheck of PR #446)."""
    world, refused = _world(thing, "among the wishes")
    passed = [entry.format(thing=thing) for entry in LIBRARIAN[librarian]]

    first, second = _two_searches(look, world, message, passed)

    # Not "does not plainly ask": the message does ask, and the refusal holds because of where it was written.
    _assert_held(world, refused, thing, first, second, lines(), among_wishes=True)


def _torn_world() -> World:
    # A good match must have every wish: only a fantasy that is a romance or a mystery is one.
    books = [vault("Stolen Hearts", genres=("Fantasy", "Romance")), vault("Fae Clue", genres=("Fantasy", "Mystery"))]
    books.append(vault("Dragons", genres=("Fantasy",)))
    wishes = ["non-romance fantasy", "a romance or a mystery"]
    return World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=wishes))


def test_m1_a_refusal_among_the_wishes_holds_and_the_librarian_is_told_at_once(look, lines) -> None:
    """The issue's own case. On main romance was held for the whole reply and the Librarian heard of it only in the
    second search. Now it is held as on main and the Librarian hears it in the first search, so it can ask: the cost of
    never questioning a refusal among the wishes is the reader's second message (the recheck of PR #446)."""
    world = _torn_world()

    with look.turn(world, "I'm torn between a fantasy and a romance. Surprise me!"):
        first = find_books("A fantasy or a romance.")
        second = find_books("A romance after all.", avoid=[])

    assert _all(first) == ["Fae Clue"] and "Stolen Hearts" not in json.dumps([first, second])
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert len(first["unsettled"]) == 1 and '"romance"' in first["unsettled"][0] and HELD in first["unsettled"][0]
    assert _wished(second) == ["non-romance fantasy", "a romance or a mystery"]
    one, two = lines()
    assert _counts(one) == (1, 0, 0) and _counts(two) == (0, 0, 0)
    assert one["request"]["ideas_refused"] == 0


def test_m1_the_same_wishes_hold_the_refusal_when_the_message_refuses_the_thing(look, lines) -> None:
    world = _torn_world()

    with look.turn(world, "Fantasy, but no romance"):
        first = find_books("Fantasy without romance.")
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second]) and _all(first) == ["Fae Clue"]
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert HELD in first["unsettled"][0] and HELD in second["unsettled"][0]
    assert [_counts(line) for line in lines()] == [(1, 0, 0), (0, 0, 0)]


def test_a_refusal_asked_about_stands_when_the_librarian_passes_it_again(look) -> None:
    world, _ = _world("romance", "analyst's avoid")

    with look.turn(world, "Give me a romance set in Paris"):
        find_books("A romance in Paris.", avoid=["romance"])
        second = find_books("They meant no romance.", avoid=["romance"])

    assert "Stolen Hearts" not in json.dumps(second) and _avoided(second) == ["romance"]
    assert "unsettled" not in second


# --- what is read: the reader's own message, not the Librarian's words for it ---------------------------------------------


def test_the_readers_message_decides_when_the_librarians_request_says_otherwise(look, lines) -> None:
    path = "analyst's avoid"
    world, refused = _world("war", path)
    first, second = _two_searches(
        look, world, "War? No thanks. Something set in post-war Britain.", [], request="I want a war novel this time."
    )
    _assert_held(world, refused, "war", first, second, lines())

    world, refused = _world("war", path)
    first, second = _two_searches(
        look, world, "I want a war novel this time", [], request="No war. Something set in post-war Britain."
    )
    _assert_asked(refused, "war", first, second, lines())


# --- ADR-124's give-up at once is as on main ------------------------------------------------------------------------------


def test_the_give_up_at_once_does_not_read_id_like_as_asking(look, lines) -> None:
    """The Librarian passed romance, a wish is romance and no more, and the reader writes "I'd like a romance". The
    give-up at once reads "like" as a comparison, as on main; the refusal is asked about instead."""
    world = World(
        Library([vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"]),
    )

    first, second = _two_searches(look, world, "I'd like a romance", ["romance"])

    _assert_asked("Stolen Hearts", "romance", first, second, lines())
    assert GIVEN_UP not in first["unsettled"][0]


def test_the_give_up_at_once_is_counted_apart(look, lines) -> None:
    """What is left of it, as on main: a limit the first search held without a word, which the Librarian does not pass
    again, given up when a wish is that thing and the reader's message plainly asks for it."""
    world = World(
        Library([vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]), brainstorm(CLOSE, OTHER, STRETCH)
    )

    with look.turn(world, "A romance, please"):
        first = find_books("One.", avoid=["romance"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"])
        second = find_books("A romance.", avoid=[])

    assert "Stolen Hearts" not in json.dumps(first) and "unsettled" not in first
    assert _all(second) == ["Stolen Hearts"] and _avoided(second) == [] and GIVEN_UP in second["unsettled"][0]
    assert [_counts(line) for line in lines()] == [(0, 0, 0), (0, 0, 1)]


# --- nothing held under this rule is given up later in the turn (the recheck of PR #446) ------------------------------


@pytest.mark.parametrize(
    "passes", [["romance", "romance"], ["romance", None], [None, None]], ids=["both", "first", "never"]
)
@pytest.mark.parametrize("path", WAR_PATHS)
def test_a_refusal_held_in_the_first_search_is_not_given_up_in_the_second(look, lines, path, passes) -> None:
    """At 88e58f33: held in search 1; in search 2 the Analyst wrote the bare wish "romance", the give-up at once read
    "Romance?" as plain, and the book was offered even with the Librarian passing romance in both calls."""
    world, refused = _world("romance", path)

    with look.turn(world, "Romance? No thanks. Something set in Paris."):
        first = find_books("Something in Paris.", avoid=[passes[0]] if passes[0] else [])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"])
        second = find_books("Another.", avoid=[passes[1]] if passes[1] else [])

    assert refused not in json.dumps([first, second]) and _all(first) == ["Clean"]
    assert _avoided(first) == ["romance"] == _avoided(second)
    assert HELD in first["unsettled"][0] and HELD in second["unsettled"][0]
    assert all(GIVEN_UP not in note for answer in (first, second) for note in answer["unsettled"])
    assert [_counts(line) for line in lines()] == [(1, 0, 0), (0, 0, 0)]  # held once, never given up


@pytest.mark.parametrize("message", ["Actually, a romance would be nice now", "A romance, please", "I want Romance."])
def test_a_refusal_the_librarian_passes_in_this_call_is_not_given_up_in_this_call(look, lines, message) -> None:
    """Whatever the message says: passing it is the Librarian's word that it stands."""
    world = World(
        Library([vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"]),
    )

    answer = look(world, "Their next book.", message=message, avoid=["romance"])

    assert "Stolen Hearts" not in json.dumps(answer) and _avoided(answer) == ["romance"]
    assert HELD in answer["unsettled"][0] and _counts(lines()[0]) == (1, 0, 0)


# --- the shape of an ask, at the level of the tool ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "I dont want romance. Something set in Paris.",  # a contraction without its apostrophe
        "A romance set in Paris.",  # no asking phrase
        "I want Romance set in Paris.",  # capitalised: a title or a name
        'I want "Romance in Paris" again.',  # quoted
        "I'd like to read romance in Paris.",  # "like to" asks for nothing
        "I want post-war romance? No.",  # a question
        "I want a romance set in Paris. " + "Something else. " * 130,  # longer than the Analyst reads
    ],
    ids=["dont", "no asking phrase", "capital", "quoted", "like to", "question", "too long"],
)
def test_a_message_that_does_not_plainly_ask_holds_the_refusal_at_the_tool(look, lines, message) -> None:
    world, refused = _world("romance", "analyst's avoid")

    first, second = _two_searches(look, world, message, ["romance"])

    _assert_held(world, refused, "romance", first, second, lines())


@pytest.mark.parametrize(
    ("message", "asks"),
    [
        ("I want post-war fiction", False),  # joined to another word, right after the asking phrase
        ("I want war fiction", True),
        ("I want something set in a war", False),  # past a word where the asked-for words stop
        ("I want one two three four five six seven eight war", False),  # past the eight words read
        ("I want one two three four five six seven war", True),
    ],
)
def test_the_words_an_asking_phrase_governs_at_the_tool(look, lines, message, asks) -> None:
    world, refused = _world("war", "analyst's avoid")

    first, second = _two_searches(look, world, message, ["war"])

    if asks:
        _assert_asked(refused, "war", first, second, lines())
    else:
        _assert_held(world, refused, "war", first, second, lines())


RECHECK = [
    "I'd like romance gone.",
    "I want romance gone from my reading.",
    "I want barely any romance.",
    "I want little romance.",
    "I want war stories to stop showing up.",
    "I want a romance. Scratch that.",
    "More romance, really? Ugh.",
    "I want romance... just kidding.",
    "My wife thinks I want a romance. She's wrong.",
    "Any more romance and I'll quit",
    "Do I want a romance? Doubt it.",
    "I want romance \N{THUMBS DOWN SIGN}",
    "Want war? Me? Ha.",
    "I want a war museum guide",
    "something with war paint",
]


@pytest.mark.parametrize("librarian", LIBRARIAN)
@pytest.mark.parametrize("message", RECHECK)
def test_the_recheck_messages_hold_on_the_avoid_path(look, lines, message, librarian) -> None:
    """The recheck of PR #446 at 88e58f33: wordings that mention the thing beside an asking phrase but do not ask."""
    thing = "war" if "war" in message.lower() else "romance"
    world, refused = _world(thing, "analyst's avoid")
    passed = [entry.format(thing=thing) for entry in LIBRARIAN[librarian]]

    first, second = _two_searches(look, world, message, passed)

    if message.endswith("👎") and not passed:
        # Not a collision: GH #416's rule, as on main, drops the Analyst's own "romance" as the request itself, since
        # "I want romance" says nothing else in words. A residual of #416 (ADR-143), not of this rule.
        assert lines()[0]["request"]["avoid_of_the_request"] == 1 and "unsettled" not in first
        return
    _assert_held(world, refused, thing, first, second, lines())


# --- two rules that the others do not hold by themselves (third recheck of PR #446) -----------------------------------

TWO_MENTIONS = "I want a romance, with romance in it"  # the second clause begins with a qualifier
TOO_LONG = "I want a romance set in " + "Paris " * 400  # one clause, nothing after it: only the length decides


@pytest.mark.parametrize("message", [TWO_MENTIONS, TOO_LONG], ids=["two clauses mention it", "too long"])
def test_a_rule_that_alone_keeps_a_message_from_asking_holds_at_the_tool(look, lines, message) -> None:
    world, refused = _world("romance", "analyst's avoid")

    first, second = _two_searches(look, world, message, ["romance"])

    _assert_held(world, refused, "romance", first, second, lines())
