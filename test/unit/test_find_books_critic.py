"""`find_books` with the Critic as its last step (GH #360, ADR-130): whole searches over the made-up world.

What counts of an answer is in `test_ideas_critic.py`. Here: what reaches the Critic, what reaches the Librarian, and what
happens when the Critic fails, is late, or the reader goes away.
"""

from __future__ import annotations

import json
import re
import threading
import time

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.agents.switches import CYCLE_CRITIC_SETTING, IDEAS_SETTING
from agentic_librarian.core import background
from agentic_librarian.ideas import cycle
from agentic_librarian.ideas.critic import Taste
from agentic_librarian.ideas.cycle import LIMITS, find_books
from agentic_librarian.ideas.turn_state import MAX_CALLS
from agentic_librarian.reader_profile.record import ReaderRecord
from test.reader_profile_fakes import dana, inputs
from test.unit.find_books_harness import (
    CLOSE,
    OTHER,
    SOURCE,
    STRETCH,
    THREE,
    WAR,
    FindBooks,
    Says,
    World,
    garden,
    log_lines,
    siege,
    titles,
    told_books,
    vault,
    wait_for,
    web_book,
)
from test.unit.ideas_harness import Book, Library, brainstorm, key


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    monkeypatch.setenv(IDEAS_SETTING, "on")
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


def _world(critic: Says | BaseException | HelperAnswer | None = None, **more) -> World:
    """Two books of ours for the first idea, one for each of the others, and the web's for the first and the stretch."""
    return World(
        Library([vault("Best", best=True), vault("Second"), siege(), garden()]),
        more.pop("brainstorm", THREE),
        web={"heist novel": [web_book("New Heist")], "garden memoir": [web_book("New Garden")]},
        sources={"New Heist": SOURCE, "New Garden": SOURCE},
        critic=critic or Says(),
        **more,
    )


ALL = ["Best", "Second", "Siege", "Garden", "New Heist", "New Garden"]
BY_CODE = (["Best", "New Garden", "Siege"], ["New Heist", "Garden", "Second"])


def _given(answer: dict) -> tuple[list[str], list[str]]:
    return titles(answer["books"]), titles(answer.get("in_reserve", []))


# --- what reaches the Critic -----------------------------------------------------------------------------------------------


def test_it_gets_every_book_of_the_set_and_everything_that_was_asked_for_and_refused(look) -> None:
    asked = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["not too long"], avoid=["sad endings"], recent=True)
    world = _world(brainstorm=asked, taste=Taste(ReaderRecord(inputs(dana())), [("Dragons of Ash", ("Fantasy",))]))
    for book in world.library.books:
        book.year = 2026

    look(world, "New ones, nothing long.", message="What is new? No sad endings.", avoid=["gore"])

    (request,) = world.requests_to("Critic")
    assert sorted(told_books(request.text)) == sorted(ALL)
    assert (
        'READER\'S MESSAGE\n"What is new? No sad endings."' in request.text
        and '"New ones, nothing long."' in request.text
    )
    assert "ASKED FOR\nA1. not too long\nA2. a new book\n" in request.text
    # What the Librarian passed on and the Analyst dropped is there too.
    assert "(A new book: first published in 2025 or 2026.)" in request.text
    assert "REFUSED\nR1. sad endings\nR2. gore\n" in request.text
    assert (
        "Read and did not enjoy: Enemies to Lovers" in request.text and '- "Dragons of Ash" (Fantasy)' in request.text
    )
    assert not request.web_search


def test_a_wish_for_what_is_held_to_as_refused_is_not_told(look) -> None:
    """The Librarian is asked which of the two holds. The Critic cannot know, and "A1. romance, R1. romance" would cost
    every book: some are not what was asked for, the others have what is refused."""
    asked = ["romance", "a tense book"]
    world = _world(brainstorm=brainstorm(CLOSE, OTHER, STRETCH, asked_for=asked, avoid=["romance"]))

    answer = look(world, message="I said no romance, but a romance is fine now", avoid=["romance"])

    assert "ASKED FOR\nA1. a tense book\n\nREFUSED\nR1. romance\n" in world.requests_to("Critic")[0].text
    assert "both asked for and refused" in answer["unsettled"][0]
    assert [entry["words"] for entry in answer["asked_for"]] == asked  # the Librarian hears of both


