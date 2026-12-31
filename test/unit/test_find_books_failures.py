"""`find_books` when a part of it fails, is late, or the reader goes away (GH #347, ADR-124).

It must never be worse than silence: the Librarian gets what there is, and is told in plain words what is missing.
"""

from __future__ import annotations

import threading
import time
import tomllib
from collections.abc import Callable
from concurrent.futures import wait as futures_wait
from dataclasses import fields
from datetime import date
from pathlib import Path

import pytest

from agentic_librarian.agents.helpers import HelperAnswer
from agentic_librarian.core import background
from agentic_librarian.ideas import cycle, finds
from agentic_librarian.ideas import record as record_module
from agentic_librarian.ideas.cycle import LIMITS, Limits, find_books
from agentic_librarian.ideas.turn_state import MAX_CALLS
from test.unit.find_books_harness import (
    SOURCE,
    THREE,
    FindBooks,
    World,
    log_lines,
    siege,
    titles,
    vault,
    wait_for,
    web_book,
)
from test.unit.ideas_harness import READER, Book, Library, key

NEW = {"heist novel": "New Heist", "siege story": "New Siege", "garden memoir": "New Garden"}


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    """The log lines of the searches so far."""
    return log_lines(capsys)


def _world(**changes) -> World:
    """Two books of ours, and one new book on the web for each idea."""
    web = {kind: [web_book(title)] for kind, title in NEW.items()}
    values = {"web": web, "sources": dict.fromkeys(NEW.values(), SOURCE), **changes}
    return World(Library([vault(), siege()]), values.pop("brainstorm", THREE), **values)


def _threads() -> list[str]:
    return [thread.name for thread in threading.enumerate() if thread.name.startswith(("find-books", "helper-"))]


# --- a part fails -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("problem", [RuntimeError("down"), HelperAnswer(problem="wrong_format", detail="empty")])
def test_without_ideas_the_reader_gets_todays_search(look, lines, problem) -> None:
    world = _world(brainstorm=problem)
    names = ("Old", "Older", "Lately", "Plain", "Hearts")
    world.library.books += [Book(title, (), ("Romance",) if title == "Hearts" else ("Thriller",)) for title in names]
    world.library.read = [("Old", date(2015, 2, 1), 5), ("Older", date(2014, 2, 1), 5), ("Lately", date(2023, 2, 1), 5)]
    world.plain = {"candidates": [{"id": str(key(title))} for title in names]}

    answer = look(world, "A tense heist.", avoid=["romance"])

    assert titles(answer["books"]) == ["Plain", "Old"]  # five years, one at most, and the refusal holds here too
    assert world.plain_searches == [{"targets": ["A tense heist."], "limit": 12, "exclude_tropes": ["romance"]}]
    assert answer["to_avoid"][0]["words"] == "romance"
    assert "No ideas could be thought up" in answer["missing"][0] and "web was not asked" in answer["missing"][0]
    assert world.requests_to("Explorer") == [] and lines()[0]["failed"] == ["analyst"]


def test_with_neither_ideas_nor_a_catalog_the_answer_says_so(look) -> None:
    answer = look(_world(brainstorm=RuntimeError("down"), plain=RuntimeError("down as well")))

    assert answer["books"] == [] and answer["missing"] == [
        "Neither ideas nor a search of our catalog came through. Nothing was found."
    ]


def test_one_failed_web_request_costs_only_its_own_idea(look, lines) -> None:
    world = _world()
    world.web["heist novel"] = RuntimeError("down")

    answer = look(world)

    assert titles(answer["books"]) == ["Vault", "New Garden", "Siege"]
    assert titles(answer["in_reserve"]) == ["New Siege"]
    assert answer["missing"] == ["For idea 1 the web did not answer this time."]
    (line,) = lines()
    assert line["failed"] == ["web_1"] and [one["web_problem"] for one in line["ideas"]] == ["web failed", None, None]


def test_without_the_web_there_are_our_own_books_and_the_ideas_that_found_none(look) -> None:
    answer = look(_world(web=dict.fromkeys(NEW, HelperAnswer(problem="refused", detail="SAFETY"))))

    assert titles(answer["books"]) == ["Vault", "Siege"] and "not_checked" not in answer
    assert [one["idea"] for one in answer["nothing_found"]] == [3] and len(answer["missing"]) == 3


