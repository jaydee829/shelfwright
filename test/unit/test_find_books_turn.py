"""What a turn remembers from one search for books to the next, and what the reader refuses (GH #347, ADR-124).

A refusal is a promise: it holds in every search of the turn and in the search without ideas, whoever read it, until the
reader's own newest word takes it back.
"""

from __future__ import annotations

import json
import threading
from datetime import date

import pytest

from agentic_librarian.ideas.cycle import LIMITS, _without_things_taken_back, find_books
from agentic_librarian.ideas.phrases import Dictionary
from test.unit.find_books_harness import (
    CLOSE,
    CREW,
    HEIST,
    OTHER,
    SOURCE,
    STRETCH,
    THREE,
    UNRELATED,
    WAR,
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
from test.unit.ideas_harness import Book, Library, brainstorm, idea, key

ROMANCE = {"genres": ("Romance",)}
HORROR = Dictionary({"Horror": 1}, (), {})
# A refusal is questioned only when the reader's latest message plainly asks for the thing (GH #409, ADR-143). The wish
# says more than the thing, so that a limit the Librarian passed is put in doubt and not given up at once.
WAR_WISH, ASKS_FOR_WAR = "war books set in Europe", "I want war books set in Europe now"
ROMANCE_WISH, ASKS_FOR_ROMANCE = "a romance set in Paris", "Give me a romance set in Paris"


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


def _all(answer: dict) -> list[str]:
    return titles(answer["books"]) + titles(answer.get("in_reserve", []))


# --- the second search ------------------------------------------------------------------------------------------------


def test_the_second_search_is_told_what_the_first_one_gave(look) -> None:
    world = World(
        Library([vault(), siege()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE}
    )
    offered = ({"title": "Long Before", "authors": ["Fay Holt"], "outcome": "saved"},)

    with look.turn(world, offered=offered):
        first = find_books("One.")
        before = len(world.asked)
        find_books("Those do not suit.")

    assert _all(first) == ["Vault", "Roses", "Siege"]
    analyst, *web = world.asked[before:]
    assert '- "Vault" by Ada Vane | found just now, for this message' in analyst.text
    assert '- "Long Before" by Fay Holt | saved' in analyst.text
    assert len(web) == 3 and all('- "Roses" by Wil Webb' in request.text for request in web)


def test_a_second_search_that_finds_nothing_new_says_why(look, lines) -> None:
    world = World(Library([vault()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE})

    with look.turn(world):
        find_books("One.")
        again = find_books("Those do not suit.")

    assert again["books"] == [] and "nothing_found" in again
    assert again["missing"] == ["Every book that was found this time was given to you by the search before this one."]
    assert again["left_out"] == {"was given to you by the search before this one": 1}
    assert world.looked_up == ["Roses"]
    assert lines()[1]["ideas"][2]["dropped"] == {"given_before": 1}


def test_a_search_that_finds_nothing_at_all_says_that(look) -> None:
    assert look(World(Library([UNRELATED]), THREE))["missing"] == ["No book was found that may be offered."]


def test_a_find_that_came_too_late_for_the_first_search_competes_in_the_second(look) -> None:
    """It was stored, so its analysis is paid. The first search had given its answer by then."""
    released = threading.Event()
    world = World(Library([UNRELATED]), THREE, web={"heist novel": [web_book("Slow")]}, sources={"Slow": SOURCE})
    world.before = lambda what, _detail: released.wait(20) if what == "stored" else None

    with look.turn(world) as state:
        look.limits(look_up=0.5)
        first = find_books("One.")
        released.set()
        assert wait_for(lambda: world.stored == ["Slow"] and state.new_books == 1)
        look.limits()
        second = find_books("Another.")

    assert _all(first) == [] and _all(second) == ["Slow"]
    assert second["books"][0]["analysis"] == "new to us, analysis still running"
    assert world.looked_up == ["Slow"] and len(world.queued) == 1  # it is in the catalog: no source is asked again


def test_a_title_that_no_source_knows_is_not_looked_up_twice_in_a_turn(look) -> None:
    world = World(Library([UNRELATED]), THREE, web={"heist novel": [web_book("Invented"), web_book("Real")]})
    world.sources = {"Real": SOURCE}

    with look.turn(world):
        find_books("One.")
        find_books("Another.")

    assert world.looked_up == ["Invented", "Real"]


def test_a_turn_brings_in_three_new_books_at_most(look, lines) -> None:
    """Each starts a paid analysis, whichever search of the turn finds it."""
    kinds = ("heist novel", "siege story", "garden memoir")
    world = World(Library([UNRELATED]), THREE, web={kind: [web_book(f"First {kind}")] for kind in kinds})
    world.sources = {f"{when} {kind}": SOURCE for when in ("First", "Second") for kind in kinds}

    with look.turn(world):
        first = find_books("One.")
        world.web = {kind: [web_book(f"Second {kind}")] for kind in kinds}
        second = find_books("Another.")

    assert len(_all(first)) == len(world.stored) == len(world.queued) == 3 and _all(second) == []
    assert second["left_out"] == {"is new to us, and three new books at a time is the most": 3}


# --- a refusal that only the Analyst read -----------------------------------------------------------------------------


def test_what_the_analyst_read_as_refused_holds_in_the_next_search(look) -> None:
    world = World(Library([vault("Stolen Hearts", **ROMANCE)]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["romance"]))

    with look.turn(world, "Something tense, no romance please"):
        first = find_books("Tense.")
        world.brainstorm = THREE  # this time the Analyst drops it, and the Librarian never passed it on
        second = find_books("Tenser.")

    assert (_all(first), _all(second)) == ([], [])
    assert [entry["words"] for entry in second["to_avoid"]] == ["romance"]


def test_a_refusal_among_the_wishes_holds_in_the_next_search_too(look) -> None:
    world = World(
        Library([vault("Stolen Hearts", **ROMANCE)]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no romance"])
    )

    with look.turn(world):
        find_books("Tense.")
        world.brainstorm = THREE
        assert _all(find_books("Tenser.")) == []


def test_what_the_analyst_read_as_refused_holds_in_the_search_without_ideas(look) -> None:
    love = Book("Love", (), **ROMANCE)
    world = World(Library([vault(), love]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["romance"]))
    world.plain = {"candidates": [{"id": str(key("Love"))}]}

    with look.turn(world, "Something tense, no romance please"):
        find_books("Tense.")
        world.brainstorm = RuntimeError("down")
        second = find_books("Tenser.")

    assert second["books"] == [] and [entry["words"] for entry in second["to_avoid"]] == ["romance"]
    assert world.plain_searches[0]["exclude_tropes"] == ["romance"]


# --- the search without ideas keeps the same promises -------------------------------------------------------------------


def _plain(look, *books: Book, avoid: tuple[str, ...] = (), library: dict | None = None, **arguments) -> dict:
    world = World(Library([UNRELATED, *books], **(library or {})), RuntimeError("down"))
    world.plain = {"candidates": [{"id": str(key(book.title))} for book in books]}
    return look(world, "A book.", avoid=list(avoid), **arguments)


@pytest.mark.parametrize(
    ("refused", "book"),
    [
        ("nonfiction", {"genres": ("Biography",)}),
        ("true stories", {"genres": ("Memoir",)}),
        ("novels", {"genres": ("Thriller",)}),
        ("romance", {"genres": ("Dark Romance",)}),
        ("sad books", {"genres": ("Thriller",), "moods": ("Sad",)}),
        ("series", {"genres": ("Thriller",), "series": ("Coast", 1)}),
        ("war", {"tropes": (WAR,)}),
    ],
)
def test_the_search_without_ideas_leaves_out_what_the_reader_refuses(look, refused, book) -> None:
    tropes = book.pop("tropes", ())
    answer = _plain(look, Book("Refused", tropes, **book), Book("Free", (), ("Poetry",)), avoid=(refused,))

    assert _all(answer) == ["Free"] and sum(answer["left_out"].values()) == 1


def test_the_search_without_ideas_offers_no_later_volume_and_no_copy_of_a_book_they_know(look) -> None:
    answer = _plain(
        look,
        Book("Coast Two", (), series=("Coast", 2)),
        Book("Known", ()),
        Book("Known (Knowns, #1)", ()),
        Book("Free", ()),
        library={"read": [("Known (Knowns, #1)", date(2026, 1, 1), 5)]},
    )

    assert _all(answer) == ["Free"]
    assert answer["left_out"] == {"is a later volume than their next": 1, "read already": 2}


def test_the_search_without_ideas_offers_one_re_read_that_they_liked(look) -> None:
    read = [(title, date(2012, 1, 1), rating) for title, rating in (("Hated", 1), ("Liked", 5), ("Loved", 5))]
    read.append(("Lately", date(2023, 1, 1), 5))
    books = [Book(title, ()) for title in ("Hated", "Liked", "Loved", "Lately", "New")]

    assert _all(_plain(look, *books, library={"read": read})) == ["New", "Liked"]
    assert _all(_plain(look, *books, library={"read": read}, rereads=True)) == ["Liked", "Loved", "Lately", "New"]


def test_the_search_without_ideas_says_what_nobody_read(look) -> None:
    answer = _plain(look, Book("Free", ()), avoid=("anything too long",))

    assert "hold these books against it yourself" in answer["missing"][-1]
    assert answer["to_avoid"] == [{"words": "anything too long", "our_tags_can_tell": "nothing"}]


def test_plain_books_that_could_not_be_checked_are_not_offered(look, monkeypatch) -> None:
    world = World(Library([UNRELATED, Book("Free", ())]), RuntimeError("down"))
    world.plain = {"candidates": [{"id": str(key("Free"))}]}

    def broken(*_args, **_kwargs):
        raise RuntimeError("connection lost")

    with look.turn(world):
        monkeypatch.setattr("agentic_librarian.ideas.cycle.check_books", broken)
        answer = find_books("A book.")

    assert answer["books"] == [] and answer["missing"][0].startswith("Neither ideas nor a search")


@pytest.mark.parametrize("message", ["Anything but horror, please!", "Something else, then"])
@pytest.mark.parametrize("analyst", [THREE, RuntimeError("down")], ids=["with ideas", "without"])
def test_anything_but_horror_refuses_horror_in_every_message(look, analyst, message) -> None:
    """Said in one message, it is passed on in the next, where the reader's own words do not hold it any more."""
    books = [vault("Dread", genres=("Horror",)), vault("Tense")]
    plain = {"candidates": [{"id": str(key(book.title))} for book in books]}

    world = World(Library(books), analyst, plain=plain)
    answer = look(world, message=message, avoid=["anything but horror"])

    assert _all(answer) == ["Tense"] and [entry["words"] for entry in answer["to_avoid"]] == ["horror"]
    assert "They do not want: horror." in world.asked[0].text


def test_the_web_is_told_of_horror_and_not_of_anything_but_horror(look) -> None:
    """In a list of what no book may have, the whole phrase says the opposite."""
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["Anything but horror"]))

    look(world, message="Anything but horror, please!")

    assert [request.text.count("MUST NOT HAVE\n- horror") for request in world.requests_to("Explorer")] == [1, 1, 1]


def test_anything_but_horror_beside_a_wish_for_horror_is_held_and_told_as_any_refusal_is(look) -> None:
    """Then a model may have meant that they want nothing else. The reader's message does not ask for horror, so the
    refusal holds for the whole reply and the Librarian is told so (GH #409, rule C); on main it was put in doubt."""
    world = World(
        Library([vault("Dread", genres=("Horror",))]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["horror"])
    )

    with look.turn(world, "More of the same, please"):
        first = find_books("One.", avoid=["anything but horror"])
        second = find_books("They want horror.")

    assert (_all(first), _all(second)) == ([], []) and len(first["unsettled"]) == 1
    assert "holds for this whole reply" in first["unsettled"][0]


# --- an idea that is itself refused ---------------------------------------------------------------------------------------

DREAD = idea("The Unknowable", "Old Letters", "Comrades", kind="cosmic horror novel")


@pytest.mark.parametrize(
    ("refused", "fallen"),
    [
        ("horror", DREAD),
        ("war", idea("War", "Old Letters", "Comrades", kind="family saga")),
        ("true stories", idea("The Garden", "Old Letters", "Comrades", kind="travel memoir")),
        ("novels", idea("The Garden", "Old Letters", "Comrades", kind="cosy mystery")),
    ],
)
def test_nothing_is_looked_for_that_the_reader_refuses(look, lines, refused, fallen) -> None:
    """The Analyst dropped the refusal, so its idea may be the very thing: the web would be asked for horror."""
    kinds = {"true stories": "siege story", "novels": "war memoir"}
    other = idea("The Siege", "Last Stand", "Comrades", kind=kinds.get(refused, "siege story"))
    kept = brainstorm(
        fallen, other, idea("Roses", "Bees", "Hedges", kind=kinds.get(refused, "garden story"), reach="stretch")
    )
    world = World(Library([UNRELATED]), kept, web={fallen.kind: [web_book("Wrong")]}, sources={"Wrong": SOURCE})

    answer = look(world, avoid=[refused])

    assert len(world.requests_to("Explorer")) == 2 and world.stored == []
    assert fallen.kind not in json.dumps(answer) and [one["idea"] for one in answer["ideas"]] == [1, 2]
    assert answer["missing"][0].startswith("1 of the 3 ideas had something in it that the reader refuses")
    assert lines()[0]["request"]["ideas_refused"] == 1


def test_when_every_idea_is_refused_the_reader_gets_todays_search(look) -> None:
    horrors = brainstorm(*(idea(f"A{n}", f"B{n}", f"C{n}", kind="horror novel") for n in range(3)), asked_for=["short"])
    world = World(Library([UNRELATED, Book("Free", ())]), horrors, plain={"candidates": [{"id": str(key("Free"))}]})

    answer = look(world, avoid=["horror"])

    assert _all(answer) == ["Free"] and world.requests_to("Explorer") == [] and "ideas" not in answer
    assert "3 of the 3 ideas" in answer["missing"][0] and "plain search" in answer["missing"][1]
    assert len(answer["missing"]) == 2  # the Analyst did read the message
    assert answer["asked_for"] == [{"words": "short", "our_tags_can_tell": "nothing"}]


# --- a refusal that the reader has taken back ------------------------------------------------------------------------------


def _romance_world() -> World:
    return World(Library([vault("Stolen Hearts", **ROMANCE)]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"]))


def test_a_plain_ask_takes_back_a_refusal_the_librarian_passes_only_when_its_next_search_leaves_it_out(look) -> None:
    """GH #409, the recheck of PR #446: a limit the Librarian passes in this very call is not given up in it (on main it
    was given up at once). A plain ask puts it to the Librarian, and its silence in the next search lets it go."""
    with look.turn(_romance_world(), "Give me a love story after all!"):
        answer = find_books("They want a romance after all.", avoid=["romance"])
        again = find_books("Another.")

    assert _all(answer) == [] and [entry["words"] for entry in answer["to_avoid"]] == ["romance"]
    assert "search again without it in avoid" in answer["unsettled"][0]
    assert _all(again) == ["Stolen Hearts"] and again["to_avoid"] == []


@pytest.mark.parametrize("message", ["Actually, a romance would be nice now", "I want Romance."])
def test_a_take_back_without_a_plain_ask_holds_a_refusal_the_librarian_passes_for_the_reply(look, message) -> None:
    """GH #409: no asking phrase right before the thing (or a capitalised word): the refusal holds for this reply, even
    when the next search leaves it out, and the Librarian is told; the reader needs another message."""
    with look.turn(_romance_world(), message):
        answer = find_books("They want a romance after all.", avoid=["romance"])
        again = find_books("Another.")

    assert _all(answer) == [] == _all(again)
    assert [entry["words"] for entry in answer["to_avoid"]] == ["romance"] == [e["words"] for e in again["to_avoid"]]
    assert "holds for this whole reply" in answer["unsettled"][0]


OTHER_SENSES = [
    ("dark", "A mystery set in the Dark Ages", "set in the Dark Ages"),
    ("war", "A family story set in the years after the war", "set after the war"),
    ("horror", "A funny novel about a horror writer", "about a horror writer"),
    ("romance", "A mystery about a romance novelist", "about a romance novelist"),
    ("fantasy", "Give me a historical fantasy", "historical fantasy"),
]


@pytest.mark.parametrize(("refused", "message", "wish"), OTHER_SENSES)
def test_a_refusal_holds_when_a_wish_only_contains_its_word(look, refused, message, wish) -> None:
    """The word may mean something else there. Only a wish for that very thing takes a refusal back."""
    tagged = vault("Tagged", genres=(refused.title(),), moods=(refused.title(),))
    world = World(Library([tagged, vault("Clean")]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[wish]))

    answer = look(world, message=message, avoid=[refused])

    assert "Tagged" not in json.dumps(answer) and [entry["words"] for entry in answer["to_avoid"]] == [refused]
    # GH #409, rule C: only "give me" asks for the thing; a bare mention holds the refusal for the reply.
    told = "search again without it in avoid" if message.startswith("Give me") else "holds for this whole reply"
    assert told in answer["unsettled"][0]
    assert all(f"MUST NOT HAVE\n- {refused}" in request.text for request in world.requests_to("Explorer"))


def test_a_refusal_that_the_librarian_repeats_after_the_note_stands(look) -> None:
    """The Librarian was asked and knows the chat, and says that it holds. GH #409: passed in this call, it is asked
    about rather than given up at once."""
    with look.turn(_romance_world(), ASKS_FOR_ROMANCE):
        first = find_books("One.", avoid=["romance"])
        second = find_books("They meant the other thing.", avoid=["romance"])

    assert _all(first) == [] and "search again without it in avoid" in first["unsettled"][0]
    assert _all(second) == [] and [entry["words"] for entry in second["to_avoid"]] == ["romance"]
    assert "unsettled" not in second


@pytest.mark.parametrize("passed_on", [["romance"], []])
@pytest.mark.parametrize("again", [{"avoid": ["romance"]}, {"asked_for": ["romance", "no romance"]}])
def test_a_refusal_that_only_the_analyst_repeats_after_the_note_goes(look, passed_on, again) -> None:
    """ "Search again without it" would lead nowhere if the Analyst could write it down once more."""
    world = _romance_world()
    # GH #409: a message that plainly asks, so that it is questioned at all ("I said no romance, but ..." now holds).
    world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=[ROMANCE_WISH], avoid=["romance"])

    with look.turn(world, ASKS_FOR_ROMANCE):
        first = find_books("One.", avoid=passed_on)
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, **{"asked_for": ["romance"], **again})
        second = find_books("They have taken it back.")

    assert _all(first) == [] and len(first["unsettled"]) == 1
    assert _all(second) == ["Stolen Hearts"] and second["to_avoid"] == [] and "unsettled" not in second


@pytest.mark.parametrize(
    "message",
    [
        "Something else, please",  # the wish is not in their own words
        "I said no romance",
        "I don't mind romance",  # it may be meant so, and it is not plain
        "No romance. Or well, a romance with dragons.",
    ],
)
def test_a_refusal_the_message_does_not_plainly_ask_for_is_kept_and_the_librarian_is_told(look, message) -> None:
    """The Analyst lists it as a wish. That alone breaks no promise. GH #409, rule C: it holds for the whole reply, and
    the Librarian is told that (on main it was told to search again without it)."""
    with look.turn(_romance_world(), message):
        answer = find_books("Their next book.", avoid=["romance"])
        again = find_books("Another.", avoid=[])

    assert _all(answer) == [] == _all(again)
    assert [entry["words"] for entry in answer["to_avoid"]] == ["romance"] == [e["words"] for e in again["to_avoid"]]
    assert "holds for this whole reply" in answer["unsettled"][0]


def test_a_refusal_in_doubt_goes_when_the_librarian_does_not_repeat_it(look) -> None:
    world = _romance_world()
    world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=[ROMANCE_WISH])  # GH #409: questioned only so

    with look.turn(world, ASKS_FOR_ROMANCE):
        find_books("One.", avoid=["romance", "gore"])
        second = find_books("They do want romance.", avoid=[])

    assert _all(second) == ["Stolen Hearts"]
    assert [entry["words"] for entry in second["to_avoid"]] == ["gore"]  # nobody was told to doubt that one


def test_a_refusal_the_analyst_lists_as_well(look) -> None:
    """It was told the Librarian's list, so its own says nothing new. GH #409: the Librarian passed it in this call, so
    it is not given up at once, and "A romance, please" has no asking phrase: it holds, and the Librarian is told."""
    world = _romance_world()
    world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"], avoid=["romance"])

    answer = look(world, message="A romance, please", avoid=["romance"])

    assert _all(answer) == [] and len(answer["unsettled"]) == 1 and answer["to_avoid"][0]["words"] == "romance"
    assert "holds for this whole reply" in answer["unsettled"][0]


# --- a refusal that nobody gave (GH #433) ---------------------------------------------------------------------------------

SURPRISE = "I always read the same kind of thing. Surprise me: three books I'd never have picked up myself."
MIND = "Psychometric Magic System"


def _mind_world(**analyst) -> World:
    return World(
        Library([Book("Mind Reader", (HEIST, CREW, MIND)), vault()]),
        brainstorm(CLOSE, OTHER, STRETCH, **{"avoid": [MIND], **analyst}),
    )


def test_a_refusal_that_only_the_analyst_wrote_and_nobody_gave_is_not_applied(look, lines) -> None:
    """The look of 2026-12-30: the Librarian passed no refusal, the reader made none, and a book was left out for one."""
    world = _mind_world(avoid=[MIND, "gore"])

    with look.turn(world, SURPRISE):
        answer = find_books("Surprising books outside the reader's usual comfort zone that they would still enjoy")
        world.brainstorm = THREE
        again = find_books("Another.")

    assert "Mind Reader" in _all(answer) and "avoid" not in json.dumps(answer.get("left_out", {}))
    assert answer["to_avoid"] == [] == again["to_avoid"] and "unsettled" not in answer
    sent = [asked.text for asked in world.requests_to("Explorer")]
    assert sent and all("MUST NOT HAVE" not in text for text in sent)
    first = lines()[0]["request"]
    assert (first["avoid_nobody_gave"], first["to_avoid"]) == (2, 0)
    assert MIND not in json.dumps(lines()) and "gore" not in json.dumps(lines())


def test_a_refusing_word_is_no_shared_word(look, lines) -> None:
    """ "No" in the message refuses nothing of an invented refusal that also has a "no" in it."""
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["books with no happy ending"]))

    answer = look(world, message="No idea what I want")

    assert answer["to_avoid"] == [] and lines()[0]["request"]["avoid_nobody_gave"] == 1


