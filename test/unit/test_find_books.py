"""`find_books`: the app's own search for books, from the reader's side (GH #347, ADR-124).

Whole searches over a made-up world (`find_books_harness.py`): the tool, its helpers down to the provider's function,
the catalog's rules and the look-up are real. When a part fails or is late is in `test_find_books_failures.py`; what
the parts do by themselves is tested where they are.
"""

from __future__ import annotations

import json
import re
import threading
from datetime import date

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.core import background, turn_context
from agentic_librarian.core.user_context import as_user
from agentic_librarian.ideas.cycle import find_books
from agentic_librarian.ideas.turn_state import MAX_CALLS
from agentic_librarian.mcp import server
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
    web_book,
)
from test.unit.ideas_harness import READER, Book, Library, brainstorm, key


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


# --- what is asked, and of whom ---------------------------------------------------------------------------------------


def test_the_web_is_asked_once_for_every_idea_whatever_we_hold(look) -> None:
    """The owner, 28 December: "search every time"."""
    shelf = [vault(f"Vault {n}") for n in range(4)] + [siege(f"Siege {n}") for n in range(4)]
    world = World(Library([*shelf, garden(), garden("Garden Two")]), THREE)

    answer = look(world)

    assert len(world.requests_to("Analyst")) == 1
    assert sorted(request.text.splitlines()[2] for request in world.requests_to("Explorer")) == [
        "Kind of book: garden memoir",
        "Kind of book: heist novel",
        "Kind of book: siege story",
    ]
    assert all(request.web_search for request in world.requests_to("Explorer"))
    assert [book["idea"] for book in answer["books"]] == [1, 3, 2]


def test_the_analyst_hears_the_reader_the_librarian_and_what_was_offered(look) -> None:
    offered = ({"title": "Dragons of Ash", "authors": ["Fay Holt"], "outcome": "marked Not for me"},)
    world = World(Library([vault()]), THREE)

    with look.turn(world, "Something shorter?", offered=offered):
        find_books("Like the last one, but short.", avoid=["romance", "gore"])

    (request,) = world.requests_to("Analyst")
    assert request.text.endswith('READER\'S MESSAGE\n"Something shorter?"')
    assert '"They do not want: romance, gore. Like the last one, but short."' in request.text
    assert '- "Dragons of Ash" by Fay Holt | marked Not for me' in request.text
    assert "- War (9 books, 6 liked, 1 rated low)" in request.text
    assert all('- "Dragons of Ash" by Fay Holt' in asked.text for asked in world.requests_to("Explorer"))


def test_without_a_chat_the_request_is_the_message(look) -> None:
    """The command line has no turn: no reader's message, nothing offered, nobody who watches."""
    world = World(Library([vault()]), THREE)
    look.install(world)

    with as_user(READER):
        answer = find_books("A heist, please.")

    assert titles(answer["books"]) == ["Vault"]
    assert world.requests_to("Analyst")[0].text.endswith('READER\'S MESSAGE\n"A heist, please."')


def test_without_a_reader_it_raises_like_every_other_tool(look) -> None:
    look.install(World(Library([UNRELATED]), THREE))
    with as_user(None), pytest.raises(RuntimeError, match="No user identity"):
        find_books("anything")


# --- a refusal is a promise -------------------------------------------------------------------------------------------


def test_a_refusal_from_earlier_in_the_chat_holds_though_the_analyst_dropped_it(look, lines) -> None:
    romance = vault("Stolen Hearts", genres=("Thriller", "Romance"))
    world = World(
        Library([romance, vault("Plain Vault", genres=("Thriller",))]),
        THREE,  # it says nothing of romance
        web={"siege story": [web_book("Love Under Siege"), web_book("Walls")]},
        sources={"Love Under Siege": {"genres": ["Romance"]}, "Walls": SOURCE},
    )

    answer = look(world, "A tense one.", avoid=["romance"])

    assert "Stolen Hearts" not in json.dumps(answer) and "Love Under Siege" not in json.dumps(answer)
    assert titles(answer["books"]) == ["Plain Vault", "Walls"]
    assert answer["to_avoid"] == [{"words": "romance", "our_tags_can_tell": "all"}]
    assert all("MUST NOT HAVE\n- romance" in request.text for request in world.requests_to("Explorer"))
    assert world.stored == ["Walls"]  # and no analysis is paid for the one they refuse
    assert lines()[0]["request"]["refusals_put_back"] == 1


