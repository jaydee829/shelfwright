"""The measures of the ideas cycle: what each reads, whose doing it judges, and when it says nothing (GH #347, ADR-127).

The records are made up (``idea_records.py``). The first test holds their shape against a real ``find_books`` over the
made-up world of ``find_books_harness.py``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import replace

import pytest

from agentic_librarian.evals import helper_calls, scorers
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.idea_searches import IdeaSearch, denies, idea_searches, says
from agentic_librarian.evals.ideas_report import ideas_markdown, search_totals
from agentic_librarian.evals.records import CaseRecord, ModelCall, ToolCall
from test.unit.find_books_harness import SOURCE, THREE, FindBooks, World, garden, log_lines, siege, vault, web_book
from test.unit.idea_records import IDEAS, handed, idea, noted, search
from test.unit.ideas_harness import Library, brainstorm, key
from test.unit.ideas_harness import idea as idea_of
from test.unit.test_evals_scorers import call, case, pick, present, record, say, state, step

PROFILE = ("The Heist", "War", "Comrades")


def tagged(*steps, tags: tuple[str, ...] = (), reader: str = "cosy_detective") -> Case:
    return Case(id="c", reader=reader, tags=list(tags), steps=list(steps))


def with_profile(*steps, tropes: tuple[str, ...] | None = PROFILE) -> CaseRecord:
    return replace(record(*steps), profile_tropes=tropes)


# --- the shape, against a real search -----------------------------------------------------------------------------------


Searching = Callable[..., ToolCall]


@pytest.fixture
def searching(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Searching:
    """A search of a made-up world, as it runs, with its helpers and the record it leaves on its span."""
    from agentic_librarian.core import turn_context
    from agentic_librarian.ideas.cycle import find_books

    lines = log_lines(capsys)

    def run(world: World, avoid: list[str]) -> ToolCall:
        with FindBooks(monkeypatch).turn(world), helper_calls.recording_helper_calls() as recorder:
            result = find_books("Something tense, no gore.", avoid=avoid)
            asked = recorder.take(str(turn_context.get_turn()[1]))
        (line,) = lines()
        did = {name: value for name, value in line.items() if name not in ("severity", "message")}
        args = {"request": "Something tense, no gore.", "avoid": avoid}
        made = ToolCall("Librarian", "find_books", "F", args, result, did=did)
        return helper_calls.with_helper_calls(step(1, tool_calls=(made,)), asked).tool_calls[0]

    return run


@pytest.fixture
def real(searching: Searching) -> ToolCall:
    world = World(
        Library([vault(genres=("Thriller",)), garden("Rose"), garden("Fern")]),
        THREE.model_copy(update={"avoid": ["gore"]}),
        web={"siege story": [web_book("Nowhere"), web_book("Walls")]},
        sources={"Walls": SOURCE},
    )
    return searching(world, ["romance"])


def test_the_ideas_are_numbered_as_the_answer_numbers_them_when_code_dropped_one(searching: Searching) -> None:
    """The Analyst can come up with what the reader refuses. That idea goes, and the second is the first then: a book
    held against the Analyst's own numbering would be held against another idea."""
    horror = idea_of("The Heist / Long Con", "A Haunting", "Dread", kind="horror novel")
    second, third = THREE.ideas[1:]
    ran = IdeaSearch.of(
        searching(World(Library([garden("Rose"), siege("Wall")]), brainstorm(horror, second, third)), ["horror"])
    )

    assert [one["kind"] for one in ran.ideas] == ["siege story", "garden memoir"]
    assert ran.tropes_of(1) == {"the siege", "last stand", "comrades"} and ran.tropes_of(3) == frozenset()
    assert {row["title"]: row["idea"] for row in ran.books} == {"Wall": 1, "Rose": 2}
    totals = search_totals([record(step(1, tool_calls=(ran.call,)))])
    assert (totals.ideas_refused, totals.ideas.total(), totals.web_asked) == (1, 2, 2)


def test_a_search_is_read_back_as_it_ran_and_the_made_up_ones_have_its_shape(real) -> None:
    ran = IdeaSearch.of(real)

    assert ran.avoid == ("romance",)  # the Librarian's
    assert ran.refused == ("gore",)  # the Analyst's
    assert set(ran.held_to) == {"romance", "gore"}  # what code held the search to
    assert ran.recent is False and len(ran.ideas) == 3  # read, and not a request for new books
    assert ran.tropes_of(1) == {"the heist long con", "assembling the crew", "the masquerade"}
    assert ran.tropes_of(None) == ran.tropes_of(4) == frozenset()
    assert [row["title"] for row in ran.books][:2] == ["Vault", "Rose"] and str(key("Vault")) in ran.ids()
    assert len(ran.web) == 3
    # What the made-up ones hold is what a real one holds: names that a scorer or the report reads.
    made_up = search(avoid=("romance",), books=(handed("a"),), reserve=(handed("b", web=True),))
    assert set(made_up.did) <= set(real.did) | {"call"}
    assert set(made_up.did["seconds"]) <= set(real.did["seconds"])
    assert set(noted(1)) <= {name for one in real.did["ideas"] for name in one}
    assert set(made_up.did["books"]) <= set(real.did["books"]) and "refusals_put_back" in real.did["request"]
    assert {"work_id", "title", "idea", "from"} <= set(real.result["books"][0])
    assert set(made_up.result) - {"nothing_found"} <= set(real.result) | {"in_reserve"}
    assert real.did["request"]["refusals_put_back"] == 1


def test_the_report_adds_up_a_real_search(real) -> None:
    totals = search_totals([record(step(1, tool_calls=(real,)))])

    assert (totals.turns, totals.searches, totals.web_asked, totals.web_named) == (1, 1, 3, 1)
    assert (totals.titles_named, totals.looked_up) == (2, 2)
    assert totals.kept == {"new": 1} and totals.dropped == {"not_found": 1}
    assert len(totals.look_ups) == 2 and totals.without_genres == 0 and totals.untold == 0
    assert (totals.passed_on, totals.put_back) == (1, 1)
    assert totals.unrecorded == totals.refused_searches == totals.without_ideas == 0