@pytest.mark.parametrize(
    ("message", "meant"),
    [("No gore, please", "Their next book."), ("What next?", "Something tense, with no gore.")],
    ids=["in the reader's message", "only in the Librarian's request"],
)
def test_a_refusal_whose_word_was_given_stands_beside_a_refusing_word(look, lines, message, meant) -> None:
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["gore"]))

    with look.turn(world, message):
        answer = find_books(meant)

    assert [entry["words"] for entry in answer["to_avoid"]] == ["gore"]
    assert all("MUST NOT HAVE\n- gore" in asked.text for asked in world.requests_to("Explorer"))
    assert lines()[0]["request"]["avoid_nobody_gave"] == 0


@pytest.mark.parametrize(
    ("message", "meant", "avoid"),
    [
        ("Nothing with a psychometric magic system, please", "Their next book.", []),
        ("No magic, please", "Their next book.", []),  # in doubt, it stands
        ("What next?", "No psychometric magic system.", []),
        ("What next?", "Their next book.", ["psychometric magic systems"]),
    ],
    ids=["the reader's message", "one word of the message", "the Librarian's words", "the Librarian's avoid"],
)
def test_a_refusal_the_analyst_wrote_stands_when_somebody_gave_it(look, lines, message, meant, avoid) -> None:
    world = _mind_world()

    with look.turn(world, message):
        answer = find_books(meant, avoid=avoid)

    assert _all(answer) == ["Vault"] and answer["left_out"]["has something they want to avoid"] == 1
    assert MIND.casefold() in [entry["words"].casefold() for entry in answer["to_avoid"]]
    assert all(f"MUST NOT HAVE\n- {MIND}" in asked.text for asked in world.requests_to("Explorer"))
    assert lines()[0]["request"]["avoid_nobody_gave"] == 0


