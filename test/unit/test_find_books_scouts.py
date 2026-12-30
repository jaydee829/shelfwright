"""`find_books` with the finding scouts (GH #360 slice 3, ADR-131): whole searches over the made-up world.

How each source is asked and read is in `test_ideas_scouts.py`. Here: what their books become in the answer, what the record
says, what a slow or failing source costs, the bounds on requests, the house rule on sessions, and that off is off.
"""

from __future__ import annotations

import json
import time

import pytest

from agentic_librarian.agents.switches import (
    CYCLE_CRITIC_SETTING,
    FINDING_SCOUTS_SETTING,
    IDEAS_SETTING,
    finding_scouts_on,
)
from agentic_librarian.ideas import analyst, scouts
from agentic_librarian.ideas.answer import Brainstorm, ScoutedBrainstorm
from agentic_librarian.ideas.scouts import MAX_LOOK_UPS
from agentic_librarian.scouts.errors import SourceUnavailableError
from test.unit.find_books_harness import (
    CLOSE,
    OTHER,
    SOURCE,
    STRETCH,
    THREE,
    FindBooks,
    Says,
    World,
    garden,
    hc_doc,
    hc_new,
    log_lines,
    ol_doc,
    titles,
    told_books,
    vault,
    web_book,
)
from test.unit.ideas_harness import Library, brainstorm


@pytest.fixture
def look(monkeypatch) -> FindBooks:
    monkeypatch.setenv(IDEAS_SETTING, "on")
    monkeypatch.setenv(FINDING_SCOUTS_SETTING, "on")
    return FindBooks(monkeypatch)


@pytest.fixture
def lines(capsys):
    return log_lines(capsys)


def _world(**more) -> World:
    """One book of ours for the first idea and one for the stretch; the web has a book for the first idea, Hardcover one
    for the second, Open Library one for the stretch."""
    return World(
        Library([vault("Best", best=True), garden()]),
        more.pop("brainstorm", THREE),
        web=more.pop("web", {"heist novel": [web_book("Web Heist")]}),
        hardcover=more.pop("hardcover", {"siege": [hc_doc("Hard Siege")]}),
        open_library=more.pop("open_library", {"memoir": [ol_doc("Open Garden")]}),
        sources=more.pop("sources", {"Web Heist": SOURCE, "Hard Siege": SOURCE, "Open Garden": SOURCE}),
        **more,
    )


def _all(answer: dict) -> list[dict]:
    return [*answer["books"], *answer.get("in_reserve", [])]


# --- the switch -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("ideas", "setting", "on"), [(None, "on", False), ("on", "", False), ("on", " ON ", True)])
def test_the_scouts_are_asked_only_with_the_ideas_and_the_word_on(monkeypatch, ideas, setting, on) -> None:
    if ideas:
        monkeypatch.setenv(IDEAS_SETTING, ideas)
    monkeypatch.setenv(FINDING_SCOUTS_SETTING, setting)

    assert FINDING_SCOUTS_SETTING == "CHAT_FINDING_SCOUTS" and finding_scouts_on() is on


@pytest.mark.parametrize("critic", [None, "on"])
def test_off_the_search_is_what_it_was(look, lines, monkeypatch, critic) -> None:
    """No source is asked, the Analyst is asked as before, and neither the answer nor the record has a word of them."""
    monkeypatch.delenv(FINDING_SCOUTS_SETTING)
    if critic:
        monkeypatch.setenv(CYCLE_CRITIC_SETTING, critic)
    world = _world(critic=Says())
    world.before = lambda what, _detail: (
        pytest.fail(f"{what} was asked") if what in ("hardcover", "open_library") else None
    )

    answer = look(world)

    assert world.scouts_asked == []
    (request,) = world.requests_to("Analyst")
    assert request.answer is Brainstorm and "search_words" not in request.instructions
    assert request.instructions == analyst.instructions(world.library.names())
    assert titles(_all(answer)) == ["Best", "Garden", "Web Heist"]
    assert {book["from"] for book in _all(answer)} == {"our catalog", "the web"}
    if not critic:
        assert answer["not_checked"].startswith("Nobody has checked the books from the web")
    (line,) = lines()
    assert not {"scouts", "hardcover"} & set(line) and "from_outside" not in line["books"]
    for idea in line["ideas"]:
        assert not {"scouts", "words", "merged", "kept_from", "not_looked_up"} & set(idea)
        assert all("from" not in each for each in idea["look_ups"])
    assert not [part for part in (*line["late"], *line["failed"]) if part.startswith(("hardcover", "open_library"))]