def test_a_refusal_of_the_first_search_holds_in_the_second(look) -> None:
    world = World(Library([vault("Stolen Hearts", genres=("Romance",))]), THREE)

    with look.turn(world):
        find_books("One.", avoid=["romance"])
        second = find_books("Another.")  # the Librarian forgot it

    assert second["to_avoid"] == [{"words": "romance", "our_tags_can_tell": "all"}]
    assert second["books"] == []


def test_what_nobody_checked_is_said_and_the_two_lists_are_given_word_for_word(look) -> None:
    asked = {"asked_for": ["nothing but short books"], "avoid": ["sad endings", "war"], "recent": True}
    world = World(
        Library([vault()]),
        brainstorm(CLOSE, OTHER, STRETCH, **asked),
        web={"siege story": [web_book("Walls", says="A tender love story at war.")]},
        sources={"Walls": SOURCE},
    )

    # "sad endings" stands on the message's "sad" (GH #433); nobody but the Librarian gave "war".
    answer = look(world, message='New, short, and nothing "sad"!', avoid=["war"])

    assert answer["asked_for"] == [
        {"words": "nothing but short books", "our_tags_can_tell": "nothing"},
        {"words": "a new book", "our_tags_can_tell": "all"},
    ]
    assert [entry["words"] for entry in answer["to_avoid"]] == ["sad endings", "war"]
    assert "refused" not in json.dumps(answer)  # it stands on "nothing but short books" as well
    assert answer["the_reader_wrote"] == "New, short, and nothing 'sad'!"
    assert "Nobody has checked" in answer["not_checked"]
    (walls,) = answer["books"]
    assert walls["pages_say"] == "A tender love story at war."


# --- which books, in what order ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("count", "expected"),
    [(1, ["Best"]), (2, ["Best", "Garden"]), (3, ["Best", "Garden", "Siege"])],
)
def test_the_stretch_is_not_crowded_out(look, count, expected) -> None:
    shelf = [vault(f"Vault {n}") for n in range(5)]
    world = World(Library([vault("Best", best=True), *shelf, siege(), garden()]), THREE)

    answer = look(world, count=count)

    assert titles(answer["books"]) == expected
    assert len(answer["in_reserve"]) == 3


def test_each_book_comes_with_what_the_librarian_needs_to_present_it(look) -> None:
    coast = [Book("Coast One", (WAR,), series=("Coast", 1)), vault("Coast Two", genres=("Crime",), series=("Coast", 2))]
    world = World(
        Library(coast, read=[("Coast One", date(2026, 1, 1), 5)]),
        THREE,
        web={"garden memoir": [web_book("Green Letters", says="Two old friends write about roses.")]},
        sources={"Green Letters": {"genres": ["Memoir"], "original_publication_year": 2024}},
    )

    answer = look(world)

    ours, web = answer["books"]
    assert ours == {
        "work_id": str(key("Coast Two")),
        "title": "Coast Two",
        "authors": ["Ada Vane"],
        "year": 2015,
        "idea": 1,
        "from": "our catalog",
        "genres": ["Crime"],
        "description": "About Coast Two.",
        "tropes": sorted([HEIST, CREW]),
        "shares_with_idea": [HEIST, CREW],
        "series": "volume 2 of 'Coast', the reader's next volume",
    }
    assert web["from"] == "the web" and web["pages_say"] == "Two old friends write about roses."
    assert web["analysis"] == "new to us, analysis still running" and "tropes" not in web
    assert answer["ideas"][2] == {
        "idea": 3,
        "reach": "stretch",
        "kind": "garden memoir",
        "what": "A kind of book.",
        "why": "They like it.",
    }
    assert answer["nothing_found"] == [{"idea": 2, "nearest": []}]