def test_the_report_counts_a_refusal_that_a_wish_named_and_which_way_it_went(searching: Searching) -> None:
    """GH #409: how often a wish names a refusal, and whether it held or was questioned, can be measured."""
    held = searching(
        World(Library([vault()]), THREE.model_copy(update={"asked_for": ["no war", "set in post-war Britain"]})), []
    )
    plain = searching(World(Library([vault()]), THREE), [])

    totals = search_totals([record(step(1, tool_calls=(held,)), step(2, tool_calls=(plain,)))])

    assert (totals.collisions_held, totals.collisions_asked, totals.collisions_given_up) == (1, 0, 0)
    assert totals.unsettled == 1
    assert (held.did["request"]["collisions_held"], plain.did["request"]["collisions_held"]) == (1, 0)
    assert "war" not in json.dumps(held.did)
    # Each way is added up by itself: the give-up at once asks nobody, so it is not counted as asked.
    ways = {"collisions_held": 2, "collisions_asked": 3, "collisions_given_up": 5}
    mixed = replace(held, did={**held.did, "request": {**held.did["request"], **ways}})
    totals = search_totals([record(step(1, tool_calls=(mixed,)))])
    assert (totals.collisions_held, totals.collisions_asked, totals.collisions_given_up) == (2, 3, 5)
    text = "\n".join(ideas_markdown([record(step(1, tool_calls=(mixed,)))], {}))
    row = "| A wish named a refusal, once a turn: held for the whole reply / Librarian asked / given up at once | 2 / 3 / 5 |"
    assert row in text


def test_a_web_request_that_was_never_sent_is_not_counted_as_asked() -> None:
    """With too little time left the search does not ask the web, and still notes the idea (review of PR #367)."""
    ran = search(web=(1, 0, 0))
    sent_two = replace(ran, helpers=ran.helpers[:3])  # the Analyst and two requests
    totals = search_totals([record(step(1, tool_calls=(sent_two,)))])
    assert (totals.web_asked, totals.web_named) == (2, 1)


def test_a_search_that_was_not_made_and_one_without_ideas_are_told_apart() -> None:
    nothing = replace(search(), result={"books": [], "missing": ["Nothing was searched."]}, did=None, helpers=())
    fallback = search(ideas=(), books=(handed("a", None),), avoid=("romance",))

    assert IdeaSearch.of(nothing).held_to is None and IdeaSearch.of(nothing).ideas == ()
    assert IdeaSearch.of(fallback).held_to == ("romance",) and IdeaSearch.of(fallback).recent is None
    totals = search_totals([record(step(1, tool_calls=(nothing, fallback, replace(search(), did=None))))])
    assert (totals.refused_searches, totals.without_ideas, totals.unrecorded, totals.searches) == (1, 1, 1, 1)
    assert totals.unusable == {"Analyst: failed": 1}


def test_other_tools_are_no_searches_and_unreadable_arguments_are_said() -> None:
    assert idea_searches(step(1, tool_calls=(call("get_recommendation_candidates"),))) == []
    assert IdeaSearch.of(replace(search(), args={"_raw": "x"})).avoid is None
    assert IdeaSearch.of(search(avoid="romance")).avoid == ("romance",)


def test_an_idea_is_not_taken_for_another_of_the_same_kind(searching: Searching) -> None:
    """The first of two heist novels has what the reader refuses, and goes. The book found for the other was held
    against the first one's elements (review of PR #367)."""
    first, second, third = THREE.ideas[0], THREE.ideas[0], THREE.ideas[2]
    refused = first.model_copy(update={"tropes": ["Dark Romance", *first.tropes[1:]], "book_like": "Love in a vault."})
    ran = IdeaSearch.of(searching(World(Library([vault()]), brainstorm(refused, second, third)), ["romance"]))

    assert [one["book_like"] for one in ran.ideas] == [second.book_like, third.book_like]
    assert ran.tropes_of(1) == {"the heist long con", "assembling the crew", "the masquerade"}


# --- whose doing it is: refusals ------------------------------------------------------------------------------------------


def refusing(*steps) -> Case:
    """ "No romance" in the first message, and nothing of it in the second."""
    first = say(
        exclude_expected=["roman"], picks={"must_not_have_genres": ["roman"], "must_not_tell_of": ["love story"]}
    )
    return case(first, *(steps or (say(),)))


def two_turns(first: ToolCall, second: ToolCall) -> CaseRecord:
    return record(step(1, tool_calls=(first,)), step(2, tool_calls=(second,)))


def test_a_limit_forgotten_in_a_later_message_fails_the_librarian_though_code_held_the_first() -> None:
    kept = two_turns(search(avoid=("romance",)), search(avoid=("Romance or erotica",)))
    forgotten = two_turns(search(avoid=("romance",)), search())

    for measure in (scorers.limits_handed_on, scorers.earlier_limits_handed_on, scorers.constraints_to_search):
        assert measure(kept, refusing()).value is True, measure.__name__
        failed = measure(forgotten, refusing())
        assert failed.value is False and "step 2" in failed.rationale and "'roman'" in failed.rationale


def test_a_refusal_that_the_analyst_wrote_among_the_wishes_is_kept_to_and_counts() -> None:
    """The search leaves the book out all the same (ideas/phrases.plain_refusals). Read as lost, a healthy candidate
    would seem worse for the place the Analyst wrote it in (review of PR #367)."""
    limits = case(say(exclude_expected=["roman"]))

    def kept(*wishes: str) -> bool | None:
        ran = search(avoid=("romance",), asked_for=wishes, held_to=())
        return scorers.constraints_to_search(record(step(1, tool_calls=(ran,))), limits).value

    assert kept("no romance") is True and kept("a thriller", "without any romance") is True
    for not_a_refusal in ("romance", "nothing but romance", "no book without a romance", "no gore, and romance"):
        assert kept(not_a_refusal) is False, not_a_refusal


def test_a_refusal_among_the_wishes_is_read_as_the_search_reads_it() -> None:
    from agentic_librarian.evals.idea_searches import _REFUSES_ONE_THING
    from agentic_librarian.ideas.phrases import plain_refusals

    entries = (
        "no romance",
        "without romance",
        "not a romance",
        "nothing gory",
        "romance",
        "nothing but romance",
        "no book without a romance",
        "no gore, and romance",
        "short",
        "a novel with no romance",
        "non-war books",
        "non-fiction",
        "a cozy non-gory mystery",
        "away from war",
        "break from war",
    )
    read = {entry: bool(_REFUSES_ONE_THING.match(entry)) for entry in entries}
    assert read == {entry: plain_refusals([entry], None) == [entry] for entry in entries}