def test_nothing_but_thrillers_among_the_refusals_is_told_as_a_wish(look) -> None:
    world = _world()

    look(world, avoid=["nothing but thrillers", "gore"])

    assert "ASKED FOR\nA1. nothing but thrillers\n\nREFUSED\nR1. gore\n" in world.requests_to("Critic")[0].text


def test_a_wish_that_our_tags_show_is_not_missing(look) -> None:
    world = _world(Says(out={"Best": ("not_asked", "A1"), "Garden": ("not_asked", "A1")}))
    world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["a thriller"])
    for book in world.library.books:
        book.genres = ("Thriller",) if book.title != "Garden" else ("Memoir",)

    answer = look(world)

    told = {book["title"]: book.get("unchecked", False) for book in (*answer["books"], *answer["in_reserve"])}
    assert told["Best"] is True and "Garden" not in told


def test_nothing_but_thrillers_shown_by_our_tags_is_not_missing(look) -> None:
    world = _world(Says(out={"Best": ("not_asked", "A1"), "Garden": ("not_asked", "A1")}))
    world.brainstorm = brainstorm(CLOSE, OTHER, STRETCH, asked_for=["nothing but thrillers"])
    for book in world.library.books:
        book.genres = ("Thriller",) if book.title != "Garden" else ("Memoir",)

    answer = look(world)

    told = {book["title"]: book.get("unchecked", False) for book in (*answer["books"], *answer["in_reserve"])}
    assert told["Best"] is True and "Garden" not in told


def test_a_later_volume_that_may_be_their_next_stays(look, lines) -> None:
    """They have finished a book by that author that we have linked to no series: how far they are is not known."""
    world = _world(Says(out={"Second": ("later_volume", ""), "New Heist": ("later_volume", "")}))
    world.unplaced = {key("Second"): ("The First Vault",)}

    answer = look(world)

    told = [*answer["books"], *answer["in_reserve"]]
    assert "Second" in titles(told) and "New Heist" not in titles(told)
    assert answer["left_out"] == {"the Critic: is a later volume, and we do not know how far they are": 1}


UNPLACED_MISSING = (
    "What the reader has read of series that we have not linked could not be read: no book was left out as a later"
    " volume, and those it wanted out are unchecked."
)


@pytest.mark.parametrize("how", ["failed", "late"])
def test_without_their_unlinked_reads_a_later_volume_does_not_count(look, lines, how) -> None:
    """It may be their real next volume; the read failed, or the search's time was gone before it began."""
    world = _world(Says(out={"Second": ("later_volume", "")}))
    world.unplaced = RuntimeError("pool") if how == "failed" else {}
    if how == "late":
        world.before = lambda what, _detail: time.sleep(0.6) if what == "web" else None
        look.limits(whole=0.5, worth_asking=0.1, prepare=0.2)

    answer = look(world)

    told = {book["title"]: book.get("unchecked") for book in (*answer["books"], *answer.get("in_reserve", []))}
    assert told.get("Second") is True and "left_out" not in answer
    assert UNPLACED_MISSING in answer["missing"]
    line = lines()[-1]
    assert "unplaced" in line[how] and line["critic"]["left_out"] == {}


def test_the_critic_checks_every_set_also_one_that_was_found_without_ideas(look) -> None:
    world = _world(Says(best_first=("Siege",), out={"Second": ("refused", "R1")}), brainstorm=RuntimeError("down"))
    world.plain = {"candidates": [{"id": str(key(title))} for title in ("Best", "Second", "Siege")]}

    answer = look(world, "A tense one.", avoid=["gore"])

    (request,) = world.requests_to("Critic")
    assert "BOOKS FROM A PLAIN SEARCH" in request.text and "REFUSED\nR1. gore" in request.text
    assert _given(answer) == (["Siege", "Best"], [])
    assert answer["left_out"] == {"the Critic: has something they want to avoid": 1}