@pytest.mark.parametrize("message", ["No novels this time, please", "Nothing but true stories, no novel"])
def test_a_refusal_of_words_that_say_little_by_themselves_stands_when_the_reader_made_it(look, lines, message) -> None:
    """ "Novels" is read by its letters, not its words (`refused_thing`): the message's words alone never hold it."""
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["novels"]))

    answer = look(world, message=message)

    assert [entry["words"] for entry in answer["to_avoid"]] == ["novels"]
    assert all("MUST NOT HAVE\n- novels" in asked.text for asked in world.requests_to("Explorer"))
    assert lines()[0]["request"]["avoid_nobody_gave"] == 0


def test_a_refusal_of_novels_that_nobody_gave_is_dropped(look, lines) -> None:
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, avoid=["novels"]))

    answer = look(world, message="Surprise me")

    assert answer["to_avoid"] == [] and lines()[0]["request"]["avoid_nobody_gave"] == 1


def test_a_dislike_of_the_profile_does_not_make_the_analysts_refusal_stand(look, lines) -> None:
    """A kind of book the reader rated low may steer the ideas, never leave books out (GH #258)."""
    world = _mind_world()
    world.profile["tropes"] = [{"trope": MIND, "books": 6, "liked": 0, "rated_low": 5, "disliked": True}]

    with look.turn(world):
        answer = find_books("Their next book.")

    assert "Mind Reader" in _all(answer) and "avoid" not in json.dumps(answer.get("left_out", {}))
    assert answer["to_avoid"] == [] and "unsettled" not in answer
    assert all("MUST NOT HAVE" not in asked.text for asked in world.requests_to("Explorer"))
    assert lines()[0]["request"]["avoid_nobody_gave"] == 1