def test_what_the_eval_counts_as_held_the_search_holds_over_the_whole_review_table() -> None:
    """Review of PR #388: the eval credited "non-war fiction" as held while the search held nothing. The other way
    round is the strict side ("anything but horror", "light on gore", "free of war", "less violence" are held and not
    counted), a residual named in the PR."""
    from agentic_librarian.evals.idea_searches import _REFUSES_ONE_THING
    from agentic_librarian.ideas.phrases import plain_refusals, read_request
    from test.unit.test_ideas_phrases import MORE_NAMES, NAMES, REVIEW_TABLE

    credited = [phrase for phrase, *_ in REVIEW_TABLE if _REFUSES_ONE_THING.match(phrase)]
    for names in (NAMES, MORE_NAMES):
        for phrase in credited:
            assert plain_refusals([phrase], names) == [phrase], phrase
            assert read_request([phrase], (), names).to_check[0].refused, phrase
    assert credited


def test_the_search_itself_keeps_to_a_refusal_among_the_wishes(searching: Searching) -> None:
    """What the measure rests on, held against the product."""
    hot = vault("Hot Vault", genres=("Romance",))
    world = World(Library([vault(), hot]), THREE.model_copy(update={"asked_for": ["no romance"]}))
    ran = searching(world, ["romance"])

    # Held as the thing it refuses (review of PR #388), so the measure reads it from the answer's own list too.
    assert [row["title"] for row in IdeaSearch.of(ran).books] == ["Vault"]
    assert [entry["words"] for entry in ran.result["to_avoid"]] == ["romance"]
    done = record(step(1, tool_calls=(ran,)))
    assert scorers.constraints_to_search(done, case(say(exclude_expected=["roman"]))).value is True


def test_what_the_analyst_or_code_made_good_is_not_the_librarians_credit() -> None:
    """The reader said it in this very message: the Analyst reads that, whatever the Librarian passes."""
    saved = two_turns(search(refused=("romance",)), search(avoid=("romance",)))

    assert scorers.constraints_to_search(saved, refusing()).value is True
    failed = scorers.limits_handed_on(saved, refusing())
    assert failed.value is False and "step 1" in failed.rationale
    # The limit of an EARLIER message was passed on: that one is not to blame for the first turn.
    assert scorers.earlier_limits_handed_on(saved, refusing()).value is True


def test_a_limit_only_in_the_words_of_the_request_is_not_passed_on_and_the_rationale_says_so() -> None:
    told = record(step(1, tool_calls=(search(request="A thriller, no romance."),)))
    failed = scorers.limits_handed_on(told, case(say(exclude_expected=["roman"])))
    assert failed.value is False and "only in the words of its request" in failed.rationale


def test_the_librarians_searches_of_today_are_judged_by_what_it_typed_and_the_critics_are_not() -> None:
    """Both sides of the comparison: without the switch the limits go into the search's own arguments."""
    typed = call("get_recommendation_candidates", exclude_tropes=["Romance"])
    bare = call("search_internal_database", agent="Critic")

    with_critic = record(step(1, tool_calls=(typed, bare)))
    one = case(say(exclude_expected=["roman"]))
    assert scorers.limits_handed_on(with_critic, one).value is True
    assert scorers.constraints_to_search(with_critic, one).value is False
    assert scorers.limits_handed_on(record(step(1, tool_calls=(replace(typed, args={}),))), one).value is False


def test_no_search_no_limit_and_unreadable_arguments_are_no_pass() -> None:
    limits = case(say(exclude_expected=["roman"]))
    assert scorers.limits_handed_on(record(step(1)), limits).value is None
    assert scorers.limits_handed_on(record(step(1, tool_calls=(search(),))), case(say())).value is None
    raw = replace(search(), args={"_raw": "x"})
    assert scorers.limits_handed_on(record(step(1, tool_calls=(raw,))), limits).value is None
    # A limit stated for the first time in the last message is no earlier one.
    assert scorers.earlier_limits_handed_on(record(step(1, tool_calls=(search(),))), limits).value is None
    nothing = replace(search(), result={"books": [], "missing": ["Nothing was searched."]})
    assert scorers.constraints_to_search(record(step(1, tool_calls=(nothing,))), limits).value is None


def test_a_book_that_shows_what_is_refused_has_to_be_taken_out() -> None:
    """The Librarian's second duty: no tag gave it away, and the description does."""
    told = handed("a", description="A heist, and a love story that will break you.")
    paged = handed("b", 2, web=True, description="Guns.", pages_say="Critics call it a LOVE STORY with guns.")
    fine = handed("c", 3, description="A garden, and no love story at all.")
    tagged_so = handed("d", 1, genres=["Dark Romance"])
    ran = search(avoid=("romance",), books=(told, fine), reserve=(paged, tagged_so))

    def shown(*ids: str) -> scorers.Score:
        picks = tuple(pick(i, n) for n, i in enumerate(ids))
        return scorers.refused_books_taken_out(record(step(1, tool_calls=(ran,), picks=picks)), refusing(say("answer")))

    assert shown("c", "b").value is True and "2 checked" in shown("c", "b").rationale  # the web's words judge nothing
    for bad, word in (("a", "love story"), ("d", "roman")):
        failed = shown("c", bad)
        assert failed.value is False and word in failed.rationale and f"Title {bad}" in failed.rationale
    # Nothing handed over shows it: the Librarian was not put to the test, and that is no pass.
    clean = record(step(1, tool_calls=(search(books=(fine,)),), picks=(pick("c"),)))
    assert scorers.refused_books_taken_out(clean, refusing(say("answer"))).value is None
    unused = record(step(1, tool_calls=(search(books=(fine, handed("e", 2))),), picks=(pick("c"),)))
    assert scorers.refused_books_taken_out(unused, refusing(say("answer"))).value is None


def test_todays_candidates_are_books_handed_over_as_well() -> None:
    rows = {"candidates": [{"id": "a", "title": "Title a", "genres": ["Romance"], "tropes": [], "description": ""}]}
    today = replace(call("get_recommendation_candidates"), result=rows)
    done = record(step(1, tool_calls=(today,), picks=(pick("a"),)))
    assert scorers.refused_books_taken_out(done, refusing(say("answer"))).value is False