def test_a_search_that_found_nothing_asks_nobody(look, lines) -> None:
    world = World(Library([vault()], held={"Vault"}), THREE)

    answer = look(world)

    assert answer["books"] == [] and world.requests_to("Critic") == [] and "critic" not in lines()[0]
    assert "No book was found that may be offered." in answer["missing"]


# --- what reaches the Librarian --------------------------------------------------------------------------------------------


def test_only_kept_books_come_back_ranked_within_their_idea_each_with_its_sentence(look, lines) -> None:
    says = Says(best_first=("Garden", "New Heist"), out={"Best": ("not_the_idea", ""), "Siege": ("refused", "R1")})

    answer = look(_world(says), avoid=["gore"])

    assert _given(answer) == (["New Heist", "Garden", "Second"], ["New Garden"])
    assert [book["why_it_suits"] for book in answer["books"]] == [
        f"{title} is one for you." for title in titles(answer["books"])
    ]
    text = json.dumps(answer)
    assert "unchecked" not in text and "not_checked" not in answer and '"Best"' not in text
    assert answer["missing"] == ["The Critic left out every book it was given for idea 2."]
    assert answer["left_out"] == {
        "the Critic: does not show to be the book its idea describes": 1,
        "the Critic: has something they want to avoid": 1,
    }
    assert answer["to_avoid"][0]["words"] == "gore"  # the Librarian still hears of both lists
    (line,) = lines()
    assert line["critic"] == {
        "books": 6,
        "kept": 4,
        "unchecked": 0,
        "left_out": {"not_the_idea": 1, "refused": 1},
        "web_left_out": 0,
        "stretch_left_out": 0,
        "overruled": 0,
        "threw_out_all": False,
        "moved": 2,
        "not_judged": 0,
        "finds_left_out": 0,
    }
    assert line["seconds"]["critic"] >= 0 and line["books"]["presented"] == 3


def test_the_record_says_which_unchecked_books_it_never_judged_and_how_many_finds_it_left_out(look, lines) -> None:
    """For the eval (GH #360, ADR-133): a book it was silent on and one whose refusal named no entry both come back
    unchecked, for different reasons; and a find it left out is no find that was paid for and never told."""
    says = Says(out={"New Heist": ("refused", "R1"), "Siege": ("refused", "")}, silent_on=("Garden",))

    answer = look(_world(says), avoid=["gore"])

    critic = lines()[0]["critic"]
    assert critic["left_out"] == {"refused": 1} and critic["overruled"] == 1
    assert (critic["unchecked"], critic["not_judged"]) == (2, 1)
    assert critic["web_left_out"] == critic["finds_left_out"] == 1
    assert {book["title"] for book in (*answer["books"], *answer["in_reserve"]) if book.get("unchecked")} == {
        "Siege",
        "Garden",
    }


def test_a_find_that_our_catalog_search_found_too_is_counted_among_the_finds_it_left_out(look, lines) -> None:
    """The web named a book of ours. Left out, it is no outside book, and it was still the idea's kept find."""
    world = _world(Says(out={"Best": ("refused", "R1")}))
    world.web = {"heist novel": [web_book("Best", author="Ada Vane")], "garden memoir": [web_book("New Garden")]}

    look(world, avoid=["gore"])

    critic = lines()[0]["critic"]
    assert (critic["web_left_out"], critic["finds_left_out"]) == (0, 1)


def test_fewer_books_are_handed_over_when_fewer_are_kept_and_none_when_none_is(look) -> None:
    two = Says(out={title: ("refused", "R1") for title in ALL if title not in ("Best", "Garden")})
    answer = look(_world(two), avoid=["gore"])
    assert _given(answer) == (["Best", "Garden"], [])
    assert answer["missing"] == ["The Critic left out every book it was given for idea 2."]

    none = look(_world(Says(out=dict.fromkeys(ALL, ("refused", "R1")))), avoid=["gore"])
    assert _given(none) == ([], [])
    assert none["missing"] == [
        "Nothing is left: by the Critic's reading every book it was given has something the reader refuses. Tell them so."
    ]
    assert none["left_out"] == {"the Critic: has something they want to avoid": 6}