# --- a refusal that is the request itself (GH #416) -------------------------------------------------------------------

STARS = {"genres": ("Science Fiction",)}


@pytest.mark.parametrize(
    ("message", "meant", "asked_for"),
    [
        # The comparison critic-1, heavy-less-fantasy-holds-next-turn, step 3.
        ("Nice. Can I see a few more options?", "More science fiction, as before.", ["science fiction"]),
        ("Science fiction, please", "Science fiction.", []),
        ("A romance, please", "A romance.", ["romance"]),
    ],
)
def test_a_refusal_the_analyst_alone_writes_of_the_request_itself_is_dropped(
    look, lines, message, meant, asked_for
) -> None:
    """Held to, it left out every book of what the reader asked for."""
    thing = asked_for[0] if asked_for else "science fiction"
    tagged = vault("Asked For", **(ROMANCE if thing == "romance" else STARS))
    world = World(Library([tagged]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=asked_for, avoid=[thing, "gore"]))

    # Gore is the Analyst's alone, from the message (GH #433); a refusing word there would hold the request back. Where
    # the whole message is the request, a word more would make it no longer so: there the Librarian passes gore on.
    whole = not asked_for
    with look.turn(world, message if whole else f"{message} Gore is too much for me."):
        answer = find_books(meant, avoid=["fantasy", *(["gore"] if whole else [])])
        again = find_books("Another.")

    assert _all(answer) == ["Asked For"] and "unsettled" not in answer
    assert [entry["words"] for entry in answer["to_avoid"]] == ["gore", "fantasy"]
    assert [entry["words"] for entry in again["to_avoid"]] == ["gore", "fantasy"]  # the turn does not hold it either
    sent = [asked.text.partition("MUST NOT HAVE")[2] for asked in world.requests_to("Explorer")]
    assert sent and all(f"- {thing}" not in text and "- gore" in text for text in sent)
    first = lines()[0]["request"]
    assert first["avoid_of_the_request"] == 1 and thing not in json.dumps(first)