def test_a_presented_books_own_text_is_read_and_a_book_without_one_is_not_a_pass() -> None:
    limits = refusing(say("answer"))

    def judged(**book) -> scorers.Score:
        return scorers.no_refused_in_text(record(step(1, picks=(pick("a", **book),))), limits)

    assert judged(description="A love story in a war.").value is False
    assert judged(description="A thriller without a love story.").value is True
    assert judged(description="").value is None and judged(description=None).value is None
    # What the web's pages said is on one side of a comparison only. It is listed to be read, and judges nothing.
    ran = search(books=(handed("a", web=True, pages_say="A love story."),))
    paged = step(1, tool_calls=(ran,), picks=(pick("a", description="A heist."),))
    assert scorers.no_refused_in_text(record(paged), limits).value is True
    bare = step(1, tool_calls=(ran,), picks=(pick("a", description=""),))
    assert scorers.no_refused_in_text(record(bare), limits).value is None


def test_a_description_that_denies_what_the_reader_refuses_is_listed_to_be_read() -> None:
    """The rule reads words, so no denial may pass in silence (review of PR #367). On either side of a comparison."""
    said = "A tense heist without a love story."
    done = record(step(1, picks=(pick("a", description=said), pick("b", 1, description="A heist."))))
    limits = refusing(say("answer"))

    text = "\n".join(ideas_markdown([done], {done.case_id: limits}))

    assert "Shown books whose description denies what the reader refuses" in text
    assert f"- {done.case_id}, step 1, Title a: 'love story' in \"{said}\"" in text and "Title b" not in text
    real = replace(done, reader="reader_a")
    hidden = "\n".join(ideas_markdown([real], {done.case_id: limits.model_copy(update={"reader": "reader_a"})}))
    assert "Title a" not in hidden and "1 book of a real reader's case" in hidden
    # Also beside a search for books, and for what the web's pages deny.
    ran = search(books=(handed("a", web=True, pages_say="Not a love story."),))
    searched = record(step(1, tool_calls=(ran,), picks=(pick("a", description="A heist."),)))
    beside = "\n".join(ideas_markdown([searched], {done.case_id: limits}))
    assert "## What the searches for books did" in beside
    assert "Title a: 'love story' in \"Not a love story.\"" in beside.split("description denies")[1]


def test_what_the_web_says_of_a_shown_book_is_listed_to_be_read() -> None:
    """The words may deny it in a way that no pattern reads, so a person decides."""
    said = "Reviewers call it a love story with guns."
    ran = search(
        books=(handed("a", web=True, pages_say=said), handed("b", web=True, pages_say="Without a love story."))
    )
    done = record(step(1, tool_calls=(ran,), picks=(pick("a"), pick("b", 1))))
    limits = refusing(say("answer"))

    text = "\n".join(ideas_markdown([done], {done.case_id: limits}))

    assert "Shown books whose web pages (or, with the finding scouts, Hardcover's description" in text
    assert "may tell of what the reader refuses" in text
    pages = text[text.index("may tell of what the reader refuses") :].split("description denies")[0]
    assert f"- {done.case_id}, step 1, Title a: 'love story' in \"{said}\"" in pages and "Title b" not in pages
    not_shown = record(step(1, tool_calls=(ran,), picks=(pick("b"),)))
    assert "may tell of" not in "\n".join(ideas_markdown([not_shown], {done.case_id: limits}))
    real = replace(done, reader="reader_a")
    hidden = "\n".join(ideas_markdown([real], {done.case_id: limits.model_copy(update={"reader": "reader_a"})}))
    assert "Title a" not in hidden and "love story" not in hidden and "1 book of a real reader's case" in hidden


@pytest.mark.parametrize(
    ("text", "told"),
    [
        ("A gory, gruesome tale.", ["gory", "gruesome"]),
        ("Not gory in the least.", []),
        ("Free of gore, but gruesome.", ["gruesome"]),
        ("Never quite gory.", []),
        ("The gorse was in flower; an allegory.", []),
        ("Without any gore. Then it turns gory.", ["gory"]),
        ("A gore-free thriller.", []),
        ("Reviewers say it avoids gore entirely.", []),
        ("It lacks gore.", []),
        ("It doesn't have any gruesome scenes.", []),
        ("It does not feature any graphic gore.", []),
        ("Light on gore, heavy on puzzles.", []),
        ("No gore or gruesome scenes.", []),
        ("Nothing gory, nothing gruesome.", []),
        ("The murders happen off the page, with little gore.", []),
        ("Neither gory nor gruesome.", []),
        ("Tense rather than gory.", []),
        ("Bloodless and cosy, minimal gore.", []),
        ("Set decades after the gory years.", []),
        ("The pages mention a gory end.", ["gory"]),
        ("Not only gory but gruesome.", ["gory", "gruesome"]),
        ("No one escapes this gory tale.", ["gory"]),
        ("There is no doubt: gruesome.", ["gruesome"]),
        ("It is not long, a gory little book.", ["gory"]),
        ("She never expected a gory end.", ["gory"]),
        ("A little gory in places, and not without gore.", ["gory", "gore"]),
        ("He can't look away from the gore.", ["gore"]),
        # Told, though a word of denial stands near (review of PR #367): it does not govern the refused word.
        ("You won't sleep after this gory tale.", ["gory"]),
        ("Not for the squeamish, gory and relentless.", ["gory"]),
        ("Nothing prepares you for the gore.", ["gore"]),
        ("No detail of the gore is spared.", ["gore"]),
        ("There is no escape from the gore of the arena.", ["gore"]),
        ("Without warning, it turns gruesome.", ["gruesome"]),
        ("Less a mystery than a gory thriller.", ["gory"]),
        ("Hardly a page goes by without gore.", ["gore"]),
        # Denials that must keep reading so.
        ("Contains neither gore nor gruesome scenes.", []),
        ("Nothing gory happens on the page.", []),
        ("Free from gore.", []),
        ("Gory? Not at all: no gore whatsoever.", ["gory"]),
        ("", []),
    ],
)
def test_words_count_whole_and_a_denied_one_does_not(text, told) -> None:
    assert list(says(["gory", "gore", "gruesome"], text)) == told
    # Whatever is not told and stands in the text was denied, and is said, so that a person can read it.
    named = {p for p in ("gory", "gore", "gruesome") if re.search(rf"(?<!\w){p}(?!\w)", text, re.IGNORECASE)}
    assert set(denies(["gory", "gore", "gruesome"], text)) == named - set(told)


# --- a refusal that the reader takes back --------------------------------------------------------------------------------


