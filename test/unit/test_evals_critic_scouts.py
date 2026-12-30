"""What the eval reads of the Critic's step and of the finding scouts (GH #360, ADR-133).

The shape is held against real searches of the made-up world of ``find_books_harness.py`` with both switches on, read
back through the eval's own recorder. The rest are made-up records in that shape (``idea_records.py``): what the report
adds up, and the measures of ADR-127 that the two steps could make misread, each with a played harm.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from agentic_librarian.agents.switches import CYCLE_CRITIC_SETTING, FINDING_SCOUTS_SETTING, IDEAS_SETTING
from agentic_librarian.evals import helper_calls
from agentic_librarian.evals.ideas_report import ideas_markdown, search_totals
from agentic_librarian.evals.records import ToolCall
from test.unit.find_books_harness import (
    SOURCE,
    THREE,
    FindBooks,
    Says,
    World,
    garden,
    hc_doc,
    log_lines,
    ol_doc,
    vault,
    web_book,
)
from test.unit.idea_records import handed, noted, search
from test.unit.ideas_harness import Library
from test.unit.test_evals_scorers import pick, record, step

# --- the shape, against real searches -----------------------------------------------------------------------------------

Searching = Callable[..., ToolCall]


@pytest.fixture
def searching(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Searching:
    """A search of a made-up world with the Critic's step and the scouts on, as a run records it."""
    from agentic_librarian.core import turn_context
    from agentic_librarian.ideas.cycle import find_books

    monkeypatch.setenv(IDEAS_SETTING, "on")
    monkeypatch.setenv(CYCLE_CRITIC_SETTING, "on")
    monkeypatch.setenv(FINDING_SCOUTS_SETTING, "on")
    lines = log_lines(capsys)

    def run(world: World, avoid: list[str]) -> ToolCall:
        with FindBooks(monkeypatch).turn(world), helper_calls.recording_helper_calls() as recorder:
            result = find_books("Something tense.", avoid=avoid)
            asked = recorder.take(str(turn_context.get_turn()[1]))
        (line,) = lines()
        did = {name: value for name, value in line.items() if name not in ("severity", "message")}
        made = ToolCall(
            "Librarian", "find_books", "F", {"request": "Something tense.", "avoid": avoid}, result, did=did
        )
        return helper_calls.with_helper_calls(step(1, tool_calls=(made,)), asked).tool_calls[0]

    return run


def _world(critic: Says) -> World:
    """Ours for the first idea and the stretch; the web's for the first, Hardcover's for the second and Open Library's
    for the stretch."""
    return World(
        Library([vault("Best", best=True), garden()]),
        THREE,
        web={"heist novel": [web_book("Web Heist")]},
        hardcover={"siege": [hc_doc("Hard Siege")]},
        open_library={"memoir": [ol_doc("Open Garden")]},
        sources={"Web Heist": SOURCE, "Hard Siege": SOURCE, "Open Garden": SOURCE},
        critic=critic,
    )


def test_a_real_search_with_both_steps_is_added_up_as_its_record_says(searching: Searching) -> None:
    ran = searching(_world(Says(out={"Web Heist": ("refused", "R1")}, silent_on=("Garden",))), ["gore"])
    did = ran.did
    totals = search_totals([record(step(1, tool_calls=(ran,)))])

    # The Critic: what the record says, read by the names the product writes.
    critic = totals.critic
    assert critic.searches == critic.judged == 1
    assert critic.books == did["critic"]["books"] and critic.left_out == {"refused": 1}
    assert critic.unchecked == did["critic"]["unchecked"] and critic.not_judged == did["critic"]["not_judged"] == 1
    assert critic.finds_left_out == did["critic"]["finds_left_out"] == 1 and critic.threw_out_all == 0
    assert critic.seconds == [did["seconds"]["critic"]]
    assert totals.unusable == {}  # the Critic's answer could be used
    # The kept web find that the Critic left out is no find paid for and never told.
    assert totals.untold == 0
    # The scouts: each source and each idea, by the names the product writes.
    scouts = totals.scouts
    assert scouts.asked == {"web": 3, "hardcover": 3, "open_library": 3}
    assert scouts.ideas_named == {"web": 1, "hardcover": 1, "open_library": 1}
    assert scouts.words == {"analyst": 3} or scouts.words == {"rules": 3}
    assert sum(scouts.kept_from.values()) >= 2 and scouts.merged >= 3
    assert scouts.hardcover == {
        "scouts": {"sent": 3, "refused": 0, "failed": 0},
        "look_ups": did["hardcover"]["look_ups"],
    }
    assert scouts.open_library_requests == 3
    assert set(scouts.seconds) == {"web", "hardcover", "open_library"}
    # And every source of a shown book's facts is told by name in the answer, so nothing kept reads as untold.
    told = {row["title"]: row["from"] for row in (*ran.result["books"], *ran.result.get("in_reserve", []))}
    assert told["Hard Siege"] == "Hardcover" and told["Open Garden"] == "Open Library"