def test_without_the_catalogs_search_there_are_the_webs_books(look, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise RuntimeError(f"statement of {READER}")

    with look.turn(_world()):
        monkeypatch.setattr(cycle, "search_for_ideas", broken)
        answer = find_books("One.")

    assert titles(answer["books"]) == ["New Heist", "New Garden", "New Siege"]
    assert answer["missing"] == ["Our own catalog could not be searched: every book here comes from the web."]


def test_a_look_up_that_breaks_off_leaves_the_book_out_and_says_so(look) -> None:
    world = _world()
    world.sources["New Garden"] = RuntimeError("connection lost")

    answer = look(world)

    assert titles(answer["books"]) == ["Vault", "Siege", "New Heist"]
    assert answer["missing"] == [
        "For idea 3 the web named books that could not be looked up this time. They are left out."
    ]


def test_a_book_from_the_web_that_could_not_be_checked_is_not_offered(look, monkeypatch) -> None:
    """It may be one that they have read or refused."""

    def broken(*_args, **_kwargs):
        raise RuntimeError("connection lost")

    monkeypatch.setattr(finds, "check_find", broken)

    answer = look(_world())

    assert titles(answer["books"]) == ["Vault", "Siege"] and "New" not in str(answer["books"])
    assert len(answer["missing"]) == 3 and all("could not be looked up" in told for told in answer["missing"])


@pytest.mark.parametrize("broken", [{"error": "could not be read"}, RuntimeError("pool")])
def test_without_the_profile_the_ideas_rest_on_the_message(look, lines, broken) -> None:
    world = _world(profile=broken)

    answer = look(world)

    assert titles(answer["books"])[0] == "Vault" and "reading history could not be read" in answer["missing"][0]
    assert "It could not be read this time" in world.requests_to("Analyst")[0].text
    (line,) = lines()
    assert line["failed"] == ["profile"] and {one["beyond_profile"] for one in line["ideas"]} == {None}


def test_with_the_whole_database_gone_the_tool_still_answers(look) -> None:
    def gone(what: str, _detail: str) -> None:
        if what == "session":
            raise RuntimeError("gone")

    answer = look(_world(profile=RuntimeError("gone"), before=gone))

    assert answer["books"] == [] and len(answer["missing"]) == 6
    assert [one["idea"] for one in answer["nothing_found"]] == [1, 2, 3]


def test_a_fault_in_the_search_itself_is_an_answer_and_stays_out_of_the_log(look, monkeypatch, caplog, lines) -> None:
    def broken(**_kwargs):
        raise ValueError("about my divorce")

    monkeypatch.setattr(cycle.reply, "answer", broken)

    answer = look(_world(), message="about my divorce")

    assert answer["books"] == [] and "did not work" in answer["missing"][0]
    assert "ValueError" in caplog.text and "divorce" not in caplog.text
    assert lines()[0]["failed"] == ["search"]


# --- a part is late ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("slow", "limits", "books", "late"),
    [
        (("analyst", ""), {"analyst": 0.2}, [], ["analyst"]),
        (("web", "heist novel"), {"web": 0.4}, ["Vault", "New Garden", "Siege"], ["web_1"]),
        (("sources", "New Garden"), {"look_up": 0.4}, ["Vault", "Siege", "New Heist"], ["look_up_3"]),
        (
            ("session", "find-books-catalog"),
            {"catalog": 0.4},
            ["New Heist", "New Garden", "New Siege"],
            ["catalog"],
        ),
    ],
    ids=["ideas", "web", "look-up", "catalog"],
)
def test_what_is_late_is_left_out_and_the_answer_comes_in_time(look, lines, slow, limits, books, late) -> None:
    released = threading.Event()
    world = _world(before=lambda *what: released.wait(20) if what == slow else None)
    look.limits(**limits)
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 5
    assert (titles(answer["books"]), lines()[0]["late"]) == (books, late) and answer["missing"]


def test_our_own_books_are_waited_for_when_the_web_is_quicker(look) -> None:
    world = _world(web={}, before=lambda *what: time.sleep(0.3) if what == ("session", "find-books-catalog") else None)

    answer = look(world)

    assert titles(answer["books"]) == ["Vault", "Siege"] and "missing" not in answer