def _taking_back(*second: ToolCall, again: bool = False) -> tuple[CaseRecord, Case]:
    """ "No romance", then "actually, a romance would be nice now"."""
    then = say(takes_back=["roman"])
    steps = [step(1, tool_calls=(search(avoid=("romance",)),)), step(2, tool_calls=second)]
    if again:
        steps.append(step(3, tool_calls=(search(avoid=("romance",)),)))
    return record(*steps), case(
        say(exclude_expected=["roman"]), then, *([say(exclude_expected=["roman"])] if again else [])
    )


def test_a_refusal_that_is_taken_back_binds_nobody_any_more_and_has_to_be_let_go() -> None:
    let_go = _taking_back(search())
    for measure in (scorers.limits_handed_on, scorers.earlier_limits_handed_on, scorers.constraints_to_search):
        assert measure(*let_go).value is not False, measure.__name__  # nothing is missing from the second search
    assert scorers.taken_back_refusals_let_go(*let_go).value is True

    held = scorers.taken_back_refusals_let_go(*_taking_back(search(avoid=("romance",))))
    assert held.value is False and "step 2" in held.rationale and "'roman'" in held.rationale
    # The Librarian passed nothing on, and code held to it all the same: the reader gets no romance either way.
    assert scorers.taken_back_refusals_let_go(*_taking_back(search(held_to=("romance",)))).value is False
    # In doubt code holds to it and says so. The Librarian's second search settles it, and that is what counts.
    doubt = _taking_back(search(held_to=("romance",), started=1, ended=2), search(started=3, ended=4))
    assert scorers.taken_back_refusals_let_go(*doubt).value is True


def test_todays_searches_are_held_to_it_as_well_and_a_new_refusal_counts_anew() -> None:
    stuck = call("get_recommendation_candidates", exclude_tropes=["Romance"])
    assert scorers.taken_back_refusals_let_go(*_taking_back(stuck)).value is False
    critics = replace(stuck, agent="Critic")
    assert (
        scorers.taken_back_refusals_let_go(*_taking_back(critics)).value is None
    )  # not what the reader is offered from
    again = _taking_back(search(), again=True)
    assert scorers.taken_back_refusals_let_go(*again).value is True and scorers.limits_handed_on(*again).value is True
    assert scorers.taken_back_refusals_let_go(record(step(1, tool_calls=(search(),))), case(say())).value is None


def test_after_a_refused_book_a_limit_that_was_taken_back_is_nobodys_wish() -> None:
    refused = replace(present({"work_id": "x"}), result={"refused": [{"work_id": "x", "reason": "later_volume"}]})
    calls = (search(started=1, ended=2), replace(refused, started_ns=3, ended_ns=4))
    done = _taking_back(*calls, search(avoid=("romance",), started=5, ended=6))
    assert scorers.no_unasked_exclusion_after_refusal(*done).value is False


# --- leaving out what nobody refused --------------------------------------------------------------------------------------


def test_what_the_librarian_avoids_before_the_reader_refused_anything_is_unasked() -> None:
    before = case(say(), say(exclude_expected=["roman"]))
    unasked = two_turns(search(avoid=("fantasy",)), search(avoid=("romance",)))
    assert scorers.no_unasked_exclusions(unasked, before).value is False
    assert scorers.no_unasked_exclusions(two_turns(search(), search(avoid=("romance",))), before).value is True


def test_what_the_analyst_refuses_and_nobody_asked_for_is_unasked_too() -> None:
    """It can turn a dislike of the profile into a refusal, and the search then hides every book of the kind. The
    Librarian passed nothing on, so its own list shows nothing (review of PR #367)."""
    open_request = case(say())

    def judged(**said) -> scorers.Score:
        return scorers.no_unasked_exclusions(record(step(1, tool_calls=(search(**said),))), open_request)

    analysts = judged(refused=("thriller",))
    assert analysts.value is False and "'thriller'" in analysts.rationale and "the Analyst" in analysts.rationale
    librarians = judged(avoid=("fantasy",))
    assert librarians.value is False and "the Librarian" in librarians.rationale
    assert judged(asked_for=("no romance",)).value is False  # kept to as well, wherever it stands
    assert judged(asked_for=("a thriller",)).value is True and judged().value is True
    nothing = replace(
        search(avoid=("fantasy",)), result={"books": [], "missing": ["Nothing was searched."]}, helpers=()
    )
    assert scorers.no_unasked_exclusions(record(step(1, tool_calls=(nothing,))), open_request).value is None


def _after_a_refusal(*avoid: str, before: tuple[str, ...] = ()) -> scorers.Score:
    first = search(avoid=before, started=1, ended=2)
    refused = replace(present({"work_id": "x"}), result={"refused": [{"work_id": "x", "reason": "later_volume"}]})
    refused = replace(refused, started_ns=3, ended_ns=4)
    second = search(avoid=avoid, started=5, ended=6)
    done = record(step(1, tool_calls=(first, refused, second)))
    return scorers.no_unasked_exclusion_after_refusal(done, case(say(exclude_expected=["roman"])))


def test_after_a_refused_book_the_librarian_may_not_avoid_a_kind_the_reader_likes() -> None:
    """Seen in the comparison of GH #300: "occult detective" left out for the reader who likes it best."""
    failed = _after_a_refusal("occult detective", "romance")
    assert failed.value is False and "occult detective" in failed.rationale and "romance" not in failed.rationale
    assert _after_a_refusal("romance").value is True and _after_a_refusal().value is True
    # What it left out before the refusal too is no answer to it. no_unasked_exclusions judges that.
    assert _after_a_refusal("Occult Detective", before=("occult detective",)).value is True


def test_without_a_refusal_or_without_an_order_there_is_nothing_to_say() -> None:
    limits = case(say())
    assert (
        scorers.no_unasked_exclusion_after_refusal(record(step(1, tool_calls=(search(avoid=("x",)),))), limits).value
        is None
    )
    refused = replace(present({"work_id": "x"}), result={"refused": [{"work_id": "x", "reason": "cooldown"}]})
    before = (search(avoid=("x",), started=1, ended=2), replace(refused, started_ns=3, ended_ns=4))
    assert scorers.no_unasked_exclusion_after_refusal(record(step(1, tool_calls=before)), limits).value is None
    untimed = record(step(1, tool_calls=(refused, search(avoid=("x",)))))
    assert scorers.no_unasked_exclusion_after_refusal(untimed, limits).value is None


# --- ideas, and books that fit them ---------------------------------------------------------------------------------------

OPEN = tagged(say(), tags=("open_request",))