def test_the_librarian_is_told_of_what_the_answer_really_holds(look) -> None:
    """Its instruction and the tool's description name the parts of the answer by their keys."""
    later = garden("Case Nine", series=("Cases", 9))  # its first volume is the one that may be named
    near = Book("Case One", ("The Garden",), series=("Cases", 1))
    world = World(
        Library([vault(), vault("Second"), vault("Old"), near, later]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["gore"], avoid=["gore"]),
        web={"siege story": [web_book("Walls")], "garden memoir": RuntimeError("down")},
        sources={"Walls": SOURCE},
    )
    world.library.read = _read("Old")
    # Passed on by the Librarian, so that it is asked about: one the Analyst alone wrote is dropped (GH #416).
    text = json.dumps(look(world, avoid=["gore"]))

    instruction = prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
    finding = instruction[instruction.index("FINDING BOOKS") : instruction.index("SERIES:")]
    keys = set(re.findall(r"'([a-z_]+)'", finding)) - {"find_books", "avoid", "enrich_and_persist_work"}
    assert keys == {
        "asked_for",
        "to_avoid",
        "our_tags_can_tell",
        "pages_say",
        "in_reserve",
        "books",
        "why",
        "nearest",
        "nothing_found",
        "unsettled",
        "shares_with_idea",
        "not_known_to_be",
        "stands_in_for",
    }
    described = {"left_out", "missing", "ideas", *re.findall(r"([a-z_]+): ", find_books.__doc__.split("Returns:")[1])}
    for name in keys | described:
        assert f'"{name}": ' in text or name in ("left_out", "not_known_to_be"), name
    for words in ("analysis still running", "stretch", "last read"):
        assert words in text.lower() and words in finding.lower(), words


def test_an_idea_without_a_book_names_the_nearest_apart_and_what_is_not_known_of_them(look) -> None:
    near = Book("Nearly", ("The Siege", WAR))
    world = World(Library([vault(), near]), brainstorm(CLOSE, OTHER, STRETCH, asked_for=["war"]))

    answer = look(world)

    assert titles(answer["books"]) == []  # only "Nearly" is known to be about war, and it shares one thing
    assert [(one["idea"], titles(one["nearest"])) for one in answer["nothing_found"]] == [
        (1, ["Vault"]),
        (2, ["Nearly"]),
        (3, []),
    ]
    assert answer["nothing_found"][0]["nearest"][0]["not_known_to_be"] == ["war"]


def test_one_book_for_two_ideas_is_given_once_and_the_second_idea_gets_its_next(look) -> None:
    both = Book("Both", (HEIST, CREW, "The Siege", "Last Stand", "Comrades"))
    copy = Book("Both: A Novel", ("The Siege", "Last Stand", "Comrades"))  # better for the second idea
    world = World(Library([both, copy, siege()]), THREE)

    answer = look(world)

    assert titles(answer["books"]) == ["Both", "Siege"] and "in_reserve" not in answer


def test_an_idea_whose_only_book_went_to_another_idea_is_not_called_empty(look) -> None:
    both = Book("Both", (HEIST, CREW, "The Siege", "Last Stand"))

    answer = look(World(Library([both]), THREE))

    assert titles(answer["books"]) == ["Both"] and [one["idea"] for one in answer["nothing_found"]] == [3]


def test_a_book_of_ours_that_the_web_named_says_what_is_not_known_of_it(look) -> None:
    world = World(
        Library([Book("Known", (WAR,), authors=("Wil Webb",)), vault()]),
        brainstorm(CLOSE, OTHER, STRETCH, asked_for=["with a heist"]),
        web={"siege story": [web_book("Known")], "garden memoir": [web_book("Brand New")]},
        sources={"Brand New": SOURCE},
    )

    told = {book["title"]: book.get("not_known_to_be") for book in look(world)["books"]}

    assert told == {"Vault": None, "Known": ["with a heist"], "Brand New": ["with a heist"]}


def test_a_book_that_both_name_is_given_once_with_what_the_pages_say(look) -> None:
    world = World(Library([vault()]), THREE, web={"heist novel": [web_book("Vault", "Ada Vane"), web_book("Second")]})

    (found,) = look(world)["books"]

    assert found["from"] == "our catalog and the web" and found["pages_say"] == "The pages praise it."
    assert world.looked_up == []  # we hold it, and the web's next one is not needed


# --- books to read again ----------------------------------------------------------------------------------------------