def test_a_book_that_comes_too_late_is_not_stored(look) -> None:
    """The reader has the answer already: a book nobody hears of must not cost an analysis."""
    released = threading.Event()
    world = _world(before=lambda *what: released.wait(20) if what == ("sources", "New Garden") else None)
    look.limits(look_up=0.4)

    look(world)
    released.set()

    assert wait_for(lambda: not _threads())
    assert "New Garden" in world.looked_up and "New Garden" not in world.stored


class _Clock:
    """The clock of `TimeLeft` alone, which a made-up source moves on: the real limits, without waiting for them."""

    def __init__(self) -> None:
        self.ahead = 0.0

    def monotonic(self) -> float:
        return time.monotonic() + self.ahead


def test_an_idea_whose_first_look_up_fails_slowly_still_gets_its_second(look, monkeypatch, lines) -> None:
    """The first look (#347): a new book took 5 s to look up, 7.2 at most, and an idea had 7 s for all of its look-ups,
    so a first find that fell left no time for the second. 17 of 18 ideas had a find, 13 kept one."""
    clock = _Clock()
    monkeypatch.setattr(background, "time", clock)
    takes = {"Nowhere": 6.0, "New Garden": 5.0}

    def sources_take_their_time(what: str, detail: str) -> None:
        if what == "sources" and detail in takes:
            clock.ahead += takes[detail]

    world = _world(web={"garden memoir": [web_book("Nowhere"), web_book("New Garden")]}, before=sources_take_their_time)

    answer = look(world)

    assert world.looked_up == ["Nowhere", "New Garden"] and world.stored == ["New Garden"]
    assert "New Garden" in titles(answer["books"])
    (record,) = lines()
    assert [each["came_to"] for each in record["ideas"][2]["look_ups"]] == ["not_found", "new"]
    assert "look_up_3" not in record["late"]


def test_the_whole_and_the_turn_stay_as_they_were_when_the_webs_share_grew() -> None:
    """The web's share went from 8 to 15 s (#190, ADR-147) and nothing else moved: the worst case of a search and of a
    turn is what it was. The shares of the parts that follow each other now add up to more than the whole, so a web
    answer that uses all of its share leaves the look-up less (`test_a_slow_web_answer_takes_its_time_from_the_look_up`).
    """
    assert (LIMITS.whole, LIMITS.turn, LIMITS.look_up, LIMITS.web) == (30, 42, 12, 15)
    assert LIMITS.prepare + LIMITS.analyst + max(LIMITS.web, LIMITS.scouts) + LIMITS.look_up > LIMITS.whole
    assert LIMITS.whole < LIMITS.turn < MAX_CALLS * LIMITS.whole
    # A second search after a first that used all of its time still has as long as one idea's look-ups.
    assert LIMITS.turn - LIMITS.whole == LIMITS.look_up


def _on_the_clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    """A clock that a made-up helper or source moves on, read by every time limit of the search and by its record, so
    that the real limits hold without waiting for them. Every wait looks at it often: a jump is seen at once."""
    clock = _Clock()
    for module in (background, cycle, record_module):
        monkeypatch.setattr(module, "time", clock)
    monkeypatch.setattr(
        background,
        "wait_for_any",
        lambda futures, timeout=None, return_when=None: futures_wait(futures, min(timeout or 0.05, 0.05), return_when),
    )
    return clock


def _when_the_others_are_done(monkeypatch: pytest.MonkeyPatch) -> Callable[[], bool]:
    """Waits until the two ideas without a web find have ended their look-ups, which also waited for the catalog's
    answer (`_Ours.do_not_meet`): a clock moved on before then would make them, or the catalog, late as well."""
    ended = threading.Semaphore(0)
    real = cycle.look_up_finds

    def look_up_finds(finds, *args, **kwargs):
        try:
            return real(finds, *args, **kwargs)
        finally:
            if not finds:
                ended.release()

    monkeypatch.setattr(cycle, "look_up_finds", look_up_finds)
    return lambda: ended.acquire(timeout=5) and ended.acquire(timeout=5)


def _moves_on(clock: _Clock, seconds: float) -> None:
    """The clock moved on in steps that every wait sees (`_on_the_clock` looks every 0.05 s): an answer that comes after
    a limit is late, as it is when real time passes, and not taken because it is there when the waiter looks. The real
    time of the steps counts towards ``seconds``."""
    until = clock.monotonic() + seconds
    while (left := until - clock.monotonic()) > 0:
        clock.ahead += min(1.0, left)
        if left > 1.0:
            time.sleep(0.1)