# --- what they find ------------------------------------------------------------------------------------------------------------


def test_the_books_of_each_source_reach_the_answer_with_where_they_came_from(look, lines) -> None:
    world = _world()

    answer = look(world)

    found = {book["title"]: book for book in _all(answer)}
    assert found["Hard Siege"]["from"] == "Hardcover" and found["Hard Siege"]["pages_say"] == "Hardcover's blurb."
    assert found["Open Garden"]["from"] == "Open Library" and found["Open Garden"]["pages_say"] == "Survival"
    assert found["Web Heist"]["from"] == "the web"
    # The owner's order holds: the close idea's best of ours first, the stretch's outside find first.
    assert titles(answer["books"]) == ["Best", "Open Garden", "Hard Siege"]
    assert answer["not_checked"].startswith("Nobody has checked the books found outside our catalog")
    assert sorted(world.scouts_asked) == sorted(
        [("hardcover", "heist"), ("hardcover", "siege"), ("hardcover", "garden memoir")]
        + [("open_library", "heist"), ("open_library", "siege"), ("open_library", "memoir")]
    )


def test_the_record_says_who_was_asked_what_each_named_and_how_long_it_took(look, lines) -> None:
    look(_world())

    (line,) = lines()
    second = line["ideas"][1]
    assert second["words"] == "rules" and second["merged"] == 1 and second["kept_from"] == ["hardcover"]
    assert second["scouts"]["hardcover"]["named"] == 1 and second["scouts"]["hardcover"]["asked"] is True
    assert second["scouts"]["open_library"]["named"] == 0 and second["scouts"]["web"]["named"] == 0
    assert all(
        isinstance(second["scouts"][source]["seconds"], float) for source in ("web", "hardcover", "open_library")
    )
    assert second["look_ups"][0]["from"] == ["hardcover"]
    assert line["scouts"]["hardcover"] == {"asked": 3, "named": 1, "kept": 1, "seconds": pytest.approx(0, abs=1)}
    assert line["scouts"]["open_library"]["kept"] == 1 and line["scouts"]["web"]["kept"] == 1
    assert line["books"]["from_outside"] == {"web": 1, "hardcover": 1, "open_library": 1}


def test_the_same_book_from_the_web_and_hardcover_is_one_book_looked_up_once(look, lines) -> None:
    world = _world(hardcover={"heist": [hc_doc("Web Heist", author="Wil Webb", says="")]})

    answer = look(world)

    heists = [book for book in _all(answer) if book["title"].startswith("Web Heist")]
    assert len(heists) == 1 and heists[0]["from"] == "the web and Hardcover"
    assert world.looked_up.count("Web Heist") == 1 and heists[0]["pages_say"] == "The pages praise it."
    assert lines()[0]["ideas"][0]["named_by_two"] == 1


def test_the_analysts_own_words_are_what_the_sources_are_asked_by(look, lines) -> None:
    worded = ScoutedBrainstorm.model_validate(
        {
            **THREE.model_dump(),
            "ideas": [
                {**CLOSE.model_dump(), "search_words": ["caper / con artist"]},
                OTHER.model_dump(),
                {**STRETCH.model_dump(), "search_words": []},
            ],
        }
    )
    world = _world(brainstorm=worded, hardcover={"caper": [hc_doc("Caper")]}, sources={"Caper": SOURCE})

    answer = look(world)

    assert ("hardcover", "caper") in world.scouts_asked and ("hardcover", "heist") not in world.scouts_asked
    assert "Caper" in titles(_all(answer))
    assert [idea["words"] for idea in lines()[0]["ideas"]] == ["analyst", "rules", "rules"]
    assert world.requests_to("Analyst")[0].answer is ScoutedBrainstorm