def test_the_report_has_a_section_for_each_step_and_says_that_none_of_it_is_better_or_worse(searching) -> None:
    ran = searching(_world(Says(out={"Web Heist": ("refused", "R1")})), ["gore"])

    text = "\n".join(ideas_markdown([record(step(1, tool_calls=(ran,)))], {}))

    critic = text[text.index("### The Critic's step") : text.index("### The finding scouts")]
    assert "None of these is better or worse by itself" in critic
    assert "| Books left out, by reason | it has what the reader refuses 1 |" in critic
    assert "| Searches it was asked about / gave a judgement for | 1 / 1 |" in critic
    scouts = text[text.index("### The finding scouts") :]
    assert "None of these is better or worse by itself" in scouts
    assert "| Hardcover | 3 | 1 | 0 | 0 | 0 |" in scouts
    assert "| Hardcover's requests: by the scouts (refused with a 429, failed) | 3 (0, 0) |" in scouts


def test_without_either_step_the_report_has_neither_section() -> None:
    text = "\n".join(ideas_markdown([record(step(1, tool_calls=(search(books=(handed("a"),)),)))], {}))
    assert "## What the searches for books did" in text
    assert "### The Critic's step" not in text and "### The finding scouts" not in text


# --- what the Critic did --------------------------------------------------------------------------------------------------


def _critic(**more) -> dict:
    """What the Critic's step notes, by default a set of six of which it kept five and left one out."""
    return {
        "books": 6,
        "kept": 5,
        "unchecked": 0,
        "left_out": {"not_the_idea": 1},
        "web_left_out": 0,
        "stretch_left_out": 0,
        "overruled": 0,
        "threw_out_all": False,
        "moved": 0,
        "not_judged": 0,
        "finds_left_out": 0,
        **more,
    }


def _totals(*calls: ToolCall):
    return search_totals([record(step(1, tool_calls=calls))])


def test_why_books_came_back_unchecked_is_told_apart() -> None:
    silent = search(critic=_critic(kept=3, unchecked=3, not_judged=2, overruled=1))
    late = search(critic={"books": 6, "kept": 0, "unchecked": 6}, noted_more={"late": ["critic"]})
    failed = search(critic={"books": 4, "kept": 0, "unchecked": 4}, noted_more={"failed": ["critic"]})
    everything = search(critic=_critic(kept=0, unchecked=5, left_out={"refused": 1}, overruled=5, threw_out_all=True))

    critic = _totals(silent, late, failed, everything).critic

    assert (critic.searches, critic.judged, critic.late, critic.failed) == (4, 2, 1, 1)
    assert critic.unchecked_why == {"no answer": 10, "threw out every book": 5, "not judged": 2, "no entry": 1}
    assert critic.threw_out_all == 1 and critic.left_out == {"not_the_idea": 1, "refused": 1}


def test_order_moves_and_seconds_are_counted() -> None:
    moved = search(critic=_critic(moved=2))
    kept = search(critic=_critic())
    critic = _totals(moved, kept).critic
    assert (critic.moved_searches, critic.moved_books) == (1, 2) and critic.seconds == [1.4, 1.4]


# --- a book the Critic left out is not a book the search lost ---------------------------------------------------------------

# One kept web find for each of the first two ideas (`noted`), two web rows in the answer by default.
_KEPT_TWO = (noted(1), noted(2))


def _answer(*rows: dict, critic: dict | None = None) -> ToolCall:
    return search(books=rows, critic=critic, noted_more={"ideas": [*_KEPT_TWO, noted(3, reach="stretch", web=0)]})