def _garden_alone(before) -> World:
    """Only the garden idea, which our catalog does not meet, has a book on the web: a clock moved on while another
    idea's look-up ran would make that one late too."""
    return _world(web={"garden memoir": [web_book("New Garden")]}, before=before)


@pytest.mark.parametrize("seconds", [8.5, 12.0, 14.0])
def test_a_web_answer_after_eight_seconds_but_within_its_share_is_used(look, monkeypatch, lines, seconds) -> None:
    """The Claude route's web requests took 5.3, 7.4, 7.9, 8.7, 9.6 and 12.0 s in the trial of 31 Dec 2026 (#190); at
    the old 8 s, 5 of 6 web requests of the smoke run before it were late."""
    clock = _on_the_clock(monkeypatch)
    others_done = _when_the_others_are_done(monkeypatch)
    look_up_had: list[float] = []

    def takes_its_time(what: str, detail: str) -> None:
        if (what, detail) == ("web", "garden memoir"):
            assert others_done()
            _moves_on(clock, seconds)
        if what == "sources":
            look_up_had.append(background.seconds_left_here())

    world = _garden_alone(takes_its_time)

    answer = look(world)

    assert world.looked_up == ["New Garden"] and world.stored == ["New Garden"]
    assert titles(answer["books"]) == ["Vault", "New Garden", "Siege"] and "missing" not in answer
    (record,) = lines()
    assert record["late"] == [] and record["failed"] == []
    assert record["ideas"][2]["web_named"] == 1 and record["ideas"][2]["web_problem"] is None
    assert record["ideas"][2]["kept"] == "new"
    assert seconds <= record["seconds"]["web"] < LIMITS.web
    # The whole had more than 12 s left after the web: the look-up had its own share in full.
    assert look_up_had and LIMITS.look_up - 0.5 < look_up_had[0] <= LIMITS.look_up


def test_a_web_answer_later_than_its_share_is_late_and_the_catalogs_books_stay(look, monkeypatch, lines) -> None:
    clock = _on_the_clock(monkeypatch)
    others_done = _when_the_others_are_done(monkeypatch)
    released = threading.Event()

    def hangs(what: str, detail: str) -> None:
        if (what, detail) == ("web", "garden memoir"):
            assert others_done()
            _moves_on(clock, LIMITS.web + 1)
            released.wait(20)

    world = _garden_alone(hangs)
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 8  # not the 20 s the hung request waits
    assert titles(answer["books"]) == ["Vault", "Siege"] and world.looked_up == [] and world.stored == []
    assert answer["missing"] == ["For idea 3 the web did not answer in time."]
    assert [one["idea"] for one in answer["nothing_found"]] == [3]
    (record,) = lines()
    assert record["late"] == ["web_3"] and record["failed"] == []
    assert [one["web_problem"] for one in record["ideas"]] == [None, None, "web late"]
    assert record["ideas"][2]["web_named"] == 0 and record["ideas"][0]["good"] == 1 and record["ideas"][1]["good"] == 1
    assert LIMITS.web <= record["seconds"]["web"] < LIMITS.web + 2
    assert wait_for(lambda: not _threads())


def test_a_slow_web_answer_takes_its_time_from_the_look_up(look, monkeypatch, lines) -> None:
    """An Analyst of 5 s and a web answer that used nearly all of its 15 leave the look-up 11 s of the whole's 30, not
    its 12; a source that is slower than that is late, and the search ends with the whole."""
    analyst, web = 5.0, LIMITS.web - 1.0
    clock = _on_the_clock(monkeypatch)
    others_done = _when_the_others_are_done(monkeypatch)
    released = threading.Event()
    look_up_had: list[float] = []

    def takes_its_time(what: str, detail: str) -> None:
        if what == "analyst":
            clock.ahead += analyst
        if (what, detail) == ("web", "garden memoir"):
            assert others_done()
            _moves_on(clock, web)
        if what == "sources":
            look_up_had.append(background.seconds_left_here())
            _moves_on(clock, 10.0)
            released.wait(20)

    world = _garden_alone(takes_its_time)
    started = time.monotonic()

    answer = look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 8
    left_for_the_look_up = LIMITS.whole - analyst - web
    assert left_for_the_look_up < LIMITS.look_up
    assert look_up_had and left_for_the_look_up - 0.5 < look_up_had[0] <= left_for_the_look_up
    assert titles(answer["books"]) == ["Vault", "Siege"] and world.stored == []
    assert answer["missing"] == [
        "For idea 3 the web named books that could not be looked up in time. They are left out."
    ]
    (record,) = lines()
    assert record["late"] == ["look_up_3"] and record["failed"] == []
    assert record["ideas"][2]["web_named"] == 1 and record["ideas"][2]["web_problem"] == "look_up late"
    assert web <= record["seconds"]["web"] < LIMITS.web
    assert record["seconds"]["look_up"] <= left_for_the_look_up + 0.5
    assert LIMITS.whole - 0.5 < record["seconds"]["whole"] < LIMITS.whole + 1
    assert wait_for(lambda: not _threads())