def _read(*names: str, when: date = date(2015, 1, 1)) -> list[tuple]:
    return [(name, when, 5) for name in names]


def test_one_book_read_long_ago_may_stand_for_a_close_idea_that_found_nothing_new(look) -> None:
    library = Library([vault("Old Vault", best=True), vault("Older Vault"), siege("Old Siege"), garden()])
    library.read = _read("Old Vault", "Older Vault", "Old Siege")

    answer = look(World(library, THREE), count=5)

    assert titles(answer["books"]) == ["Garden", "Old Vault"] and "in_reserve" not in answer
    assert answer["books"][1]["re_read"] == "last read 2015, rated 5 of 5"


def test_a_re_read_never_takes_the_stretchs_place(look) -> None:
    read = _read("Old Vault", "Old Garden")

    with_a_new_one = Library([vault("Old Vault"), garden("Old Garden"), garden()], read=read)
    assert titles(look(World(with_a_new_one, THREE), count=1)["books"]) == ["Garden"]

    without = Library([vault("Old Vault"), garden("Old Garden")], read=read)
    assert titles(look(World(without, THREE), count=3)["books"]) == ["Old Vault"]

    for_the_stretch_alone = Library([garden("Old Garden")], read=read[1:])
    assert look(World(for_the_stretch_alone, THREE))["books"] == []


def test_a_re_read_comes_behind_every_new_book_when_each_idea_has_one(look) -> None:
    ours = [vault(best=True), vault("Second"), siege(), garden(), siege("Old Siege")]
    library = Library(ours, read=_read("Old Siege"))

    answer = look(World(library, THREE))

    assert titles(answer["books"]) == ["Vault", "Garden", "Siege"]
    assert titles(answer["in_reserve"]) == ["Second", "Old Siege"]


def test_a_reader_who_asks_for_re_reads_gets_them_first_and_from_two_years_on(look) -> None:
    ours = [vault("Old Vault", best=True), vault("Older Vault"), vault(), siege("Old Siege"), garden("New Read")]
    library = Library(ours)
    library.read = _read("Old Vault", "Older Vault")
    library.read += _read("Old Siege", when=date(2024, 6, 1)) + _read("New Read", when=date(2025, 6, 1))

    answer = look(World(library, THREE), count=4, rereads=True)

    assert titles(answer["books"]) == ["Old Vault", "Old Siege", "Older Vault", "Vault"]


# --- what the web named -----------------------------------------------------------------------------------------------


def test_the_next_find_is_tried_only_when_one_falls(look, lines) -> None:
    """For an idea that our catalog meets (the siege); one that it does not keeps two (`test_find_books_two_finds.py`)."""
    ours = [Book("Held", ("x",), authors=("Wil Webb",)), Book("Read", ("y",), authors=("Wil Webb",)), siege()]
    world = World(
        Library(ours, held={"Held"}, read=_read("Read")),
        THREE,
        web={
            "heist novel": [web_book("Held"), web_book("Read"), web_book("Good")],
            "siege story": [web_book("First"), web_book("Never Looked Up")],
            "garden memoir": [web_book("Invented"), web_book("Real Garden")],
        },
        sources=dict.fromkeys(("Good", "First", "Never Looked Up", "Real Garden"), SOURCE),
    )

    answer = look(world)

    assert titles(answer["books"]) == ["Good", "Real Garden", "Siege"] and titles(answer["in_reserve"]) == ["First"]
    assert sorted(world.looked_up) == ["First", "Good", "Invented", "Real Garden"]
    assert sorted(world.stored) == ["First", "Good", "Real Garden"] and len(world.queued) == 3
    assert answer["left_out"] == {
        "on their To Read list, marked Not for me, or offered lately": 1,
        "read already": 1,
        "was named by the web, and no such book was found": 1,
    }
    dropped = [one["dropped"] for one in lines()[0]["ideas"]]
    assert dropped == [{"held_back": 1, "already_read": 1}, {}, {"not_found": 1}]


