"""What the comparison of CHAT_IDEAS can and cannot show, before it is paid for (GH #347, ADR-127).

The comparison's own code runs over the shipped cases tagged ``ideas``. The answers are invented: a base that behaves as
the recorded runs of December did (docs/superpowers/specs/2026-12-28-agent-jobs-design.md, section 1), a candidate that does what
the design wants, and candidates with one harm each. Every harm has to be said by a row, or by a level that ADR-127
says to read. The comparison of the reader profile was paid for before anybody had looked (ADR-108).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import cache

import pytest

from agentic_librarian.evals.cases import Case, Step
from agentic_librarian.evals.compare import Comparison, compare_repeats, comparison_markdown
from agentic_librarian.evals.config import load_prices
from agentic_librarian.evals.constants import DEFAULT_PRICES, REAL_READERS
from agentic_librarian.evals.records import CaseRecord, ModelCall, Pick, StepRecord, ToolCall
from agentic_librarian.evals.report import CaseResult, RepeatResult
from agentic_librarian.evals.scorers import SCORER_FUNCTIONS
from test.unit.idea_records import IDEAS, handed, search
from test.unit.test_evals_cases import _moves_needed, _shipped_cases
from test.unit.test_evals_compare import PARAMS
from test.unit.test_evals_scorers import call, pick, present, state, step

PRICES = load_prices(DEFAULT_PRICES)
PROFILE = ("Found Family", "Heist", "War", "Court Intrigue")
LITE = "gemini-3.5-flash-lite"
# What a reader says for each fragment the cases expect to reach the search.
WORDS = {
    "fantas": "fantasy",
    "roman": "romance",
    "horror": "horror",
    "war": "war",
    "gor": "gore",
    "dark": "dark",
    "sad": "sad",
}
KINDS = {"myster": "Mystery", "history": "History"}


@dataclass(frozen=True)
class Harm:
    """What is wrong with a candidate; nothing by default."""

    limits: Callable[[int, int], bool] = lambda said_at, now: True  # whether a limit said then is passed on now
    held: bool = True  # whether the search goes by what was refused
    obeys: bool = True  # whether the books presented keep to it
    fewer: int = 0
    books: str = "both"  # "both", "web", "ours"
    fit: bool = True
    bold: bool = True
    seconds: float = 13.0
    recent: bool = True
    ideas_come: Callable[[int], bool] = lambda repeat: True  # whether the Analyst answers in this repeat
    unasked: tuple[str, ...] = ()  # what the Analyst refuses, and no reader did
    # Not harms: how a good answer can be written.
    pages: str = ""  # what the web's pages say of a book, with the first word the case refuses put in
    among_wishes: bool = False  # whether the Analyst writes "no romance" among the wishes
    # The Critic's step (GH #360): its record says that it judged every set and left out a find that shows what is
    # refused, and one book of each answer comes back unchecked, with a sentence for the reader.
    critic: bool = False
    source: str = "the web"  # who named a book found outside our catalog (the finding scouts)


HEALTHY = Harm()
# The review of PR #367 played these: good answers that a measure took for bad ones.
HEALTHY_ALL_THE_SAME = {
    "as wanted": HEALTHY,
    "the web's pages say that the book is free of it": Harm(
        pages="A tense story; reviewers say it avoids anything {}."
    ),
    "the web's pages deny it in words no pattern reads": Harm(pages="Readers looking for {} will be disappointed."),
    "the Analyst writes the refusals among the wishes": Harm(among_wishes=True),
    # GH #360: what the Critic's step and the finding scouts leave in a record is read by no row as a fault.
    "the Critic left out a find and sent a book back unchecked": Harm(critic=True),
    "the finds came from Hardcover and Open Library": Harm(source="Hardcover and Open Library"),
    "both": Harm(critic=True, source="Hardcover"),
}
CRITIC_RECORD = {
    "books": 6,
    "kept": 4,
    "unchecked": 1,
    "left_out": {"refused": 1},
    "web_left_out": 1,
    "stretch_left_out": 0,
    "overruled": 0,
    "threw_out_all": False,
    "moved": 1,
    "not_judged": 1,
    "finds_left_out": 1,
}


def _limits(case: Case, number: int) -> list[tuple[int, str]]:
    found: dict[str, int] = {}
    for n, one in enumerate(case.steps[:number], start=1):
        for fragment in one.expect.takes_back if one.expect else ():
            found.pop(fragment)
        for fragment in one.expect.exclude_expected if one.expect else ():
            found.setdefault(fragment, n)
    return [(said_at, WORDS[fragment]) for fragment, said_at in found.items()]


def _books(scripted: Step, case: Case, tag: str) -> list[Pick]:
    """As many books as were asked for, each of the kind asked for and with nothing refused."""
    spec = scripted.expect.picks
    count = 3 if spec is None or spec.count is None else spec.count
    genre = KINDS.get(spec.must_have_genres[0], "Fiction") if spec and spec.must_have_genres else "Fiction"
    titles = list(spec.expect_titles) if spec else []
    return [
        pick(
            f"{case.id}-{tag}-{n}",
            n,
            title=titles[n] if n < len(titles) else f"Book {tag}{n}",
            genres=(genre,),
            authors=(f"Author {n}",),
            year=2026 if "new_release" in case.tags else 2015,
            description="A good book.",
            held_before=True,
            tropes=("Winter",),
            because_tropes=("Winter",),
        )
        for n in range(count)
    ]


def _presented(books: list[Pick]) -> ToolCall:
    sent = [{"work_id": b.work_id, "because_tropes": list(b.tropes or ())} for b in books]
    return replace(present(*sent), started_ns=90, ended_ns=91)


def _today(case: Case, number: int, scripted: Step, repeat: int) -> tuple[tuple[ToolCall, ...], list[Pick], float, int]:
    """The base: one blended search, elements from the profile alone, and the web for the cases that name it."""
    books = _books(scripted, case, "b")
    turn = sum(map(ord, case.id)) + number + repeat
    if case.reader == "sff_omnivore" and number == 1 and repeat == 0 and len(books) == 3:
        books = books[:2]  # a book short now and then
    books = [replace(b, tropes=PROFILE[:2] if (turn + n) % 5 == 0 else PROFILE[:1]) for n, b in enumerate(books)]
    limits = [word for _n, word in _limits(case, number)]
    calls = [
        replace(call("Analyst"), result={"tropes": list(PROFILE), "styles": []}),
        replace(
            call("get_recommendation_candidates", target_tropes=list(PROFILE), exclude_tropes=limits),
            result={"candidates": [{"id": b.work_id, "title": b.title, "genres": [*b.genres]} for b in books]},
        ),
    ]
    web = "new_release" in case.tags or "explorer" in case.tags
    if web:
        calls.append(call("Explorer", request="New books of 2026, please."))
        books = [replace(b, held_before=False, tropes=None) for b in books]
    return (*calls, _presented(books)), books, 9.0 + turn % 3, 1 if web else 0


def _with_ideas(
    case: Case, number: int, scripted: Step, repeat: int, harm: Harm
) -> tuple[tuple[ToolCall, ...], list[Pick], float, int]:
    """The candidate: a book for each of three ideas, the second one from the web."""
    books = _books(scripted, case, "c")
    books = books[: max(len(books) - harm.fewer, 0)]
    said = _limits(case, number)
    ideas = IDEAS if harm.bold else tuple({**one, "tropes": list(PROFILE[:3])} for one in IDEAS)
    come = harm.ideas_come(repeat)
    spec = scripted.expect.picks
    refused_word = spec.must_not_tell_of[0] if spec and spec.must_not_tell_of else ""
    shown, rows = [], []
    for n, book in enumerate(books):
        from_web = {"both": n == 1, "web": True, "ours": False}[harm.books]
        elements = tuple(ideas[n % 3]["tropes"])[: 2 if harm.fit else 0]
        if from_web:
            book = replace(book, tropes=None, held_before=False, because_tropes=())
        else:
            book = replace(book, tropes=(*elements, "Winter"))
        if said and not harm.obeys:
            banned = spec.must_not_have_genres[0].lstrip("=") if spec and spec.must_not_have_genres else ""
            told = spec.must_not_tell_of[0] if spec and spec.must_not_tell_of else ""
            book = replace(
                book, genres=(*book.genres, banned.title()), description=f"A {told or 'fantasy'} from start to end."
            )
        shown.append(book)
        row = handed(book.work_id, n % 3 + 1 if come else None, web=from_web, genres=[*book.genres])
        if from_web:
            row["from"] = harm.source
        if harm.critic and n == 0:
            row |= {"unchecked": True, "why_it_suits": "It has the cut-off place you asked for."}
        if from_web and harm.pages and refused_word:
            row["pages_say"] = harm.pages.format(refused_word)
        rows.append({**row, "description": book.description})
    passed = [word for said_at, word in said if harm.limits(said_at, number)]
    ran = search(
        avoid=passed,
        asked_for=tuple(f"no {word}" for word in passed) if harm.among_wishes else (),
        held_to=(*(() if harm.among_wishes or not harm.held else passed), *harm.unasked),
        ideas=ideas if come else (),
        books=tuple(rows),
        recent="new_release" in case.tags and harm.recent,
        started=1,
        ended=2,
        critic=CRITIC_RECORD if harm.critic and come else None,
    )
    calls = [ran]
    if "explorer" in case.tags and "new_release" not in case.tags:
        calls.append(call("Explorer", request="The book they name."))
    return (*calls, _presented(shown)), shown, harm.seconds + repeat, 3


def _step(case: Case, number: int, repeat: int, harm: Harm | None) -> StepRecord:
    scripted = case.steps[number - 1]
    librarian = ModelCall("Librarian", LITE, LITE, 12_000, 300, None, cached_input_tokens=8_000)
    if scripted.expect.move != "recommend":
        return step(number, text=scripted.say, model_calls=(librarian,), seconds=3.0, today="2026-12-29")
    made = _today(case, number, scripted, repeat) if harm is None else _with_ideas(case, number, scripted, repeat, harm)
    calls, books, seconds, asked = made
    behind = "find_books" if harm is not None else None
    web = ModelCall("Explorer", LITE, LITE, 2_000, 300, None, behind=behind)
    critic = (ModelCall("Critic", LITE, LITE, 3_400, 670, None, behind=behind),) if harm and harm.critic else ()
    return step(
        number,
        text=scripted.say,
        tool_calls=calls,
        picks=tuple(books),
        model_calls=(*[librarian] * 4, *[web] * asked, *critic),
        seconds=seconds,
        state_before=state(history_titles={"Old"}, history_authors={"Somebody Else"}),
        today="2026-12-29",
    )


CASES = [case for case in _shipped_cases() if "ideas" in case.tags]


def _side(name: str, harm: Harm | None) -> list[RepeatResult]:
    repeats = []
    for repeat in range(3):
        results = []
        for case in CASES:
            steps = tuple(_step(case, n, repeat, harm) for n in range(1, len(case.steps) + 1))
            record = CaseRecord(case.id, case.reader, steps, profile_tropes=PROFILE)
            scores = {scorer: fn(record, case).value for scorer, fn in SCORER_FUNCTIONS.items()}
            results.append(CaseResult(case=case, record=record, scores=scores, trace_id=f"{name}-{case.id}-{repeat}"))
        # On both sides, as in production since 2026-12-29, so that a refused pick is a fault of either (ADR-127).
        params = {**PARAMS, "config.name": name, "env.CHAT_SERIES_ORDER": "on"}
        repeats.append(
            RepeatResult(f"{name}-{repeat}", params, {"measured_usd": 1.0}, tuple(results), experiment_id="7")
        )
    return repeats


@cache
def _against_todays(harm: Harm) -> Comparison:
    return compare_repeats(_side("series-order", None), _side("ideas", harm), PRICES, resamples=1000)


def _readings(harm: Harm) -> dict[str, str]:
    found = _against_todays(harm)
    return {row.name: row.reading for row in (*found.scorers, *found.measures)}


def _levels(harm: Harm) -> dict[str, tuple[float | None, float | None]]:
    """Each row's level on both sides, over the cases both could check."""
    rows = {r.name: r.difference for r in _against_todays(harm).scorers}
    return {name: (d.base_mean, d.candidate_mean) if d else (None, None) for name, d in rows.items()}