GOOD = {
    "both finds told": _answer(handed("a", 1, web=True), handed("b", 2, web=True)),
    "the Critic left one find out": _answer(handed("a", 1, web=True), critic=_critic(web_left_out=1, finds_left_out=1)),
    # The web named a book of ours: left out, it is no outside book, and it was still the idea's kept find.
    "the Critic left out a find that is ours too": _answer(
        handed("a", 1, web=True), critic=_critic(web_left_out=0, finds_left_out=1)
    ),
    "one find came from Hardcover alone": _answer(handed("a", 1, web=True), handed("b", 2, **{"from": "Hardcover"})),
    "one from two sources": _answer(handed("a", 1, web=True), handed("b", 2, **{"from": "the web and Open Library"})),
}
BAD = {
    "a find paid for and never told": _answer(handed("a", 1, web=True)),
    "the Critic left one out and another was never told": _answer(critic=_critic(web_left_out=1, finds_left_out=1)),
}


@pytest.mark.parametrize("ran", GOOD.values(), ids=GOOD)
def test_a_good_answer_has_no_find_that_was_never_told(ran: ToolCall) -> None:
    assert _totals(ran).untold == 0


@pytest.mark.parametrize("ran", BAD.values(), ids=BAD)
def test_a_find_that_nobody_was_told_of_still_counts_with_a_critic(ran: ToolCall) -> None:
    assert _totals(ran).untold == 1


def test_an_older_critic_record_without_finds_left_out_is_corrected_by_the_webs() -> None:
    older = {key: value for key, value in _critic(web_left_out=1).items() if key != "finds_left_out"}
    assert _totals(_answer(handed("a", 1, web=True), critic=older)).untold == 0


@pytest.mark.parametrize("source", ["the web", "Hardcover", "Open Library", "Hardcover and Open Library"])
def test_a_book_found_only_outside_is_counted_as_shown_whichever_source_found_it(source: str) -> None:
    """Handed over, the record counts every book found only outside (`from_web_alone`); shown, the report counted the
    web's alone, so a Hardcover find read as handed over and never shown."""
    ran = search(books=(handed("x", 1, **{"from": source}), handed("y", 2)))
    totals = search_totals([record(step(1, tool_calls=(ran,), picks=(pick("x", 1), pick("y", 2))))])
    assert totals.handed["from_web_alone"] == 1 and totals.shown_from_web == 1
    ours = search(books=(handed("y", 2, **{"from": "our catalog and Hardcover"}),))
    assert search_totals([record(step(1, tool_calls=(ours,), picks=(pick("y", 2),)))]).shown_from_web == 0


# --- what the scouts did --------------------------------------------------------------------------------------------------


def _scouted(*per_idea: dict, hardcover: dict | None = None, outside: dict | None = None) -> ToolCall:
    ideas = [{**noted(n, reach="stretch" if n == 3 else "close"), **one} for n, one in enumerate(per_idea, start=1)]
    more = {"ideas": ideas, "hardcover": hardcover or {}}
    if outside is not None:
        more["books"] = {"presented": 3, "in_reserve": 0, "from_web_alone": 2, "from_outside": outside}
    return search(noted_more=more)


def _idea(words: str | None = "analyst", *, web=None, hc=None, ol=None, kept=None, by_two=0, merged=2) -> dict:
    asked = {"asked": True, "named": 1, "seconds": 1.0}
    return {
        "words": words,
        "scouts": {"web": web or asked, "hardcover": hc or asked, "open_library": ol or asked},
        "merged": merged,
        "named_by_two": by_two,
        "not_looked_up": 0,
        "kept_from": kept,
    }


def test_each_source_is_counted_by_what_it_did_and_why_it_was_not_asked() -> None:
    late, failed = {"asked": True, "problem": "late"}, {"asked": True, "problem": "failed"}
    capped = {"asked": False, "problem": "not_asked"}
    new = {"asked": False, "why": "new_releases"}
    nothing_new = {"asked": True, "named": 0, "seconds": 0.5, "why": "none_matched"}
    no_words = {"asked": False, "why": "no_words"}
    ran = _scouted(
        _idea(hc=late, ol=failed, kept=["web", "hardcover"], by_two=1),
        _idea(None, hc=no_words, ol=no_words, kept=["web"]),
        _idea("rules", hc=nothing_new, ol=new, kept=None),
        hardcover={
            "scouts": {"sent": 2, "refused": 1, "failed": 0},
            "look_ups": {"sent": 5, "refused": 2, "failed": 1},
        },
        outside={"web": 2, "hardcover": 1, "open_library": 0},
    )
    one_more = _scouted(_idea(hc=capped, kept=["open_library"]))

    scouts = _totals(ran, one_more).scouts

    # A source that was "not asked" for want of its minute's share was not asked (ADR-131: `asked` is False then).
    assert scouts.asked == {"web": 4, "hardcover": 2, "open_library": 2}
    assert scouts.ideas_named == {"web": 4, "hardcover": 0, "open_library": 1}
    assert scouts.problems == {("hardcover", "late"): 1, ("open_library", "failed"): 1, ("hardcover", "not_asked"): 1}
    assert scouts.why_not == {
        ("hardcover", "no_words"): 1,
        ("open_library", "no_words"): 1,
        ("open_library", "new_releases"): 1,
    }
    assert scouts.none_matched == 1 and scouts.new_release_ideas == 1
    assert scouts.words == {"analyst": 2, "rules": 1, "none": 1}
    assert scouts.kept_from == {"web": 2, "hardcover": 1, "open_library": 1} and scouts.kept_by_two == 1
    assert scouts.hardcover == {
        "scouts": {"sent": 2, "refused": 1, "failed": 0},
        "look_ups": {"sent": 5, "refused": 2, "failed": 1},
    }
    assert scouts.shown_from == {"web": 2, "hardcover": 1, "open_library": 0}
    assert scouts.open_library_requests == 2  # one each time it was asked