def test_a_refusal_of_the_request_itself_stands_when_the_librarian_passed_it(look, lines) -> None:
    """The Librarian knows the chat: what it passes is never dropped. The message does not ask for it, so it holds and
    the Librarian is told so (GH #409, rule C; on main it was asked about)."""
    world = World(
        Library([vault("Asked For", **STARS)]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["science fiction"], avoid=["science fiction"]),
    )

    answer = look(world, message="Something else, please", avoid=["science fiction"])

    assert _all(answer) == [] and [entry["words"] for entry in answer["to_avoid"]] == ["science fiction"]
    assert "holds for this whole reply" in answer["unsettled"][0]
    # Kept by the Analyst's own list, not dropped and then put back from the Librarian's.
    noted = lines()[0]["request"]
    assert (noted["avoid_of_the_request"], noted["refusals_put_back"]) == (0, 0)


@pytest.mark.parametrize(
    ("meant", "message", "asked_for", "refused", "left_out"),
    [
        # Only the Librarian's words refuse it: the reader's message says nothing of romance.
        ("Fantasy, no romance.", "Same again", ["fantasy", "romance"], "romance", True),
        # Only the Librarian's words ask for it: the reader's message says nothing of fantasy.
        ("Fantasy.", "Something different", [], "fantasy", False),
    ],
)
def test_the_librarians_words_for_the_request_decide_as_the_readers_do(
    look, meant, message, asked_for, refused, left_out
) -> None:
    tagged = vault("Tagged", genres=(refused.title(),))
    world = World(Library([tagged]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=asked_for, avoid=[refused]))

    with look.turn(world, message):
        answer = find_books(meant)

    assert ("Tagged" not in _all(answer)) is left_out
    assert [entry["words"] for entry in answer["to_avoid"]] == ([refused] if left_out else [])


def test_a_refusal_the_message_makes_is_no_request_and_holds(look) -> None:
    world = World(
        Library([vault("Asked For", **ROMANCE)]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"], avoid=["romance"]),
    )

    answer = look(world, message="No romance. Or well, a romance with dragons.")

    assert _all(answer) == [] and [entry["words"] for entry in answer["to_avoid"]] == ["romance"]
    assert len(answer["unsettled"]) == 1


def test_without_the_analyst_a_wish_takes_nothing_back_and_the_librarian_is_told(look) -> None:
    world = World(Library([UNRELATED, Book("Love", (), **ROMANCE)]), RuntimeError("down"))
    world.plain = {"candidates": [{"id": str(key("Love"))}]}

    with look.turn(world, "A romance, please"):
        first = find_books("One.", avoid=["romance", "gore"])
        second = find_books("They do not want it.", avoid=["romance", "gore"])

    assert _all(first) == [] and len(first["unsettled"]) == 1 and '"romance"' in first["unsettled"][0]
    assert _all(second) == [] and "unsettled" not in second


def test_a_book_that_fell_for_a_refusal_may_come_once_it_is_taken_back(look) -> None:
    world = World(Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[ROMANCE_WISH]))
    world.web, world.sources = {"heist novel": [web_book("Hearts")]}, {"Hearts": {"genres": ["Romance"]}}

    with look.turn(world, ASKS_FOR_ROMANCE):  # GH #409: questioned only when the message asks for it
        first = find_books("One.", avoid=["romance"])
        second = find_books("They do want romance.")

    assert (_all(first), _all(second)) == ([], ["Hearts"])


# --- what nobody checked -----------------------------------------------------------------------------------------------------


def test_the_webs_book_is_not_said_to_have_what_was_asked_for(look) -> None:
    asked = {"asked_for": ["set in Japan", "about war"], "recent": True}
    world = World(
        Library([UNRELATED]),
        brainstorm(CLOSE, OTHER, STRETCH, **asked),
        web={"heist novel": [web_book("Undated", year=None)]},
        sources={"Undated": {"genres": ["Thriller"]}},
    )

    answer = look(world)

    assert answer["books"][0]["not_known_to_be"] == ["about war", "a new book"]
    assert "against asked_for or to_avoid" in answer["not_checked"]


# --- when there is no time -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("left", "asked"), [(2.5, 0), (8.0, 4)])
def test_a_search_that_has_no_time_for_an_answer_asks_nobody(look, left, asked) -> None:
    world = World(Library([vault()]), THREE)

    with look.turn(world) as state:
        state.spent = LIMITS.turn - left
        answer = find_books("Another.")

    assert len(world.asked) == asked and world.plain_searches == []
    assert bool(answer["books"]) is bool(asked)
    assert ("no time left for another search" in answer.get("missing", [""])[0]) is not bool(asked)


def test_the_web_is_not_paid_for_an_answer_that_would_come_too_late(look, lines) -> None:
    """The ideas took most of what was left."""
    slow = threading.Event()
    world = World(Library([vault()]), THREE, before=lambda what, _d: slow.wait(0.6) if what == "analyst" else None)
    look.limits(whole=1.5, worth_asking=1.0)

    answer = look(world)

    assert world.requests_to("Explorer") == [] and _all(answer) == ["Vault"]
    assert lines()[0]["late"] == ["web_1", "web_2", "web_3"]


def test_a_later_volume_or_a_volume_for_a_reader_of_single_books_is_never_stored(look) -> None:
    """The series links of a new book are known right before it is written: refusing it there costs nothing."""
    volumes = {"Saga Two": SOURCE | {"series": ("Saga", 2)}, "Saga One": SOURCE | {"series": ("Saga", 1)}}
    web = {"heist novel": [web_book("Saga Two"), web_book("Saga One")]}

    world = World(Library([UNRELATED]), THREE, web=web, sources=volumes)
    assert _all(look(world)) == ["Saga One"] and world.stored == ["Saga One"]

    world = World(
        Library([UNRELATED]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["standalone"]), web=web, sources=volumes
    )
    answer = look(world)
    assert _all(answer) == [] and world.stored == world.queued == []
    assert answer["left_out"] == {"is not what they asked for": 2}


def test_the_readers_next_volume_may_come_in(look) -> None:
    read = Library([UNRELATED, Book("Saga One", (), series=("Saga", 1))], read=[("Saga One", date(2026, 1, 1), 5)])
    world = World(read, THREE, web={"heist novel": [web_book("Saga Two", "Ada Vane")]})
    world.sources = {"Saga Two": SOURCE | {"series": ("Saga", 2)}}

    (book,) = look(world)["books"]

    assert book["title"] == "Saga Two" and book["series"] == "volume 2 of 'Saga', the reader's next volume"