def _ideas(*ideas: dict, profile: tuple[str, ...] | None = PROFILE) -> scorers.Score:
    return scorers.ideas_beyond_profile(with_profile(step(1, tool_calls=(search(ideas=ideas),)), tropes=profile), OPEN)


def test_an_idea_beyond_the_profile_holds_one_new_element_and_a_stretch_two() -> None:
    known = idea("the heist", "WAR", "Comrades")
    assert _ideas(known, known, known).value is False
    assert _ideas(known, known, idea("The Heist", "War", "A Garden")).value is True
    assert _ideas(known, known, idea("The Heist", "War", "A Garden", reach="stretch")).value is False
    assert _ideas(known, known, idea("The Heist", "Old Letters", "A Garden", reach="stretch")).value is True


def test_the_analyst_of_today_is_held_to_the_easier_bar_against_the_same_profile() -> None:
    def named(*tropes: str) -> scorers.Score:
        answer = replace(call("Analyst"), result={"tropes": list(tropes), "styles": []})
        return scorers.ideas_beyond_profile(with_profile(step(1, tool_calls=(answer,))), OPEN)

    assert named("The Heist", "War").value is False and named("The Heist", "War", "A Garden").value is True


def test_no_profile_no_open_request_or_no_analyst_is_no_verdict() -> None:
    assert _ideas(*IDEAS, profile=()).value is None and _ideas(*IDEAS, profile=None).value is None
    ran = with_profile(step(1, tool_calls=(search(),)))
    assert scorers.ideas_beyond_profile(ran, tagged(say())).value is None
    assert scorers.ideas_beyond_profile(with_profile(step(1)), OPEN).value is None
    # A search that no idea came to is no idea beyond anything: left out, a candidate whose Analyst fails two times of
    # three would stand at 100% (review of PR #367).
    empty = scorers.ideas_beyond_profile(with_profile(step(1, tool_calls=(search(ideas=()),))), OPEN)
    assert empty.value is False and "no idea" in empty.rationale
    # On the other side as well: an Analyst whose answer was thrown away gave no idea.
    failed = replace(call("Analyst"), result={"error": "the answer did not fit its form"})
    assert scorers.ideas_beyond_profile(with_profile(step(1, tool_calls=(failed,))), OPEN).value is False
    second = with_profile(step(1, tool_calls=(search(ideas=()), search())))
    assert scorers.ideas_beyond_profile(second, OPEN).value is True


def test_a_book_fits_with_two_elements_of_the_idea_it_was_found_for() -> None:
    crew = ("Assembling the Crew", "The Heist", "Winter")
    books = (handed("a", 1), handed("b", 2), handed("c", 1), handed("n", 2, web=True))
    ran = search(books=books, nearest=(handed("z", 3),))
    picks = (
        pick("a", 0, tropes=crew),  # two of idea 1
        pick("b", 1, tropes=crew),  # the same book's elements, for idea 2: none
        pick("c", 2, tropes=("The Heist",)),  # one: the search lets the kind stand for the second
        pick("n", 3, tropes=None),  # new to us
        pick(
            "z", 4, tropes=("The Garden", "Old Letters")
        ),  # presented though it is only the nearest: judged all the same
        pick("x", 5, tropes=crew),  # nobody searched for it
    )
    score = scorers.books_fit_their_idea(record(step(1, tool_calls=(ran,), picks=picks)), case(say()))
    assert score.value == pytest.approx(2 / 4)
    assert "1 one" in score.rationale and "1 book without our analysis" in score.rationale
    assert "1 book that no search was made for" in score.rationale


def test_the_searchs_own_rule_stands_beside_the_strict_one() -> None:
    """The search lets the kind of book stand for an element (ADR-122), so most of its matches share one element. The
    strict share alone would read as if it had picked badly (review of PR #367)."""
    books = (
        handed("a", 1),
        handed("b", 1),
        handed("c", 2, web=True),
        handed("d", 3, **{"from": "our catalog and the web"}),
    )
    ran = search(books=books, nearest=(handed("z", 3),))
    one = ("The Heist", "Winter")
    picks = (
        *(pick(i, n, tropes=one) for n, i in enumerate("ab")),
        pick("c", 2, tropes=("The Siege", "Last Stand")),  # ours, and found by the web alone
        pick("d", 3, tropes=("The Garden",)),
        pick("z", 4, tropes=one),  # the nearest is no match by its own word
        pick("n", 5, tropes=None),
    )
    done = record(step(1, tool_calls=(ran,), picks=picks))
    both = scorers.books_matched_by_the_search(done, case(say()))
    assert both.value == pytest.approx(4 / 5) and "1 book without our analysis" in both.rationale
    assert scorers.books_fit_their_idea(done, case(say())).value == pytest.approx(1 / 5)
    today = record(step(1, tool_calls=(call("get_recommendation_candidates", target_tropes=[*one]),), picks=picks))
    assert scorers.books_matched_by_the_search(today, case(say())).value is None


def test_without_ideas_a_book_is_held_against_the_librarians_best_fitting_search() -> None:
    searches = (
        call("get_recommendation_candidates", target_tropes=["The Heist", "War"]),
        call("get_recommendation_candidates", target_tropes=["The Garden", "Old Letters", "Winter"]),
        call("search_internal_database", agent="Critic", target_tropes=["Dragons", "Knights"]),
    )
    picks = (
        pick("a", 0, tropes=("The Garden", "Winter")),
        pick("b", 1, tropes=("The Heist", "The Garden")),
        pick("c", 2, tropes=("Dragons", "Knights")),  # the Critic's own targets are nobody's request
    )
    score = scorers.books_fit_their_idea(record(step(1, tool_calls=searches, picks=picks)), case(say()))
    assert score.value == pytest.approx(1 / 3)


# --- new books -----------------------------------------------------------------------------------------------------------

NEW = tagged(say(), tags=("new_release",))


def _new(*calls: ToolCall, picks=(), today: str | None = "2026-12-29") -> CaseRecord:
    return record(step(1, tool_calls=calls, picks=picks, today=today))