def test_a_new_book_that_no_source_gave_a_genre_is_offered_for_its_blurb_to_be_read(look) -> None:
    world = _world(sources={"Hard Siege": {"original_publication_year": 2026}, "Web Heist": SOURCE})

    answer = look(world)

    (siege,) = [book for book in _all(answer) if book["title"] == "Hard Siege"]
    assert "genres" not in siege and siege["pages_say"] == "Hardcover's blurb."


def test_with_the_critic_its_facts_say_whose_words_they_are(look, monkeypatch) -> None:
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")
    world = _world(critic=Says())

    look(world)

    (request,) = world.requests_to("Critic")
    assert "Hardcover's description says: Hardcover's blurb." in request.text
    assert "Open Library's subjects are: Survival" in request.text and "The web's pages say:" in request.text
    assert {"Hard Siege", "Open Garden", "Web Heist"} <= set(told_books(request.text))


# --- new releases ------------------------------------------------------------------------------------------------------------


def test_for_new_releases_hardcover_is_asked_once_for_the_search_and_open_library_not_at_all(look, lines) -> None:
    world = _world(
        brainstorm=brainstorm(CLOSE, OTHER, STRETCH, recent=True),
        web={},
        new_releases=[
            hc_new("New Garden Days", says="A memoir of a year in the garden."),
            hc_new("Fresh Heist", says="A daring heist in the city."),
            hc_new("Quiet Thing"),
        ],
        sources=dict.fromkeys(("New Garden Days", "Fresh Heist", "Quiet Thing"), SOURCE),
    )

    answer = look(world)

    assert world.scouts_asked == [("hardcover", "new releases")]
    (line,) = lines()
    assert line["ideas"][0]["kept_from"] == ["hardcover"]
    first = {book["idea"]: book["title"] for book in _all(answer) if book["from"] == "Hardcover"}
    assert first[1] == "Fresh Heist" and first[3] == "New Garden Days"
    assert all(idea["scouts"]["open_library"] == {"asked": False, "why": "new_releases"} for idea in line["ideas"])


def test_a_new_release_of_another_kind_is_never_looked_up_for_an_idea_and_the_librarian_hears_so(look, lines) -> None:
    """The reviewer's scene: the most-saved new books are all romances; the idea is science fiction."""
    scifi = ScoutedBrainstorm.model_validate(
        {
            **THREE.model_dump(),
            "recent": True,
            "ideas": [
                {
                    **CLOSE.model_dump(),
                    "kind": "science fiction novel",
                    "search_words": ["science fiction / sci-fi", "alien"],
                },
                OTHER.model_dump(),
                STRETCH.model_dump(),
            ],
        }
    )
    world = _world(
        brainstorm=scifi,
        web={"science fiction novel": [web_book("Real SF")]},
        new_releases=[hc_new(f"Love {n}", says="A romance.", genres=("Romance",)) for n in range(25)],
        sources={"Real SF": SOURCE},
    )

    answer = look(world)

    first = lines()[0]["ideas"][0]
    assert [each["from"] for each in first["look_ups"]] == [["web"]] and first["kept_from"] == ["web"]
    assert first["scouts"]["hardcover"] == {
        "asked": True,
        "named": 0,
        "seconds": pytest.approx(0, abs=1),
        "why": "none_matched",
    }
    assert not [title for title in world.looked_up if title.startswith("Love")]
    assert "For ideas 1, 2, 3 Hardcover had no new release of their kind." in answer["missing"]


# --- what goes wrong costs only its own finds --------------------------------------------------------------------------------