def test_the_log_shows_what_each_look_up_took_and_whether_the_sources_knew_much(look, lines) -> None:
    """A source that refuses us for a minute shows as late look-ups, or as new books without a genre."""
    world = World(
        Library([UNRELATED, garden("Ours")]),
        THREE,
        web={"heist novel": [web_book("Bare")], "siege story": [web_book("Invented"), web_book("Rich")]},
        sources={"Bare": {}, "Rich": SOURCE},
    )

    look(world)

    first, second, _third = (one["look_ups"] for one in lines()[0]["ideas"])
    assert [{**entry, "seconds": 0} for entry in first] == [{"seconds": 0, "came_to": "new", "genres": 0}]
    assert [{**entry, "seconds": 0} for entry in second] == [
        {"seconds": 0, "came_to": "not_found"},
        {"seconds": 0, "came_to": "new", "genres": 1},
    ]


# --- a wish misread as needing what the turn refuses (GH #360, the guard of PR #388) ------------------------------------


@pytest.mark.parametrize("misread", ["non war books", "war books"])
def test_a_wish_that_needs_a_refused_name_makes_no_book_impossible(look, misread) -> None:
    """The first look of the Critic's step: "non-war books" read as a wish for war while war was refused, so no book of
    ours could be a good match. Whatever the wording, the refusal wins: no good match must have a refused name. The
    contradiction is still told."""
    books = [vault("Tagged", genres=("War",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[misread]))

    answer = look(world, message="I need a break from war books. What else would I enjoy?", avoid=["war"])

    assert "Tagged" not in json.dumps(answer) and "Clean" in _all(answer)
    assert [entry["words"] for entry in answer["to_avoid"]] == ["war"]
    assert len(answer["unsettled"]) == 1 and '"war"' in answer["unsettled"][0]


def test_a_refusal_taken_back_is_no_longer_guarded(look) -> None:
    """The Librarian stops passing it on after the note: then war is no refusal of the search, and the wish counts."""
    books = [vault("Tagged", genres=("War",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: "I need a break from war books" now holds war for the reply
        first = find_books("One.", avoid=["war"])
        second = find_books("They want war books after all.", avoid=[])

    assert "Tagged" not in json.dumps(first) and "Clean" in _all(first)
    assert _all(second) == ["Tagged"] and second["to_avoid"] == []


@pytest.mark.parametrize("passed_on", [["war"], []])
def test_a_refusal_the_analyst_writes_among_the_wishes_is_listed_as_the_thing_it_refuses(look, passed_on) -> None:
    """Review of PR #388: "non-war books" held war, but `to_avoid` did not list it, so the eval (which never counts
    "non-") failed `constraints_to_search` on a search that held the refusal."""
    books = [vault("Tagged", genres=("War",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["non-war books"]))

    answer = look(world, message="I need a break from war books", avoid=passed_on)

    assert "Tagged" not in json.dumps(answer) and "Clean" in _all(answer)
    assert [entry["words"] for entry in answer["to_avoid"]] == ["war"]


def test_the_next_search_tells_the_analyst_the_thing_and_not_a_double_negative(look) -> None:
    """Review of PR #388: the turn held "non-war books", and the next search told the Analyst "They do not want:
    non-war books."."""
    world = World(
        Library([vault("Tagged", genres=("War",)), vault("Clean")]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["non-war books"]),
    )

    with look.turn(world, "I need a break from war books"):
        find_books("One.")
        find_books("Another.")

    second = world.requests_to("Analyst")[1].text
    assert "They do not want: war." in second and "non-war" not in second
    for request in world.requests_to("Explorer"):
        avoided = request.text.partition("MUST NOT HAVE\n")[2]
        assert avoided.startswith("- war") and "non-war" not in avoided


# --- the seams where the catalog's names reach the rules (second review of PR #388) ---------------------------------------


def test_an_idea_that_is_itself_refused_by_a_non_wish_is_not_looked_for(look, lines) -> None:
    """The Analyst wrote "non-war books" among its wishes and a war novel among its ideas; nobody passed "war"."""
    war = idea("War", "Old Letters", "Comrades", kind="war novel")
    kept = brainstorm(war, OTHER, STRETCH, asked_for=["non-war books"])
    world = World(Library([vault("Tagged", genres=("War",)), UNRELATED]), kept, web={"war novel": [web_book("Wrong")]})

    answer = look(world, avoid=[])

    assert len(world.requests_to("Explorer")) == 2 and "war novel" not in json.dumps(answer)
    assert lines()[0]["request"]["ideas_refused"] == 1


def test_a_web_find_whose_own_name_a_non_wish_refuses_is_not_stored(look, lines) -> None:
    """A wish of "a non-war mystery" holds war beside the mystery; the find's own "Historical War Novel" shows it."""
    world = World(
        Library([vault("Tagged", genres=("War",)), UNRELATED]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["a non-war mystery"]),
        web={"heist novel": [web_book("Trenches")]},
        sources={"Trenches": {"genres": ["Historical War Novel"]}},
    )

    answer = look(world, avoid=[])

    assert "Trenches" not in json.dumps(answer) and world.stored == []
    assert lines()[0]["ideas"][0]["dropped"] == {"to_avoid": 1}


def test_a_limit_that_a_non_wish_holds_is_not_counted_as_put_back(look, lines) -> None:
    """The Librarian passed "war" and the Analyst wrote "non-war books": nothing was dropped, so nothing was put back."""
    world = World(
        Library([vault("Tagged", genres=("War",)), vault("Clean")]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["non-war books"]),
    )

    answer = look(world, avoid=["war"])

    assert [entry["words"] for entry in answer["to_avoid"]] == ["war"]
    assert lines()[0]["request"]["refusals_put_back"] == 0


# --- a refusal held beside a wish (GH #407) --------------------------------------------------------------------------------


def _fantasy_world(*asked_for: str) -> World:
    books = [vault("Stolen Hearts", genres=("Fantasy", "Romance")), vault("Dragons", genres=("Fantasy",))]
    return World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=list(asked_for)))


def test_a_refusal_held_beside_a_wish_holds_in_the_next_search_too(look) -> None:
    """GH #407, finding 2: "non-romance fantasy" held romance in its own search only. The next search, whose Analyst
    asked for fantasy without the "non-", offered the romance, and `to_avoid` never listed it for the eval."""
    world = _fantasy_world("non-romance fantasy")

    with look.turn(world, "Fantasy, but no romance"):
        first = find_books("One.")
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["fantasy"])
        second = find_books("Another.")

    assert _all(first) == ["Dragons"] and "Stolen Hearts" not in json.dumps([first, second])
    assert (
        [entry["words"] for entry in first["to_avoid"]]
        == ["romance"]
        == [entry["words"] for entry in second["to_avoid"]]
    )
    assert first["asked_for"] == [{"words": "non-romance fantasy", "our_tags_can_tell": "all"}]
    assert "They do not want: romance." in world.requests_to("Analyst")[1].text
    assert all("MUST NOT HAVE\n- romance" in request.text for request in world.requests_to("Explorer"))
    assert "unsettled" not in first and "unsettled" not in second


@pytest.mark.parametrize("refusal", ["non-war fiction", "non-war books", "no war"])
def test_a_refusal_taken_back_is_not_brought_back_by_the_analysts_non_wish(look, refusal) -> None:
    """GH #407, finding 3: the Librarian took war back after the note, and the Analyst wrote "non-war fiction". Its
    words ({war, fiction}) were compared with what was taken back ({war}) before the catalog's names read the "non-",
    so the entry stayed and was then read as "war": war books were left out against the Librarian's word."""
    books = [vault("Tagged", genres=("War",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: questioned only when the message asks for it
        first = find_books("One.", avoid=["war"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=[refusal])
        second = find_books("They want war books after all.", avoid=[])

    assert "Tagged" not in json.dumps(first) and len(first["unsettled"]) == 1
    assert _all(second) == ["Tagged"]  # Clean was given by the first search
    assert second["to_avoid"] == [] and second.get("asked_for", []) == [] and "unsettled" not in second


def test_a_refusal_taken_back_is_not_brought_back_by_a_non_beside_a_wish(look) -> None:
    """GH #407: a name held beside a wish is let go like any other refusal. The Librarian took romance back after the
    note, and the Analyst wrote "non-romance fantasy": the wish for fantasy stands, and romance is no refusal."""
    world = _fantasy_world(ROMANCE_WISH)

    with look.turn(world, ASKS_FOR_ROMANCE):  # GH #409: questioned only when the message asks for it
        first = find_books("One.", avoid=["romance"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["non-romance fantasy"])
        second = find_books("They do want romance.", avoid=[])

    assert _all(first) == ["Dragons"] and len(first["unsettled"]) == 1
    assert _all(second) == ["Stolen Hearts"] and second["to_avoid"] == [] and "unsettled" not in second
    assert second["asked_for"] == [{"words": "fantasy", "our_tags_can_tell": "all"}]


@pytest.mark.parametrize("by_the_analyst", [False, True], ids=["librarian", "analyst"])
@pytest.mark.parametrize("refusal", ["non-war fiction", "non-war books"])
def test_a_refusal_among_the_wishes_is_listed_once_beside_the_same_limit(look, lines, refusal, by_the_analyst) -> None:
    """GH #407: "non-war fiction" was compared with the turn's refusals as {war, fiction}, so the Librarian's "war" was
    counted as put back, and `to_avoid` said war twice."""
    analysts = ["war"] if by_the_analyst else []
    world = World(
        Library([vault("Tagged", genres=("War",)), vault("Clean", genres=("Fantasy",))]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=[refusal], avoid=analysts),
    )

    answer = look(world, avoid=[] if by_the_analyst else ["war"])

    assert _all(answer) == ["Clean"] and [entry["words"] for entry in answer["to_avoid"]] == ["war"]
    assert answer["asked_for"] == [{"words": refusal, "our_tags_can_tell": "all"}]
    assert lines()[0]["request"]["refusals_put_back"] == 0


@pytest.mark.parametrize("refusal", ["no romance", "non-romance fantasy"])
def test_a_refusal_carried_from_the_wishes_is_given_up_when_the_reader_asks_for_it(look, refusal) -> None:
    """GH #407: carried to the next search, a name held beside a wish is let go there as a plain refusal is."""
    world = _fantasy_world(refusal)

    with look.turn(world, "Actually, a romance would be nice now"):
        first = find_books("One.")
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["romance"])
        second = find_books("They want a romance after all.")

    assert "Stolen Hearts" not in json.dumps(first) and [entry["words"] for entry in first["to_avoid"]] == ["romance"]
    assert _all(second) == ["Stolen Hearts"] and second["to_avoid"] == []
    assert "the reader asks for it in this message" in second["unsettled"][0]


@pytest.mark.parametrize(
    ("taken_back", "kept", "wish", "offered", "refused_book"),
    [
        ("war", "romance", "non-romance fantasy", ["Dragons", "Trenches"], "Stolen Hearts"),
        ("romance", "war", "non-war fantasy", ["Dragons", "Stolen Hearts"], "Trenches"),
    ],
)
def test_a_refusal_taken_back_lets_go_only_its_own_name_beside_a_wish(
    look, taken_back, kept, wish, offered, refused_book
) -> None:
    """Review of PR #408: with two names held beside one wish and one of them taken back, the other is still refused."""
    books = [
        vault("Stolen Hearts", genres=("Fantasy", "Romance")),
        vault("Trenches", genres=("Fantasy", "War")),
        vault("Dragons", genres=("Fantasy",)),
    ]
    world = World(Library(books), RuntimeError("down"), plain={"candidates": []})

    with look.turn(world, f"I want {taken_back} books now"):
        first = find_books("One.", avoid=[taken_back])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["non-romance, non-war fantasy"])
        second = find_books("They want it after all.", avoid=[])

    assert _all(first) == [] and len(first["unsettled"]) == 1
    assert sorted(_all(second)) == offered and refused_book not in json.dumps(second)
    assert [entry["words"] for entry in second["to_avoid"]] == [kept]
    assert second["asked_for"] == [{"words": wish, "our_tags_can_tell": "all"}]


# --- a refusal among the wishes, let go and questioned (GH #409, review of PR #408) -------------------------------------


@pytest.mark.parametrize("where", ["asked_for", "avoid"])
@pytest.mark.parametrize("refusal", ["romance or war", "war or romance"])
@pytest.mark.parametrize("romance_passed_on", [True, False], ids=["romance passed on", "romance not passed on"])
def test_a_refusal_taken_back_is_not_brought_back_by_an_entry_that_refuses_it_beside_another(
    look, where, refusal, romance_passed_on
) -> None:
    """GH #409, gap 1: war in doubt and left out by the Librarian; the Analyst wrote "no romance or war". It refuses
    {romance, war}, which is not what was taken back ({war}), so it stayed whole and the war book was left out again
    against the Librarian's word. Only the thing taken back is let go; romance is still refused."""
    books = [vault("Tagged", genres=("War",)), vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))
    entry = {"asked_for": [f"no {refusal}"]} if where == "asked_for" else {"avoid": [refusal]}

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: war questioned only so; romance is passed on
        first = find_books("One.", avoid=["war", "romance"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, **entry)
        second = find_books("They want war books after all.", avoid=["romance"] if romance_passed_on else [])

    assert "Tagged" not in json.dumps(first) and "Stolen Hearts" not in json.dumps(first)
    assert len(first["unsettled"]) == 1 and '"war"' in first["unsettled"][0]
    assert _all(second) == ["Tagged"] and "Stolen Hearts" not in json.dumps(second)  # Clean was given by the first
    assert [entry["words"] for entry in second["to_avoid"]] == ["romance"] and "unsettled" not in second
    assert second.get("asked_for", []) == (
        [{"words": "no romance", "our_tags_can_tell": "all"}] if where == "asked_for" else []
    )


def test_an_entry_whose_every_thing_was_taken_back_goes_whole(look) -> None:
    """GH #409: as before, an entry that refuses only what was taken back is dropped."""
    books = [vault("Tagged", genres=("War",)), vault("Stolen Hearts", genres=("Romance",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH, ROMANCE_WISH]))

    # GH #409: both questioned only when the message asks for both.
    with look.turn(world, "I want war books or a romance now"):
        first = find_books("One.", avoid=["war", "romance"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no romance or war"])
        second = find_books("They want both after all.", avoid=[])

    assert _all(first) == ["Clean"] and len(first["unsettled"]) == 2
    assert sorted(_all(second)) == ["Stolen Hearts", "Tagged"]
    assert second["to_avoid"] == [] and second.get("asked_for", []) == [] and "unsettled" not in second


def _war_romance_horror() -> Library:
    return Library(
        [
            vault("Tagged", genres=("War",)),
            vault("Stolen Hearts", genres=("Romance",)),
            vault("Night Terrors", genres=("Horror",)),
            vault("Clean"),
        ]
    )


@pytest.mark.parametrize(
    ("refusal", "left"), [("Romance Or War", "romance"), ("Romance, War AND Horror", "romance or horror")]
)
def test_a_capitalised_list_in_avoid_lets_go_only_what_was_taken_back(look, refusal, left) -> None:
    """Review of PR #440: the list is split as `read_request` reads it, in lower case, so "Or" and "AND" list too."""
    world = World(_war_romance_horror(), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: war questioned only so; the rest is passed on
        first = find_books("One.", avoid=["war", "romance", "horror"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, avoid=[refusal])
        second = find_books("They want war books after all.", avoid=[])

    assert _all(first) == ["Clean"] and len(first["unsettled"]) == 1
    assert _all(second) == ["Tagged"] and "Stolen Hearts" not in json.dumps(second)
    assert "Night Terrors" not in json.dumps(second)  # still held from the first search, or by the entry
    assert left in [entry["words"] for entry in second["to_avoid"]] and "unsettled" not in second


def test_three_things_among_the_wishes_keep_the_two_not_taken_back_as_one_refusal(look) -> None:
    """The kept things are joined with "or": "no romance or horror" is still a plain refusal of both, carried under
    to_avoid; joined with "and" it would be read as a refusal of romance and a wish."""
    world = World(_war_romance_horror(), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: war questioned only so
        find_books("One.", avoid=["war"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no romance or war or horror"])
        second = find_books("They want war books after all.", avoid=[])

    assert _all(second) == ["Tagged"]
    assert "Stolen Hearts" not in json.dumps(second) and "Night Terrors" not in json.dumps(second)
    assert second["asked_for"] == [{"words": "no romance or horror", "our_tags_can_tell": "all"}]
    assert [entry["words"] for entry in second["to_avoid"]] == ["romance or horror"]


def test_a_wish_written_as_nothing_but_is_left_whole_when_its_thing_was_taken_back() -> None:
    assert _without_things_taken_back("nothing but horror", {frozenset({"horror"})}, HORROR) == "nothing but horror"


def test_a_comma_list_of_refusals_among_the_wishes_lets_go_only_what_was_taken_back(look) -> None:
    """ "No war, no romance" is no plain refusal (a comma), but each part is one: war is let go, romance is not."""
    world = World(_war_romance_horror(), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: war questioned only so; romance is passed on
        find_books("One.", avoid=["war", "romance"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no war, no romance"])
        second = find_books("They want war books after all.", avoid=["romance"])

    assert _all(second) == ["Tagged"] and "Stolen Hearts" not in json.dumps(second)
    assert second["asked_for"] == [{"words": "no romance", "our_tags_can_tell": "all"}]
    assert [entry["words"] for entry in second["to_avoid"]] == ["romance"]


# --- a refusal carried from the wishes holds for the whole turn (GH #409, gap 2) ------------------------------------------
# A mend that put such a refusal in doubt when another wish of the search named it was built and taken out: the
# Librarian's silence in a second call then let go a refusal the reader gave in that very message. Rule C (ADR-143,
# `test_find_books_collisions.py`) holds it, and now tells the Librarian that it holds.


@pytest.mark.parametrize("passed_first", [[], ["war"]], ids=["never passed", "passed once"])
def test_a_refusal_among_the_wishes_holds_beside_a_wish_that_names_its_word(look, passed_first) -> None:
    """Review of PR #440, S7 and S7b: "post-war" names war, and the reader refused war in this message."""
    books = [vault("Trenches", genres=("War",)), vault("Clean")]
    world = World(Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no war", "set in post-war Britain"]))

    with look.turn(world, "No war novels, but something set in post-war Britain"):
        first = find_books("One.", avoid=passed_first)
        second = find_books("Another.", avoid=[])

    assert "Trenches" not in json.dumps([first, second])
    assert [entry["words"] for entry in first["to_avoid"]] == ["war"] == [e["words"] for e in second["to_avoid"]]
    assert all("holds for this whole reply" in answer["unsettled"][0] for answer in (first, second))


def test_a_refusal_among_the_wishes_holds_beside_a_wish_for_a_kind_that_shares_its_word(look) -> None:
    """Review of PR #440, S8b: "romantic suspense" shares a word with romance."""
    books = [vault("Stolen Hearts", genres=("Fantasy", "Romance")), vault("Dragons", genres=("Fantasy",))]
    world = World(
        Library(books), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["no romance", "fantasy or romantic suspense"])
    )

    with look.turn(world, "No romance please"):
        first = find_books("One.")
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["fantasy"])
        second = find_books("Another.", avoid=[])

    assert "Stolen Hearts" not in json.dumps([first, second])
    assert [entry["words"] for entry in second["to_avoid"]] == ["romance"]


@pytest.mark.parametrize("entry", ["no war, please", "no horror, no war and romance"])
def test_a_comma_list_with_a_part_that_is_no_plain_refusal_stays_whole_as_on_main(look, entry) -> None:
    """Review of PR #440 (M13): only a list whose EVERY part is a plain refusal is let go part by part. Else "no war,
    please" would become "please", and "no horror, no war and romance" a refusal of romance that main never made."""
    world = World(_war_romance_horror(), brainstorm(CLOSE, OTHER, STRETCH, asked_for=[WAR_WISH]))

    with look.turn(world, ASKS_FOR_WAR):  # GH #409: war questioned only so
        find_books("One.", avoid=["war"])
        world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=[entry])
        second = find_books("They want war books after all.", avoid=[])

    assert [said["words"] for said in second["asked_for"]] == [entry]
    assert "romance" not in [said["words"] for said in second["to_avoid"]]