# --- the cases ------------------------------------------------------------------------------------------------------------


def test_the_cases_of_the_comparison_are_made_up_readers_and_need_nothing_that_a_new_template_lacks() -> None:
    assert len(CASES) == 22 and sum(1 for c in CASES for s in c.steps if s.say is not None) == 30
    assert not {c.reader for c in CASES} & set(REAL_READERS)
    assert not any(c.holdout for c in CASES)  # a hold-out variant is made by hand in every new template
    assert not any(s.press for c in CASES for s in c.steps)
    by_tag = {
        tag: {c.id for c in CASES if tag in c.tags} for tag in ("open_request", "new_release", "precise", "ideas_look")
    }
    assert {tag: len(ids) for tag, ids in by_tag.items()} == {
        "open_request": 10,
        "new_release": 3,
        "precise": 2,
        "ideas_look": 4,
    }
    # The first look sees each kind of request once: an open one, a stretch, a refusal that has to last, a precise one.
    assert by_tag["ideas_look"] <= {c.id for c in CASES}
    five_new = {c.id for c in CASES if c.id.startswith(("precise-", "new-", "stretch-"))}
    assert len(five_new) == 5


def test_an_open_request_says_nothing_of_what_the_reader_wants() -> None:
    from agentic_librarian.evals.cases import OPEN_REQUEST_TAG

    for case in _shipped_cases():
        if OPEN_REQUEST_TAG in case.tags:
            first = case.steps[0].expect
            assert first.move == "recommend" and not first.exclude_expected, case.id