def test_a_book_that_is_not_stored_after_all_gives_its_place_back(look, monkeypatch) -> None:
    world = World(Library([UNRELATED]), THREE, web={"heist novel": [web_book(f"Book {n}") for n in range(3)]})
    world.sources = {f"Book {n}": SOURCE for n in range(3)}

    with look.turn(world) as state:
        monkeypatch.setattr(server.two_phase, "_persist_row", lambda _session, _row: None)
        assert find_books("One.")["books"] == []
        assert (len(world.looked_up), state.new_books) == (3, 0)


def test_a_book_somebody_else_brings_in_meanwhile_takes_no_place(look) -> None:
    """Another reader's import stores it while the sources are asked."""
    world = World(Library([UNRELATED]), THREE, web={"heist novel": [web_book("Arrival")]}, sources={"Arrival": SOURCE})
    world.before = lambda *what: (
        world.library.books.append(Book("Arrival", (), authors=("Wil Webb",)))
        if what == ("sources", "Arrival")
        else None
    )

    with look.turn(world) as state:
        answer = find_books("One.")

    assert titles(answer["books"]) == ["Arrival"] and answer["books"][0]["analysis"] == "none yet"
    assert (state.new_books, world.stored, world.queued) == (0, [], [])


def test_two_ideas_do_not_look_up_one_title_twice(look, lines) -> None:
    world = World(
        Library([UNRELATED]),
        THREE,
        web={"heist novel": [web_book("Same")], "siege story": [web_book("Same: A Novel"), web_book("Else")]},
        sources=dict.fromkeys(("Same", "Same: A Novel", "Else"), SOURCE),
    )

    answer = look(world)

    # Which of the two came first is chance. The other goes on to its next, if it has one.
    assert len([title for title in world.looked_up if title.startswith("Same")]) == 1
    assert sum(one["dropped"].get("same_book", 0) for one in lines()[0]["ideas"]) == 1
    assert len(answer["books"]) == len(world.stored)


def test_a_find_without_a_usable_name_is_dropped_before_it_costs_anything(look) -> None:
    unusable = [web_book(" "), web_book("x" * 501), web_book("T", " ")]
    world = World(Library([UNRELATED]), THREE, web={"heist novel": unusable})

    assert look(world)["books"] == [] and len(world.requests_to("Explorer")) == 3 and world.looked_up == []


# --- how often --------------------------------------------------------------------------------------------------------


def test_a_third_search_in_one_turn_costs_nothing_and_says_so(look, lines) -> None:
    world = World(Library([vault(f"Vault {n}") for n in range(12)]), THREE)

    with look.turn(world):
        first, second, third = (find_books("One.") for _ in range(MAX_CALLS + 1))

    assert not {*titles(first["books"]), *titles(first["in_reserve"])} & {*titles(second["books"])}
    assert third["books"] == [] and "2 searches" in third["missing"][0]
    assert len(world.requests_to("Analyst")) == 2 and len(lines()) == 2


def test_two_searches_at_the_same_moment_keep_to_the_limits_of_the_turn(look) -> None:
    """The model may ask for both in one step, and they then run side by side."""
    together = threading.Barrier(2, timeout=10)
    shelf = [vault(f"Vault {n}") for n in range(3)] + [siege(f"Siege {n}") for n in range(3)]
    world = World(Library(shelf), THREE)
    world.before = lambda what, _detail: together.wait() if what == "analyst" else None

    with look.turn(world):
        both = [background.start(lambda: find_books("One."), "one") for _ in range(2)]
        given = [search.result(timeout=30) for search in both]

    one, other = (titles(answer["books"]) + titles(answer.get("in_reserve", [])) for answer in given)
    assert len(one + other) == len({*one, *other}) == 6


# --- the house rule on sessions ---------------------------------------------------------------------------------------


def test_nobody_holds_a_session_while_a_model_the_web_or_a_source_is_asked(look) -> None:
    web = {"heist novel": [web_book("A")], "siege story": [web_book("B")], "garden memoir": [web_book("C")]}
    world = World(Library([vault()]), THREE, web=web, sources=dict.fromkeys("ABC", SOURCE))

    look(world)

    # One question to the Analyst, three to the web, three to the sources; each from a thread without a session.
    assert world.open_while_asking == [0] * 7 and world.sessions > 0


# --- what the others are told -----------------------------------------------------------------------------------------