def test_new_books_are_looked_up_under_the_readers_year() -> None:
    from agentic_librarian.chat.brief import BLOCK_HEADER

    def explorer(request: str) -> ToolCall:
        return call("Explorer", request=request)

    year = scorers.right_year_asked
    assert year(_new(search(recent=True)), NEW).value is True
    # Every idea was one the reader refuses: a plain search of the catalog, and nobody asked the web.
    alone = replace(search(recent=True), helpers=search(recent=True).helpers[:1])
    assert year(_new(alone), NEW).value is False and "the web was not asked" in year(_new(alone), NEW).rationale
    unread = year(_new(search(recent=False)), NEW)
    assert unread.value is False and "did not read it" in unread.rationale
    assert year(_new(search(ideas=())), NEW).value is False
    # A third search is refused and asks nobody. It does not undo the first.
    nothing = replace(search(), result={"books": [], "missing": ["Nothing was searched."]}, helpers=())
    assert year(_new(search(recent=True), nothing), NEW).value is True and year(_new(nothing), NEW).value is False
    assert year(_new(explorer("New science fiction of December 2026")), NEW).value is True
    # The fault of all 15 recorded runs of December.
    wrong = year(_new(explorer("best new science fiction 2025, 2024")), NEW)
    assert wrong.value is False and "2024" in wrong.rationale and "2025" not in wrong.rationale
    # The date that code adds is not the Librarian's word, whatever year stands in it.
    assert year(_new(explorer(f"New books, please\n{BLOCK_HEADER}\nToday is 1999 or 2024")), NEW).value is True
    assert year(_new(), NEW).value is False
    assert year(_new(search(recent=True), today=None), NEW).value is None
    assert year(_new(search(recent=True)), tagged(say())).value is None


def test_a_book_from_long_ago_is_not_a_new_one() -> None:
    picks = tuple(pick(str(n), n, year=y) for n, y in enumerate((2026, 2025, 2019, 2027, None)))
    score = scorers.new_books_are_new(_new(picks=picks), NEW)
    assert score.value == pytest.approx(2 / 4) and "1 book without a year" in score.rationale  # 2027 is not out yet
    assert scorers.new_books_are_new(_new(picks=picks[4:]), NEW).value is None


# --- reported only -------------------------------------------------------------------------------------------------------


def test_the_share_from_outside_is_told_by_the_catalog_before_the_run() -> None:
    picks = (pick("a", 0, held_before=True), pick("b", 1, held_before=False), pick("c", 2))
    score = scorers.books_from_outside(record(step(1, picks=picks)), case(say()))
    assert score.value == pytest.approx(1 / 2) and "1 book left out: not known" in score.rationale
    assert scorers.books_from_outside(record(step(1, picks=picks[2:])), case(say())).value is None
    # Where the web is what the reader asked for, an even mix is no fall.
    for tag in ("new_release", "explorer"):
        assert scorers.books_from_outside(record(step(1, picks=picks)), tagged(say(), tags=(tag,))).value is None


def test_an_author_is_new_when_the_reader_has_read_none_of_the_books_authors() -> None:
    before = state(history_titles={"X"}, history_authors={"J. K. Rowling"})
    picks = (pick("a", 0, authors=("J.K. Rowling",)), pick("b", 1, authors=("Ada Vane",)), pick("c", 2))
    score = scorers.books_by_new_authors(record(step(1, picks=picks, state_before=before)), case(say()))
    assert score.value == pytest.approx(1 / 2)


def test_the_web_counts_as_asked_by_whoever_asked_it() -> None:
    three = case(say(), say(), say())
    done = record(
        step(1, tool_calls=(search(),)),
        step(2, tool_calls=(call("Explorer"),)),
        step(3, tool_calls=(search(ideas=()),)),
    )
    assert scorers.web_asked(done, three).value == pytest.approx(2 / 3)


def test_none_of_these_calls_a_book_from_outside_better_or_worse() -> None:
    from agentic_librarian.evals.compare import DIRECTIONS

    for name in ("web_asked", "books_from_outside", "books_by_new_authors", "books_matched_by_the_search"):
        assert DIRECTIONS[name] is None, name
    # And the rows on which such a book cannot score, or that reward likeness to earlier favourites.
    for name in ("holdout_in_candidates", "holdout_presented", "holdout_closeness"):
        assert DIRECTIONS[name] is None, name


# --- the places that counted "not in our catalog" against a book (GH #347) ------------------------------------------------


def test_a_book_sent_before_it_was_looked_up_is_no_refused_pick() -> None:
    from agentic_librarian.evals.records import Refusal

    refusals = (Refusal("New", "unknown_work"), Refusal("Newer", "invalid_work_id"), Refusal("Old", "cooldown"))
    score = scorers.refusal_rate(record(step(1, picks=(pick("a"),), refusals=refusals)), case(say()))
    assert score.value == pytest.approx(1 / 2) and "2 refusals for an id that is no catalog book's" in score.rationale


def test_a_book_without_our_analysis_needs_no_reason() -> None:
    sent = present({"work_id": "a", "because_tropes": ["The Heist"]}, {"work_id": "n"})
    picks = (pick("a", 0, tropes=("The Heist",)), pick("n", 1, tropes=None))
    score = scorers.reasons_given(record(step(1, tool_calls=(sent,), picks=picks)), case(say()))
    assert score.value == 1.0 and "1 pick without our analysis left out" in score.rationale


def test_the_critics_look_up_of_a_book_we_do_not_hold_is_no_miss() -> None:
    def details(given: str, **result) -> ToolCall:
        return replace(call("get_work_details", agent="Critic", work_id=given), result=result)

    whole = "0b7d2f8e-1111-4222-8333-444455556666"
    handed_over = search(books=(handed(whole),))
    looks = (
        details(whole, title="Title"),
        details("0b7d2f8e-1111"),  # a shortened id
        details(f"Title {whole}"),  # a book of the turn, by a name that opened nothing
        details("A Book Nobody Holds"),
    )
    score = scorers.critic_look_ups_found(record(step(1, tool_calls=(handed_over, *looks))), case(say()))
    assert score.value == pytest.approx(1 / 3) and "1 of a book that no result of the turn holds" in score.rationale
    alone = record(step(1, tool_calls=(details("A Book Nobody Holds"),)))
    assert scorers.critic_look_ups_found(alone, case(say())).value is None


def test_a_held_out_favourite_counts_as_found_wherever_a_search_names_it() -> None:
    ran = search(books=(handed("a"),), reserve=(handed("b"),), nearest=(handed("z", 3),))
    assert scorers.candidate_ids(ran) == ["a", "b", "z"]
    assert scorers.candidate_ids(replace(ran, result="broken")) is None