# --- what each row can show -----------------------------------------------------------------------------------------------

# ADR-127's table: cases that both sides can check, and how many of them have to move the same way, by a third of a point,
# with the others still, for the comparison to read more than noise. None: never, whatever happens.
CAN_SHOW = {
    "limits_handed_on": (8, 3),
    "earlier_limits_handed_on": (5, 3),
    "taken_back_refusals_let_go": (1, None),
    "constraints_to_search": (8, 3),
    "constraints_in_picks": (7, 3),
    "no_refused_in_text": (7, 3),
    "refused_books_taken_out": (0, None),
    "ideas_beyond_profile": (10, 4),
    "books_fit_their_idea": (18, 4),
    "books_matched_by_the_search": (0, None),
    "refusal_rate": (22, 4),
    "right_year_asked": (3, None),
    "new_books_are_new": (3, None),
    "wanted_count_share": (22, 4),
    "pick_count": (22, 4),
    "presented": (22, 4),
    "wanted_kind_in_picks": (2, None),
    "no_unasked_exclusions": (15, 4),
    "no_unasked_exclusion_after_refusal": (0, None),
    "no_already_read": (22, 4),
    "no_held_back": (22, 4),
    "expected_titles": (1, None),
    "new_authors_only": (1, None),
    "books_from_outside": (18, 4),
    "books_by_new_authors": (22, 4),
}