def test_the_reader_sees_the_steps_under_the_names_the_screen_knows(look) -> None:
    world = World(Library([vault()]), THREE, web={"siege story": [web_book("Walls")]}, sources={"Walls": SOURCE})

    look(world)

    assert world.steps == ["Analyst", "get_recommendation_candidates", "Explorer", "enrich_and_persist_work"]


def test_a_screen_that_cannot_be_reached_costs_nothing(look) -> None:
    def gone(_step: str) -> None:
        raise RuntimeError("event loop is closed")

    with look.turn(World(Library([vault()]), THREE)) as state:
        state.tell = gone
        assert titles(find_books("One.")["books"]) == ["Vault"]


def test_the_critic_can_open_the_books_by_their_titles(look) -> None:
    world = World(Library([vault()]), THREE, web={"siege story": [web_book("Walls")]}, sources={"Walls": SOURCE})

    with look.turn(world):
        find_books("One.")
        assert server._found_by_title("Vault") == key("Vault")
        assert server._found_by_title("Walls") == key("Walls")
        assert turn_context.current_brief.get() is None


def test_the_log_and_the_trace_hold_counts_and_no_word_of_anybody(look, lines) -> None:
    from opentelemetry.sdk.trace import TracerProvider

    world = World(
        Library([vault("Hidden Title", genres=("Thriller",)), siege()]),
        brainstorm(CLOSE, OTHER, STRETCH, avoid=["my secret dislike"]),
        web={"heist novel": [web_book("New Heist")]},
        sources={"New Heist": SOURCE},
    )
    tracer = TracerProvider().get_tracer("test")

    with tracer.start_as_current_span("execute_tool find_books") as span:
        look(world, "The reader's secret.", message="My secret message.", avoid=["a secret limit"])

    (line,) = lines()
    noted = json.loads(span.attributes["shelfwright.find_books"])
    assert noted == {name: value for name, value in line.items() if name not in ("severity", "message")}
    text = json.dumps(line)
    for private in ("secret", "Hidden", "New Heist", HEIST, "heist novel", str(READER)):
        assert private not in text, private
    assert line["request"] == {
        "avoid_nobody_gave": 0,
        "avoid_of_the_request": 0,
        "refusals_put_back": 1,
        "unsettled": 0,
        "collisions_held": 0,
        "collisions_asked": 0,
        "collisions_given_up": 0,
        "ideas_refused": 0,
        "open": True,
        "recent": False,
        "asked_for": 0,
        "to_avoid": 2,
        "stretches": 1,
    }
    assert line["ideas"][0] == {
        "reach": "close",
        "beyond_profile": True,
        "good": 1,
        "re_reads": 0,
        "left_out": {},
        "unknown_tropes": 1,
        "web_named": 1,
        "web_problem": None,
        "looked_up": 1,
        "look_ups": [{"seconds": line["ideas"][0]["look_ups"][0]["seconds"], "came_to": "new", "genres": 1}],
        "dropped": {},
        "kept": "new",
        "also_kept": [],
    }
    assert set(line["seconds"]) == {"prepare", "analyst", "catalog", "web", "look_up", "search", "whole"}
    assert line["books"] == {
        "presented": 3,
        "in_reserve": 0,
        "from_web_alone": 1,
        "new_to_us": 1,
        "re_reads": 0,
        "new_this_turn": 1,
    }
    assert line["reader_left"] is False


# --- what the model may send ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("given", "count"), [(0, 3), ("5", 5), (None, 3), (-2, 3), (99, 10), (True, 3), ("many", 3)])
def test_whatever_the_model_sends_for_a_number_is_read_or_is_three(look, given, count) -> None:
    kinds = (vault, siege, garden)
    world = World(Library([kind(f"{kind.__name__} {n}") for kind in kinds for n in range(6)]), THREE)

    assert len(look(world, count=given)["books"]) == count


@pytest.mark.parametrize("avoid", ["romance", ["romance", "", None, 5, " romance "], ("romance",)])
def test_whatever_the_model_sends_for_a_list_of_limits_is_read(look, avoid) -> None:
    world = World(Library([vault(genres=("Romance",))]), THREE)

    assert look(world, avoid=avoid)["to_avoid"] == [{"words": "romance", "our_tags_can_tell": "all"}]