def test_when_it_throws_out_everything_the_refused_stay_out_and_the_rest_come_back_with_its_doubt(look, lines) -> None:
    out = {**dict.fromkeys(ALL, ("not_the_idea", "")), "Best": ("refused", "R1"), "Siege": ("not_asked", "A1")}

    answer = look(_world(Says(out=out)), avoid=["gore"])

    assert _given(answer) == (["New Heist", "New Garden", "Siege"], ["Second", "Garden"])
    assert all(book["unchecked"] for book in (*answer["books"], *answer["in_reserve"]))
    assert answer["missing"] == [
        "The Critic wanted every book out. What it says the reader refuses stays out; the others are here, unchecked and"
        " in doubt: say so when you offer one."
    ]
    assert answer["left_out"] == {"the Critic: has something they want to avoid": 1}
    critic = lines()[0]["critic"]
    assert (critic["kept"], critic["unchecked"], critic["overruled"], critic["left_out"], critic["threw_out_all"]) == (
        0,
        5,
        5,
        {"refused": 1},
        True,
    )
    assert critic["not_judged"] == 0  # it judged every book, and wanted every one out


def test_an_idea_that_lost_every_book_to_the_critic_is_named(look) -> None:
    out = {"Garden": ("not_the_idea", ""), "New Garden": ("not_the_idea", ""), "Best": ("not_the_idea", "")}

    answer = look(_world(Says(out=out)))

    assert _given(answer)[0] == ["New Heist", "Siege", "Second"]
    assert answer["missing"] == ["The Critic left out every book it was given for idea 3."]


def test_good_books_behind_the_reserve_take_the_place_of_those_that_are_left_out(look) -> None:
    """It gets ten books where there are as many, though the answer holds six and the web's."""
    shelf = [kind(f"{kind.__name__} {n}") for kind in (vault, siege, garden) for n in range(5)]
    six = sum(_given(look(World(Library(shelf), THREE))), [])
    world = World(Library(shelf), THREE, critic=Says(out=dict.fromkeys(six, ("refused", "R1"))))

    books, reserve = _given(look(world, avoid=["gore"]))

    assert len(told_books(world.requests_to("Critic")[0].text)) == 10
    assert (len(six), len(books), len(reserve)) == (6, 3, 1) and not {*books, *reserve} & {*six}


def test_a_book_it_forgot_is_marked_and_the_others_are_not(look) -> None:
    answer = look(_world(Says(silent_on=("Siege",))))

    assert [book.get("unchecked") for book in answer["books"]] == [None, None, True]
    assert "why_it_suits" not in answer["books"][2]


def test_the_brief_and_the_found_books_hold_no_book_that_was_left_out(look) -> None:
    with look.turn(_world(Says(out={"Best": ("refused", "R1")}))) as state:
        find_books("One.", avoid=["gore"])
        assert "Best" not in [book.title for book in state.given()] and len(state.given()) == 5


def test_the_nearest_books_are_marked_since_nobody_has_checked_them(look) -> None:
    near = Book("Nearly", ("The Siege", WAR))

    answer = look(World(Library([vault(), near]), THREE))

    (nearest,) = [book for one in answer["nothing_found"] for book in one["nearest"]]
    assert (nearest["title"], nearest["unchecked"]) == ("Nearly", True)


def test_the_critics_time_is_not_taken_from_the_second_search(look) -> None:
    world = _world()
    world.before = lambda what, _detail: time.sleep(1.0) if what == "critic" else None

    with look.turn(world) as state:
        find_books("One.")
        assert state.spent < 1.0  # with the Critic's time it would be more; the margin is for a busy host

    # So a search takes this at most, and the searches of a turn this, beside the 300 seconds after which Cloud Run
    # ends a request.
    assert LIMITS.whole + LIMITS.critic == 37
    assert LIMITS.turn + MAX_CALLS * LIMITS.critic == 56