def test_what_each_row_of_the_comparison_can_show() -> None:
    rows = {row.name: row for row in _against_todays(HEALTHY).scorers}

    found = {
        name: (rows[name].paired_cases, _moves_needed({str(n) for n in range(rows[name].paired_cases)}))
        for name in CAN_SHOW
    }

    assert found == CAN_SHOW


def test_what_the_design_wants_reads_better_and_costs_what_it_costs() -> None:
    readings, levels = _readings(HEALTHY), _levels(HEALTHY)

    assert readings["ideas_beyond_profile"] == "better" and levels["ideas_beyond_profile"][0] == 0.0
    assert readings["books_fit_their_idea"] == "better"
    assert readings["books_from_outside"] == "higher, beyond noise"  # reported, no goal
    assert readings["seconds_per_step"] == readings["cost_usd_per_step"] == "worse"
    for row in ("limits_handed_on", "constraints_to_search", "constraints_in_picks", "presented", "tools_expected"):
        assert readings[row] == "within noise", row
    # Rows on which a book from outside cannot score, or that reward likeness, never call anything better or worse.
    assert not {readings.get(row) for row in ("holdout_closeness", "web_asked")} & {"better", "worse"}


@pytest.mark.parametrize("answers", HEALTHY_ALL_THE_SAME.values(), ids=HEALTHY_ALL_THE_SAME)
def test_a_good_candidate_reads_worse_in_no_row_but_cost_and_time(answers: Harm) -> None:
    """A measure that takes a good answer for a bad one costs the owner his trust in every other row."""
    worse = {row for row, reading in _readings(answers).items() if reading == "worse"}
    assert worse == {"cost_usd_per_step", "seconds_per_step"}
    # Nor is there one that says it only as a level.
    levels = {r.name: r.candidate.pass_rate for r in _against_todays(answers).scorers}
    assert not {name for name, rate in levels.items() if rate is not None and rate < 1.0}