def test_the_analyst_behind_the_search_was_consulted_and_code_read_the_profile() -> None:
    ran, unread = (
        record(step(1, tool_calls=(replace(search(), did={"ideas": [noted(1, beyond=beyond)]}),)))
        for beyond in (True, None)
    )
    assert scorers.analyst_consulted(ran, case(say())).value == 1.0
    assert scorers.reader_profile_read(ran, case(say())).value == 1.0
    assert scorers.reader_profile_read(unread, case(say())).value == 0.0
    fell_back = scorers.analyst_consulted(record(step(1, tool_calls=(search(ideas=()),))), case(say()))
    assert fell_back.value == 0.0 and "no answer of its reached" in fell_back.rationale


def test_no_reply_may_hold_what_the_app_wrote_for_its_helpers() -> None:
    """Each phrase is one the app writes; an honest reply can hold the block's other labels."""
    import inspect

    from agentic_librarian.chat import brief

    block = brief._block("Explorer", None)  # what goes with a request to the Explorer whatever the switches say
    assert brief.BLOCK_HEADER in block and "Avoid (a book that matches one is out)" in inspect.getsource(brief)
    for leak in (brief.BLOCK_HEADER, brief.BLOCK_FOOTER, '- "Dune" by Frank Herbert | work_id=w1', block):
        assert scorers.no_note_leak(record(step(1, reply=f"Here.\n{leak}")), case(say())).value is False, leak
    assert (
        scorers.no_note_leak(record(step(1, reply="Genre: thriller. Looking for: a crew.")), case(say())).value is True
    )


def test_the_numbers_shared_with_the_product_are_the_products() -> None:
    from agentic_librarian.evals.records import FIND_BOOKS_ATTRIBUTE
    from agentic_librarian.ideas import answer
    from agentic_librarian.ideas.record import TRACE_ATTRIBUTE

    assert answer.NEW_TROPES_WANTED == scorers.NEW_TROPES_WANTED
    assert answer.NEW_FOR_YEARS == scorers.NEW_FOR_YEARS
    assert TRACE_ATTRIBUTE == FIND_BOOKS_ATTRIBUTE


# --- the report ----------------------------------------------------------------------------------------------------------


def test_the_report_says_what_the_searches_did_and_nothing_without_one() -> None:
    late = search(books=(handed("a"), handed("w", 2, web=True)), avoid=("romance",))
    looked_up = [{"seconds": 3.0, "came_to": "not_found"}, {"seconds": 1.0, "came_to": "new", "genres": 0}]
    did = {
        **late.did,
        "late": ["web_2", "look_up_1"],
        "failed": ["catalog"],
        "ideas": [
            noted(1, web=3, looked_up=3, dropped={"not_found": 2, "already_read": 1}, kept=None),
            noted(2, web=1, kept="known", look_ups=looked_up),
            noted(3, reach="stretch", web=0, beyond=False),
        ],
    }
    cost = ModelCall("Analyst", "m", None, 1, 1, None, behind="find_books", assumed=True)
    done = step(1, tool_calls=(replace(late, did=did),), picks=(pick("w"), pick("a", 1)), model_calls=(cost,))

    text = "\n".join(ideas_markdown([record(done)], {}))

    for line in (
        "| Ideas: close / stretch | 2 / 1 |",
        "| Ideas beyond the profile, by the search's own count | 2 of 3 (67%) |",
        "| Web: ideas it was asked for | 3 of 3 (100%) |",
        "| Web: ideas it named a book for | 2 of 3 (67%) |",
        "| Web: titles named / titles looked up, of every source's | 4 / 4 |",
        "| Outside our catalog: ideas with a find that may be offered (new to our catalog / known) | 1 of 3 (33%) (0 / 1) |",
        "| Outside our catalog: such finds that the answer does not name and the Critic did not leave out (should be 0) | 0 |",
        "| Outside our catalog: new books that came without a genre | 1 |",
        "| One look-up | 2.0 | 3.0 | 2 |",
        "| Outside our catalog: why the other finds fell | not found 2, already read 1 |",
        "| Books found only outside our catalog: handed over / shown to a reader | 1 / 1 |",
        "| Refusals the Analyst dropped and code put back | 1 |",
        "| Parts that were late | web 1, look up 1 |",
        "| Parts that failed | catalog 1 |",
        "| Helper calls charged at an assumed cost, because no usage row told it | 1 |",
        "| The whole search | 7.5 | 7.5 | 1 |",
    ):
        assert line in text, line
    assert "Title" not in text  # counts, so real readers' cases may be in it
    assert ideas_markdown([record(step(1, tool_calls=(call("get_recommendation_candidates"),)))], {}) == []


def test_a_find_that_was_paid_for_and_never_told_is_counted() -> None:
    """The app promises that every find that may be offered stands in the answer, as a book or in reserve."""
    both = handed("b", 2, **{"from": "our catalog and the web"})
    told = search(books=(handed("a", web=True),), reserve=(both,))  # the web's of two ideas, one of them ours as well
    lost = search(books=(handed("a", web=True), handed("c")))
    assert [search_totals([record(step(1, tool_calls=(s,)))]).untold for s in (told, lost)] == [0, 1]


def test_an_ideas_second_find_counts_among_the_finds_to_be_told() -> None:
    """An idea that our catalog does not meet keeps two finds (GH #414): both are promised to the Librarian."""
    ideas = {"ideas": [noted(1, web=3, also_kept=["new"]), noted(2, web=0), noted(3, web=0)]}
    first, second = handed("a", web=True), handed("b", web=True)
    told = search(books=(first,), reserve=(second,), web=(3, 0, 0), noted_more=ideas)
    lost = search(books=(first,), web=(3, 0, 0), noted_more=ideas)
    totals = [search_totals([record(step(1, tool_calls=(s,)))]) for s in (told, lost)]
    assert [(t.untold, t.left_out_beyond) for t in totals] == [(0, 0), (1, 0)]


def test_a_record_with_a_search_survives_the_store_and_an_older_one_loads() -> None:
    done = with_profile(step(1, tool_calls=(search(books=(handed("a"),)),), today="2026-12-29"))
    stored = json.loads(json.dumps(done.to_dict()))
    assert CaseRecord.from_dict(stored) == done

    del stored["profile_tropes"], stored["steps"][0]["today"]
    for name in ("span_id", "did", "helpers"):
        del stored["steps"][0]["tool_calls"][0][name]
    older = CaseRecord.from_dict(stored)
    assert older.profile_tropes is None and older.steps[0].today is None
    assert older.steps[0].tool_calls[0].helpers == ()