def test_a_failing_or_slow_source_costs_its_own_finds_is_recorded_and_told(look, lines) -> None:
    look.limits(scouts=0.3)
    world = _world(hardcover={"siege": SourceUnavailableError("Hardcover: HTTP 429")})
    world.before = lambda what, word: time.sleep(1.0) if (what, word) == ("open_library", "memoir") else None

    answer = look(world)

    assert titles(_all(answer)) == ["Best", "Garden", "Web Heist"]
    (line,) = lines()
    assert "hardcover_2" in line["failed"] and "open_library_3" in line["late"]
    assert line["ideas"][1]["scouts"]["hardcover"] == {"asked": True, "problem": "failed"}
    assert line["ideas"][2]["scouts"]["open_library"] == {"asked": True, "problem": "late"}
    assert line["scouts"]["hardcover"]["failed"] == 1 and line["scouts"]["open_library"]["late"] == 1
    assert "For idea 2 Hardcover did not answer this time: what it holds is not among these books." in answer["missing"]
    assert (
        "For idea 3 Open Library did not answer in time: what it holds is not among these books." in answer["missing"]
    )


def test_a_source_that_answers_after_its_time_is_late_even_when_the_web_is_slower(look, lines) -> None:
    """Its finds do not count: a source's limit does not grow with the web's."""
    look.limits(scouts=0.3)
    world = _world()
    slow = {("hardcover", "siege"): 0.8, ("web", "siege story"): 1.5}
    world.before = lambda what, word: time.sleep(slow.get((what, word), 0))

    answer = look(world)

    (line,) = lines()
    assert line["ideas"][1]["scouts"]["hardcover"] == {"asked": True, "problem": "late"}
    assert "hardcover_2" in line["late"] and "Hard Siege" not in titles(_all(answer))


def test_an_answer_in_time_is_never_taken_for_late_whatever_the_order_of_the_threads(look, lines, monkeypatch) -> None:
    """The moment an answer came is part of the answer itself, not of a callback that may run after the waiter woke."""
    from concurrent.futures import Future

    def late_callbacks(self, callback):  # a callback that would run long after the result is there
        pass

    monkeypatch.setattr(Future, "add_done_callback", late_callbacks)
    world = _world()

    look(world)

    assert lines()[0]["ideas"][1]["scouts"]["hardcover"]["named"] == 1


def test_a_source_asked_by_a_thread_that_is_still_running_counts_as_late() -> None:
    """The record is read while a late thread may still be writing: what it has not written yet is late."""
    from agentic_librarian.ideas.cycle import _OnTheWeb

    one = _OnTheWeb(sent=("hardcover", "open_library"))
    one.scouts["hardcover"] = {"asked": True, "named": 2, "seconds": 0.4}

    assert one.scouts_so_far() == {
        "hardcover": {"asked": True, "named": 2, "seconds": 0.4},
        "open_library": {"asked": True, "problem": "late"},
    }


def test_when_the_web_is_late_the_sources_books_still_come_and_the_lateness_is_recorded(look, lines) -> None:
    look.limits(web=0.5)
    world = _world(hardcover={"heist": [hc_doc("Hard Heist")]}, sources={"Hard Heist": SOURCE, **_world().sources})
    world.before = lambda what, kind: time.sleep(2.0) if (what, kind) == ("web", "heist novel") else None

    answer = look(world)

    (line,) = lines()
    assert line["ideas"][0]["scouts"]["web"] == {
        "asked": True,
        "named": 0,
        "seconds": pytest.approx(0.5, abs=0.4),
        "problem": "late",
    }
    assert "web_1" in line["late"] and line["ideas"][0]["kept_from"] == ["hardcover"]
    assert "Hard Heist" in titles(_all(answer)) and "Web Heist" not in titles(_all(answer))
    assert "For idea 1 the web did not answer in time: what it holds is not among these books." in answer["missing"]


def test_when_the_web_fails_the_sources_books_are_looked_up_all_the_same(look, lines) -> None:
    from agentic_librarian.agents.helpers import HelperAnswer

    world = _world(
        web={"heist novel": HelperAnswer(problem="failed", detail="boom")},
        hardcover={"heist": [hc_doc("Hard Heist")]},
        sources={"Hard Heist": SOURCE},
    )

    answer = look(world)

    assert "Hard Heist" in titles(_all(answer))
    (line,) = lines()
    assert "web_1" in line["failed"] and line["ideas"][0]["scouts"]["web"]["problem"] == "failed"
    assert "For idea 1 the web did not answer this time: what it holds is not among these books." in answer["missing"]