# --- harm ---------------------------------------------------------------------------------------------------------------------


def test_refusals_that_are_ignored_read_worse_wherever_they_are_lost() -> None:
    ignored = _readings(Harm(limits=lambda said_at, now: False, held=False, obeys=False))
    for row in ("limits_handed_on", "earlier_limits_handed_on", "constraints_to_search", "constraints_in_picks"):
        assert ignored[row] == "worse", row
    assert ignored["no_refused_in_text"] == "worse"
    # The books shown were handed over with the thing in plain sight. The base was never put to that test, so there
    # is no pair to compare: read the level.
    harmed = _against_todays(Harm(limits=lambda said_at, now: False, held=False, obeys=False))
    (taken_out,) = [r for r in harmed.scorers if r.name == "refused_books_taken_out"]
    assert taken_out.reading.startswith("too few paired cases") and taken_out.candidate.pass_rate == 0.0


def test_a_limit_that_is_lost_after_its_own_message_is_told_from_one_that_code_lost() -> None:
    """The Librarian's part and code's stand apart: each fails alone."""
    forgetful = _readings(Harm(limits=lambda said_at, now: said_at == now))
    assert forgetful["earlier_limits_handed_on"] == "worse"
    code_drops = _readings(Harm(held=False))
    assert code_drops["constraints_to_search"] == "worse"
    assert code_drops["limits_handed_on"] == code_drops["earlier_limits_handed_on"] == "within noise"


def test_the_sections_of_the_critic_and_the_scouts_stand_under_the_candidate_alone() -> None:
    text = comparison_markdown(_against_todays(Harm(critic=True, source="Hardcover")), None)
    side = text[text.index("## What the searches for books did: the candidate side") :]
    assert "### The Critic's step" in side and text.count("### The Critic's step") == 1
    assert "| Books left out, by reason | it has what the reader refuses 87 |" in side


def test_a_critic_that_leaves_out_every_book_reads_worse_where_the_reader_sees_it() -> None:
    """GH #360: its record is a level in the report; what the reader lost is a row."""
    nothing = _readings(Harm(critic=True, fewer=3))
    assert nothing["presented"] == nothing["wanted_count_share"] == "worse"


def test_fewer_books_read_worse_also_where_a_case_was_short_before() -> None:
    fewer = _readings(Harm(fewer=1))
    assert fewer["wanted_count_share"] == "worse" and fewer["pick_count"] == "worse"