def test_two_searches_at_the_same_moment_still_give_no_book_twice(look) -> None:
    together = threading.Barrier(2, timeout=10)
    world = _world()
    world.web = {}
    world.before = lambda what, _detail: together.wait() if what == "critic" else None

    with look.turn(world):
        both = [background.start(lambda: find_books("One."), "one") for _ in range(2)]
        given = [_given(search.result(timeout=30)) for search in both]

    told = [title for books, reserve in given for title in (*books, *reserve)]
    assert sorted(told) == ["Best", "Garden", "Second", "Siege"]


def test_the_librarian_is_told_of_what_the_answer_really_holds(look) -> None:
    """Its instruction names the parts of the answer by their keys."""
    world = _world(
        Says(silent_on=("Best",)), brainstorm=brainstorm(CLOSE, OTHER, STRETCH, asked_for=["war"], avoid=["war"])
    )
    # Passed on by the Librarian, so that it is asked about: one the Analyst alone wrote is dropped (GH #416).
    text = json.dumps(look(world, avoid=["war"]))

    instruction = prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION
    finding = instruction[instruction.index("FINDING BOOKS") : instruction.index("SERIES:")]
    # The tool, its arguments and the presenting tool are named too (GH #415); they are no part of the answer.
    named = {"find_books", "avoid", "rereads", "enrich_and_persist_work", "present_recommendations"}
    keys = set(re.findall(r"'([a-z_]+)'", finding)) - named
    assert {"unchecked", "why_it_suits", "in_reserve", "asked_for", "to_avoid", "pages_say", "unsettled"} <= keys
    assert "our_tags_can_tell" not in keys
    # `test_find_books.py` sees them, a re-read's 're_read' among them.
    unchanged = {"stands_in_for", "nearest", "nothing_found", "not_known_to_be", "re_read"}
    assert "re_read" in keys
    for name in keys - unchanged:
        assert f'"{name}": ' in text, name


# --- when it fails, is late, or nobody waits any more --------------------------------------------------------------------------


@pytest.mark.parametrize("problem", [RuntimeError("down"), HelperAnswer(problem="wrong_format", detail="empty")])
def test_without_its_answer_codes_own_order_holds_and_the_librarian_is_told(look, lines, problem) -> None:
    answer = look(_world(problem))

    assert _given(answer) == BY_CODE
    assert all(book["unchecked"] is True for book in (*answer["books"], *answer["in_reserve"]))
    assert answer["missing"] == [
        "The Critic did not answer this time: nobody has held these books against what the reader asked for and refuses."
    ]
    (line,) = lines()
    assert line["failed"] == ["critic"] and line["critic"] == {"books": 6, "kept": 0, "unchecked": 6}


def test_when_it_is_late_the_answer_comes_in_time(look, lines) -> None:
    released = threading.Event()
    world = _world()
    world.before = lambda what, _detail: released.wait(20) if what == "critic" else None
    look.limits(critic=0.3, worth_asking=0.1)
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 5 and _given(answer) == BY_CODE and "did not answer in time" in answer["missing"][0]
    assert lines()[0]["late"] == ["critic"]


def test_its_share_is_there_however_slow_the_others_were(look) -> None:
    """It lies on top of the others': a search that used up its time still has its books checked."""
    world = _world()
    released = threading.Event()
    world.before = lambda what, _detail: released.wait(20) if what == "web" else None
    look.limits(whole=0.6, worth_asking=0.1)

    answer = look(world)
    released.set()

    assert len(world.requests_to("Critic")) == 1 and "unchecked" not in json.dumps(answer["books"])
    assert LIMITS.critic > LIMITS.worth_asking


def test_nothing_is_asked_when_there_is_no_time_for_an_answer(look, lines) -> None:
    look.limits(critic=0.05, worth_asking=0.1)
    world = _world()

    assert _given(look(world)) == BY_CODE
    assert world.requests_to("Critic") == [] and "Critic" not in world.steps and lines()[0]["late"] == ["critic"]