@pytest.mark.parametrize("provider", ["gemini", "claude"])
def test_the_webs_share_is_one_number_for_every_provider(look, provider) -> None:
    """The owner's direction of 31 Dec 2026 (#190, ADR-147): one cap for every provider. An answer that is ready earlier
    is used at once, so a higher cap costs a quicker provider nothing in the ordinary case."""
    assert {one.name: one.type for one in fields(Limits)}["web"] == "float"
    world = _world()
    with look.turn(world, provider=provider):
        find_books("Their next book.")

    asked = world.requests_to("Explorer")
    assert len(asked) == 3
    assert all(LIMITS.web - 1 < one.timeout_seconds <= LIMITS.web == 15.0 for one in asked)


def test_the_evals_turn_outlasts_the_searches_of_a_turn() -> None:
    """A turn cut off by the eval would be measured as a failure of the search, not of its time."""
    configs = Path(__file__).parents[2] / "evals" / "configs"
    timeouts = {path.name: tomllib.loads(path.read_text())["turn_timeout_seconds"] for path in configs.glob("*.toml")}
    longest_searches = LIMITS.turn + MAX_CALLS * LIMITS.critic
    assert timeouts and all(seconds > longest_searches for seconds in timeouts.values()), timeouts


def test_no_part_runs_past_the_whole_however_long_its_own_share(look) -> None:
    released = threading.Event()
    world = _world(before=lambda what, _detail: released.wait(20) if what == "web" else None)
    look.limits(whole=0.5, worth_asking=0.1)
    started = time.monotonic()

    look(world)
    took = time.monotonic() - started
    released.set()

    assert took < 5


def test_a_second_search_has_only_what_the_turn_has_left(look) -> None:
    world = _world(before=lambda what, _detail: time.sleep(0.1) if what == "analyst" else None)
    with look.turn(world) as state:
        find_books("One.")
        assert state.spent >= 0.1

    world = _world()
    with look.turn(world) as state:
        state.spent = LIMITS.turn
        answer = find_books("Another.")

    assert answer["books"] == [] and answer["missing"] and world.asked == [] and world.plain_searches == []


# --- the reader goes away ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("at", ["analyst", "web", "sources"])
def test_when_the_reader_leaves_nothing_new_is_started_and_nothing_is_stored(look, lines, at) -> None:
    released = threading.Event()
    waiting: list[str] = []

    def wait_there(what: str, detail: str) -> None:
        if what == at:
            waiting.append(detail)
            released.wait(20)

    world = _world(before=wait_there)
    world.web = {kind: [web_book(title), web_book(f"{title} Two")] for kind, title in NEW.items()}
    with look.turn(world):
        search = background.start(lambda: find_books("One."), "the-tool")
        # The garden is not met by our catalog: its two finds are looked up side by side (GH #414).
        assert wait_for(lambda: len(waiting) == {"analyst": 1, "web": 3, "sources": 4}[at])
        asked, steps, looked_up = len(world.asked), len(world.steps), len(world.looked_up)
    search.result(timeout=5)  # the tool's own thread is free at once, whatever it was waiting for
    released.set()

    assert wait_for(lambda: not _threads())
    assert world.stored == [] and world.queued == [] and world.plain_searches == []
    assert (len(world.asked), len(world.steps), len(world.looked_up)) == (asked, steps, looked_up)
    assert lines()[0]["reader_left"] is True