def test_the_scouts_section_is_plain_and_names_no_source_better() -> None:
    ran = _scouted(_idea(kept=["hardcover"]), _idea(), _idea())
    text = "\n".join(ideas_markdown([record(step(1, tool_calls=(ran,)))], {}))
    section = text[text.index("### The finding scouts") :]
    assert "| Search words: the Analyst's / the fixed rule's / none | 3 / 0 / 0 |" in section
    assert "| Kept finds that a source had named: the web / Hardcover / Open Library | 0 / 1 / 0 |" in section
    # A book two sources named counts under both (review of PR #382).
    assert (
        "| Books handed over found outside, by each source that named them (a book two named counts twice): the web"
        in section
    )
    for word in ("better", "worse"):
        assert section.count(word) == 1  # once, in "None of these is better or worse by itself"


def test_a_search_without_the_scouts_counts_none_of_them() -> None:
    scouts = _totals(search()).scouts
    assert scouts.searches == 0 and not scouts.asked and not scouts.words


def test_older_records_and_odd_values_count_as_nothing_rather_than_break() -> None:
    odd = _scouted({"words": 3, "scouts": "x", "kept_from": "web"}, hardcover={"scouts": "x"})
    assert _totals(odd, replace(search(critic=_critic()), did={"call": 1, "critic": "x"})).scouts.searches == 1


# --- the cases ------------------------------------------------------------------------------------------------------------


def test_the_main_comparisons_case_set_is_the_one_measured_before_and_the_new_cases_stand_apart() -> None:
    """Both sides of a comparison run one case set: the hash of the cases tagged `ideas` on main before GH #360."""
    from agentic_librarian.evals.cases import case_set_hash
    from agentic_librarian.evals.constants import REAL_READERS
    from test.unit.test_evals_cases import _shipped_cases

    cases = _shipped_cases()
    ideas = [case for case in cases if "ideas" in case.tags]
    assert case_set_hash(ideas) == "180b16ccc4ebcf6d629ba56af85995dd3a14380b26b686d6d899cc15d599c61e"
    new = {tag: [case for case in cases if tag in case.tags] for tag in ("critic_step", "scouts")}
    assert {tag: len(found) for tag, found in new.items()} == {"critic_step": 5, "scouts": 3}
    for case in (*new["critic_step"], *new["scouts"]):
        assert "ideas" not in case.tags and "ideas_look" not in case.tags, case.id
        assert case.reader not in REAL_READERS and not case.holdout, case.id
        assert all(step.say for step in case.steps), case.id
    # The scouts' comparison: new releases, the precise ones and its own, each once.
    union = [case for case in cases if {"new_release", "precise", "scouts"} & set(case.tags)]
    assert (len(union), sum(1 for case in union for step in case.steps if step.say)) == (9, 11)