def test_when_the_reader_leaves_the_critic_is_not_asked_and_the_tool_is_free_at_once(look, lines) -> None:
    released = threading.Event()
    waiting: list[str] = []

    def wait_there(what: str, detail: str) -> None:
        if what == "critic":
            waiting.append(detail)
            released.wait(20)

    world = _world()
    world.before = wait_there
    with look.turn(world):
        search = background.start(lambda: find_books("One."), "the-tool")
        assert wait_for(lambda: bool(waiting))
    search.result(timeout=5)
    released.set()
    assert lines()[0]["reader_left"] is True and len(world.requests_to("Critic")) == 1

    gone = threading.Event()
    world = _world()
    world.before = lambda what, _detail: gone.wait(20) if what == "web" else None
    with look.turn(world):
        search = background.start(lambda: find_books("One."), "the-tool")
        assert wait_for(lambda: len(world.requests_to("Explorer")) == 3)
    search.result(timeout=5)
    gone.set()
    assert world.requests_to("Critic") == [] and "Critic" not in world.steps


def test_without_the_readers_record_it_judges_the_rest(look, lines) -> None:
    world = _world(Says(out={"Second": ("disliked_kind", "")}), taste=RuntimeError("pool"))

    answer = look(world)

    assert "They could not be read this time." in world.requests_to("Critic")[0].text
    assert len(answer["books"]) + len(answer["in_reserve"]) == 6
    assert answer["missing"] == [
        "What the reader rated low and marked Not for me could not be read: no book was held against it."
    ]
    assert lines()[0]["failed"] == ["taste"]


@pytest.mark.parametrize("part", ["judge", "request_text"])
def test_a_fault_in_our_own_step_does_not_lose_the_books(look, monkeypatch, caplog, lines, part) -> None:
    """They are found and paid for. And no word of the reader's gets into the log."""

    def broken(*_args):
        raise ValueError("about my divorce")

    monkeypatch.setattr(cycle.critic, part, broken)

    answer = look(_world(), message="about my divorce")

    assert _given(answer) == BY_CODE and all(book["unchecked"] for book in answer["books"])
    assert "ValueError" in caplog.text and "divorce" not in caplog.text and lines()[0]["failed"] == ["critic"]


# --- the house rules ----------------------------------------------------------------------------------------------------------


def test_nobody_holds_a_session_while_the_critic_is_asked_and_the_reader_sees_the_step(look) -> None:
    world = _world()

    look(world)

    assert world.open_while_asking == [0] * 7  # the Analyst, the web three times, the sources twice, the Critic
    assert world.steps[-1] == "Critic" and world.steps.count("Critic") == 1


def test_neither_the_log_nor_the_trace_holds_a_word_of_the_books_or_the_reader(look, lines) -> None:
    from opentelemetry.sdk.trace import TracerProvider

    with TracerProvider().get_tracer("test").start_as_current_span("execute_tool find_books") as span:
        look(_world(Says(out={"Best": ("refused", "R1")})), "A secret.", message="My secret.", avoid=["a secret limit"])

    (line,) = lines()
    noted = json.loads(span.attributes["shelfwright.find_books"])
    assert noted["critic"] == line["critic"] and noted["critic"]["left_out"] == {"refused": 1}
    for private in ("secret", "Best", "one for you", "Its facts"):
        assert private not in json.dumps(line), private


@pytest.mark.parametrize("switched_off", [CYCLE_CRITIC_SETTING, IDEAS_SETTING])
def test_off_the_search_is_what_it_was(look, lines, monkeypatch, switched_off) -> None:
    """The switch has no effect without the ideas either."""
    monkeypatch.delenv(switched_off)
    world = _world(Says(out={"Best": ("not_the_idea", "")}))
    world.before = lambda what, _detail: pytest.fail("the Critic was asked") if what == "critic" else None

    answer = look(world)

    assert _given(answer) == BY_CODE and "Nobody has checked the books from the web" in answer["not_checked"]
    assert not {"why_it_suits", "unchecked"} & {name for book in answer["books"] for name in book}
    (line,) = lines()
    assert "critic" not in line and "critic" not in line["seconds"] and world.requests_to("Critic") == []