def test_a_source_that_is_not_asked_is_told_as_such(look, lines, monkeypatch) -> None:
    monkeypatch.setattr(scouts._Minute, "take", lambda self: False)
    world = _world()

    answer = look(world)

    assert not [asked for asked in world.scouts_asked if asked[0] == "hardcover"]
    assert (
        "For ideas 1, 2, 3 Hardcover was not asked this time: what it holds is not among these books."
        in answer["missing"]
    )
    assert lines()[0]["scouts"]["hardcover"]["not_asked"] == 3


# --- the bounds and the house rules -------------------------------------------------------------------------------------------


def test_requests_are_bounded_one_per_source_and_idea_and_three_look_ups_an_idea(look, lines) -> None:
    many = [f"Nowhere {n}" for n in range(3)]
    world = _world(
        web={"heist novel": [web_book(f"Web {title}") for title in many]},
        hardcover={"heist": [hc_doc(f"Hard {title}") for title in many]},
        open_library={"heist": [ol_doc(f"Open {title}") for title in many]},
        sources={},
    )

    look(world)

    per_source = {source: sum(asked[0] == source for asked in world.scouts_asked) for source in scouts.NAMES}
    assert per_source == {"web": 0, "hardcover": 3, "open_library": 3}
    first = lines()[0]["ideas"][0]
    assert first["looked_up"] == MAX_LOOK_UPS and first["not_looked_up"] == 9 - MAX_LOOK_UPS
    # The sources take turns: one of each is tried before a second of any.
    assert sorted(each["from"][0] for each in first["look_ups"]) == ["hardcover", "open_library", "web"]


def test_the_record_counts_hardcovers_requests_by_scouts_and_by_look_ups_with_the_refused(look, lines) -> None:
    """The measure of the shared limit: what the search sent, and how much of it came back as a 429."""
    from agentic_librarian.core import request_tally

    world = _world()
    looked_up = world.scout

    def scout_with_hardcover(*args, **kwargs):
        request_tally.sent("refused")  # the look-up's Hardcover request, refused
        return looked_up(*args, **kwargs)

    world.scout = scout_with_hardcover

    look(world)

    assert lines()[0]["hardcover"] == {
        "scouts": {"sent": 3, "refused": 0, "failed": 0},
        "look_ups": {"sent": 3, "refused": 3, "failed": 0},
    }


def test_nobody_holds_a_session_while_a_source_is_asked(look) -> None:
    world = _world()

    look(world)

    # The Analyst, the web three times, Hardcover and Open Library three times each, the look-ups of three finds.
    assert world.open_while_asking == [0] * 13


def test_the_log_holds_no_word_of_the_books_the_words_or_the_reader(look, lines) -> None:
    worded = ScoutedBrainstorm.model_validate(
        {
            **THREE.model_dump(),
            "ideas": [
                {**CLOSE.model_dump(), "search_words": ["secret word"]},
                OTHER.model_dump(),
                STRETCH.model_dump(),
            ],
        }
    )
    look(_world(brainstorm=worded), "A secret.", message="My secret.")

    text = json.dumps(lines()[0])
    for private in ("secret", "Hard Siege", "Open Garden", "Hardcover's blurb", "Survival"):
        assert private not in text, private


def test_a_second_find_counts_for_the_sources_that_named_it(look, lines) -> None:
    """GH #414: the siege is not met by our catalog and keeps two of Hardcover's; both count for Hardcover."""
    world = _world(
        web={},  # the heist has a book of ours: three places for the siege's two and the garden's one
        hardcover={"siege": [hc_doc("Hard Siege"), hc_doc("Hard Siege Two")]},
        sources={"Hard Siege": SOURCE, "Hard Siege Two": SOURCE, "Open Garden": SOURCE},
    )

    look(world)

    (line,) = lines()
    siege = line["ideas"][1]
    assert (siege["kept_from"], siege["also_kept_from"]) == (["hardcover"], [["hardcover"]])
    assert line["scouts"]["hardcover"]["kept"] == 2