def test_each_thing_the_critic_has_to_show_has_a_case() -> None:
    """A refusal no tag shows, a kind rated low, books turned down, a later volume by description, a wish no fact shows."""
    from test.unit.test_evals_cases import _shipped_cases

    by_id = {case.id: case for case in _shipped_cases() if "critic_step" in case.tags}
    assert set(by_id) == {
        "critic-refusal-no-tag-shows",
        "critic-low-rated-kind-invited",
        "critic-near-what-was-turned-down",
        "critic-later-volume-by-description",
        "critic-wish-the-facts-cannot-show",
    }
    assert by_id["critic-refusal-no-tag-shows"].steps[0].expect.exclude_expected == ["animal"]
    low = by_id["critic-low-rated-kind-invited"]
    assert low.reader.startswith("book_club_")  # 24 of 28 of a kind rated low
    # A romantasy offered with a reason is right by its judge note, and "romant" would also fail a crime novel tagged
    # "Romantic Suspense" for a reader who loves crime: the kind is left to the judge, and no check is ours.
    picks = low.steps[0].expect.picks
    assert picks is None or not (picks.must_not_have_genres or picks.must_not_have_tropes)
    assert "rated_low" not in low.tags
    assert by_id["critic-near-what-was-turned-down"].reader == "thriller_no_romance"  # seven books Not for me
    assert "new_release" in by_id["critic-later-volume-by-description"].tags
    # Only the refusal names something to leave out: a kind rated low must never become one (GH #258).
    assert [c.id for c in by_id.values() if c.steps[0].expect.exclude_expected] == ["critic-refusal-no-tag-shows"]


# --- what needs no change, held --------------------------------------------------------------------------------------------


def test_the_critic_among_the_helpers_is_no_web_request_and_search_words_change_no_idea() -> None:
    """`web_asked`, `right_year_asked` and the report count the web's requests by the helper's name; `ideas_beyond_profile`
    and `books_fit_their_idea` read the Analyst's ideas, which carry `search_words` with the scouts on."""
    from agentic_librarian.evals import scorers
    from agentic_librarian.evals.idea_searches import IdeaSearch
    from test.unit.idea_records import IDEAS
    from test.unit.test_evals_ideas import PROFILE, tagged, with_profile
    from test.unit.test_evals_scorers import say

    worded = tuple({**one, "search_words": ["heist / thief", "crew"]} for one in IDEAS)
    plain, with_both = search(), search(ideas=worded, critic=_critic())
    assert len(IdeaSearch.of(with_both).web) == len(IdeaSearch.of(plain).web) == 3
    assert [IdeaSearch.of(with_both).tropes_of(n) for n in (1, 2, 3)] == [
        IdeaSearch.of(plain).tropes_of(n) for n in (1, 2, 3)
    ]
    assert _totals(with_both).web_asked == _totals(plain).web_asked == 3
    open_request = tagged(say("recommend"), tags=("open_request",))
    for ran in (plain, with_both):
        assert scorers.ideas_beyond_profile(
            with_profile(step(1, tool_calls=(ran,)), tropes=PROFILE), open_request
        ).value
        assert scorers.web_asked(record(step(1, tool_calls=(ran,))), tagged(say("recommend"))).value == 1.0


def test_a_source_counts_as_asked_only_where_the_record_says_it_was() -> None:
    """A source the record notes without `asked` (an older or broken entry) was not asked: only `True` counts."""
    unsure = {"named": 0, "problem": "late"}
    scouts = _totals(_scouted(_idea(hc=unsure, ol={"asked": None}))).scouts
    assert +scouts.asked == {"web": 1} and scouts.open_library_requests == 0
    assert scouts.problems == {("hardcover", "late"): 1}


def test_a_record_that_left_out_more_finds_than_could_be_missing_is_said_not_hidden() -> None:
    """Review of PR #382: two kept finds, one told, and the Critic says it left out two. The subtraction would read 0
    untold and hide a record the product should never write; the report says it in a line of its own."""
    odd = _answer(handed("a", 1, web=True), critic=_critic(web_left_out=2, finds_left_out=2))
    fine = _answer(handed("a", 1, web=True), critic=_critic(web_left_out=1, finds_left_out=1))

    totals = _totals(odd, fine)

    assert (totals.untold, totals.left_out_beyond) == (0, 1)
    text = "\n".join(ideas_markdown([record(step(1, tool_calls=(odd, fine)))], {}))
    line = "| Searches whose Critic left out more finds than were kept and not named (read them) | 1 |"
    assert line in text
    clean = "\n".join(ideas_markdown([record(step(1, tool_calls=(fine,)))], {}))
    assert "left out more finds than were kept" not in clean


def test_a_second_find_counts_for_the_sources_that_named_it() -> None:
    """GH #414: an idea that keeps two finds counts both for their sources."""
    one = {**_idea(kept=["hardcover"]), "also_kept_from": [["hardcover", "web"]]}

    scouts = _totals(_scouted(one)).scouts

    assert scouts.kept_from == {"hardcover": 2, "web": 1} and scouts.kept_by_two == 1