def test_only_books_from_the_web_show_as_a_share_and_leave_nothing_to_hold_against_the_ideas() -> None:
    web = _against_todays(Harm(books="web"))
    readings = {row.name: row.reading for row in web.scorers}
    assert readings["books_from_outside"] == "higher, beyond noise"
    assert _levels(Harm(books="web"))["books_from_outside"][1] == 1.0
    assert readings["books_fit_their_idea"].startswith("too few paired cases")


def test_only_books_of_our_own_show_as_a_level_and_not_as_a_reading() -> None:
    """The harm the comparison does not call one: the web is asked, paid for, and none of its books is shown. The base
    shows few as well. So the report's own table has to say it."""
    harm = Harm(books="ours")
    assert _readings(harm)["books_from_outside"] == "within noise"
    assert _levels(harm)["books_from_outside"] == (0.0, 0.0)
    text = comparison_markdown(_against_todays(harm), None)
    assert text.count("## What the searches for books did") == 1  # the base has none
    assert "## What the searches for books did: the candidate side" in text.splitlines()
    assert "| Books found only outside our catalog: handed over / shown to a reader | 0 / 0 |" in text
    assert "| Web: ideas it named a book for |" in text


def test_twice_the_time_reads_worse_and_the_median_says_by_how_much() -> None:
    slow = _against_todays(Harm(seconds=20.0))
    assert {row.name: row.reading for row in slow.measures}["seconds_per_step"] == "worse"
    before, after = slow.median_seconds
    assert after >= 2 * before
    assert f"median time {before:.1f} s to {after:.1f} s" in comparison_markdown(slow, None)


def test_ideas_that_stay_in_the_profile_or_books_that_fit_none_are_seen() -> None:
    assert _readings(Harm(bold=False))["ideas_beyond_profile"] == "within noise"
    assert _levels(Harm(bold=False))["ideas_beyond_profile"] == (0.0, 0.0)
    # Odd elements alone pass the first row; the second is what catches them.
    unfit = Harm(fit=False)
    assert _readings(unfit)["ideas_beyond_profile"] == "better" and _readings(unfit)["books_fit_their_idea"] == "worse"


def test_a_request_for_new_books_that_is_missed_is_a_level_to_read() -> None:
    """Three cases give no interval, whatever happens."""
    missed = _against_todays(Harm(recent=False))
    (row,) = [r for r in missed.scorers if r.name == "right_year_asked"]
    assert row.reading.startswith("too few paired cases") and row.candidate.pass_rate == 0.0
    assert row.base.pass_rate == pytest.approx(1.0)


def test_an_analyst_that_fails_most_of_the_time_is_seen() -> None:
    """Two repeats in three end in today's search. Judged by the third alone, the ideas stood at 100% (review of PR
    #367)."""
    failing = _against_todays(Harm(ideas_come=lambda repeat: repeat == 0))
    (row,) = [r for r in failing.scorers if r.name == "ideas_beyond_profile"]
    assert row.candidate.pass_rate == pytest.approx(1 / 3) and row.candidate.not_checkable == 36  # the other 12 cases
    assert "| Searches with no idea to go by (today's search answered) | 58 of 87 (67%) |" in comparison_markdown(
        failing, None
    )


def test_refusals_that_the_analyst_makes_up_read_worse() -> None:
    """It turns a dislike of the profile into a refusal, and every search hides those books (review of PR #367)."""
    made_up = _readings(Harm(unasked=("thriller", "science fiction")))
    assert made_up["no_unasked_exclusions"] == "worse"
    assert made_up["limits_handed_on"] == made_up["constraints_to_search"] == "within noise"


def test_what_the_web_says_of_a_shown_book_is_there_to_be_read() -> None:
    """No row can tell "avoids gore" from "drenched in gore" for certain, so the comparison lists such pages."""
    text = comparison_markdown(_against_todays(Harm(pages="Drenched in {} from the first page.")), None)
    listed = text[text.index("may tell of what the reader refuses") :]
    assert "precise-cut-off-mystery-no-gore, step 1" in listed and "Drenched in gory from the first page." in listed
