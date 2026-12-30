"""The judge question "does each book fit what it was found for?" (GH #418): what it is shown, how it answers, what is kept.

No model is called: the pieces either side of the judge call, and the judge pass with a fake judge on a throwaway
MLflow store. Every reader text is made up.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agentic_librarian.evals import labels, review, rubrics
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord, StepRecord, ToolCall
from agentic_librarian.evals.rubrics import (
    FoundFor,
    Rubric,
    UnreadableVerdict,
    build_prompt,
    found_for,
    judge_input,
    load_rubrics,
    parse_verdict,
    prepare_judge_call,
)
from test.unit.idea_records import IDEAS, handed, search
from test.unit.test_evals_scorers import call, pick, step

_REPO = Path(__file__).resolve().parents[2]
NAME = "books_fit_idea"


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """One throwaway sqlite tracking store for the module, MLflow's process-wide settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    try:
        yield f"sqlite:///{(tmp_path_factory.mktemp('mlflow') / 'mlflow.db').as_posix()}"
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


@pytest.fixture()
def experiment(store: str, tmp_path: Path, request: pytest.FixtureRequest) -> str:
    """A fresh experiment in the module's store, set as the tracking target."""
    import mlflow

    mlflow.set_tracking_uri(store)
    return mlflow.create_experiment(request.node.name, artifact_location=(tmp_path / "artifacts").as_uri())


def _rubric() -> Rubric:
    return load_rubrics(_REPO / "evals" / "rubrics")[NAME]


def _case(*moves: str, reader: str = "cosy_detective") -> Case:
    return Case.model_validate(
        {
            "id": "c-fit",
            "reader": reader,
            "steps": [{"say": f"s{i}", "expect": {"move": m}} for i, m in enumerate(moves, 1)],
        }
    )


def _record(*steps: StepRecord, reader: str = "cosy_detective") -> CaseRecord:
    return CaseRecord(case_id="c-fit", reader=reader, steps=steps)


def _candidates(*ids: str, **args: object) -> ToolCall:
    """A catalog search of today's Librarian, with the rows it returned."""
    return replace(
        call("get_recommendation_candidates", **args),
        result={"candidates": [{"id": i, "title": f"Title {i}"} for i in ids]},
    )


def _book(work_id: str, position: int = 0, **kw: object) -> object:
    return pick(
        work_id,
        position,
        authors=("Ada Fenwick",),
        description=f"The description of {work_id}.",
        justification=f"Why {work_id}.",
        **kw,
    )


# --- the rubric file ------------------------------------------------------------------------------------------------


def test_the_rubric_asks_of_recommend_steps_and_is_shown_the_books_their_descriptions_and_what_they_were_found_for() -> (
    None
):
    rubric = _rubric()
    assert rubric.version == 1 and rubric.applies_to == ["recommend"]
    assert rubric.needs == ["picks", "description", "found_for"]
    # Never the reader: whether a book fits its idea is not whether it suits the reader.
    assert "reader_profile" not in rubric.needs
    text = rubric.instructions.lower()
    for words in ("cannot_tell", "more than half", "length", "tone", "confidence", "own knowledge", "stretch"):
        assert words in text, words
    # The review of PR #428: the story elements and what to avoid are the test on both sides; kind, genre and style are
    # context; the reason alone is no evidence; a shelf label names nothing.
    for words in ("context only", "never evidence by itself", "only the reason claims", "shelf label", "fiction"):
        assert words in text, words
    for gone in ("of the kind of book named", "another kind of book"):
        assert gone not in text, gone


def test_what_a_book_was_found_for_goes_with_the_books() -> None:
    with pytest.raises(ValueError, match="found_for"):
        Rubric(
            name="x",
            version=1,
            question="Q?",
            instructions="I.",
            applies_to=["recommend"],
            needs=["found_for"],
            sha256="0" * 64,
        )


# --- which search a book came from ----------------------------------------------------------------------------------


def test_a_book_of_the_new_cycle_is_found_for_the_idea_that_handed_it_over() -> None:
    ran = search(
        avoid=("romance",),
        books=(handed("a", 3), handed("b", 1)),
        reserve=(handed("c", 2),),
        nearest=({"work_id": "d", "title": "Title d", "idea": 2},),
    )
    linked = found_for(step(1, tool_calls=(ran,)))

    garden = IDEAS[2]
    assert linked["a"] == (
        FoundFor(
            source="idea",
            idea=3,
            reach="stretch",
            kind=garden["kind"],
            what=garden["book_like"],
            tropes=("The Garden", "Old Letters", "A Late Friendship"),
            genres=(),
            styles=(),
            avoid=("romance",),
        ),
    )
    assert linked["b"][0].idea == 1 and linked["b"][0].reach == "close"
    # In reserve, and nearest to an idea that found nothing: still found for that idea.
    assert linked["c"][0].idea == 2 and linked["d"][0].idea == 2


def test_a_book_of_todays_librarian_is_found_for_the_catalog_search_that_returned_it() -> None:
    searched = _candidates(
        "a",
        "b",
        target_tropes=["Heist", "Found Family"],
        target_genres=["Fantasy"],
        target_styles=["Fast-Paced"],
        exclude_tropes=["Love Triangle"],
        exclude_styles=["Grim"],
    )
    linked = found_for(step(1, tool_calls=(searched,)))
    assert linked["a"] == (
        FoundFor(
            source="search",
            idea=None,
            reach=None,
            kind=None,
            what=None,
            tropes=("Heist", "Found Family"),
            genres=("Fantasy",),
            styles=("Fast-Paced",),
            avoid=("Love Triangle", "Grim"),
        ),
    )
    assert set(linked) == {"a", "b"}


def test_a_book_from_no_search_of_the_step_is_found_for_nothing_and_never_guessed() -> None:
    # Searched in an earlier step, a search whose arguments cannot be read, one that asked for nothing, the Analyst's.
    unread = replace(_candidates("b"), args={"_raw": "{"})
    empty = _candidates("c")
    other = replace(_candidates("d", target_tropes=["Heist"]), agent="Analyst")
    linked = found_for(step(1, tool_calls=(unread, empty, other)))
    assert linked == {}


def test_a_book_handed_over_by_an_idea_is_held_to_the_idea_and_not_to_a_catalog_search_beside_it() -> None:
    both = (search(books=(handed("a", 1),)), _candidates("a", target_tropes=["Heist"]))
    (only,) = found_for(step(1, tool_calls=both))["a"]
    assert only.source == "idea"


def test_an_idea_numbered_past_the_answer_links_nothing() -> None:
    assert found_for(step(1, tool_calls=(search(books=(handed("a", 7),)),))) == {}


# --- what the judge is shown ----------------------------------------------------------------------------------------


def _new_cycle_record() -> CaseRecord:
    ran = search(avoid=("gore",), books=(handed("a", 1), handed("b", 3)))
    return _record(
        step(1, text="A heist, please.", reply="Here are two.", tool_calls=(ran,), picks=(_book("a"), _book("b", 1))),
        step(2, text="And one more?", reply="One more.", picks=(_book("z"),)),
    )


def test_the_judge_is_shown_each_book_with_its_id_its_description_and_the_idea_it_was_found_for() -> None:
    rubric = _rubric()
    data = judge_input(_new_cycle_record(), _case("recommend", "recommend"), rubric, {}, "send")
    assert data is not None and data.reader_profile is None
    first, second = data.steps
    # Step 2's only book came from no search at all: shown, not asked about, and the step is context.
    assert first.judged and not second.judged
    a, b = first.picks
    assert (a.book_id, b.book_id, second.picks[0].book_id) == ("1.1", "1.2", None)
    assert (a.not_asked, second.picks[0].not_asked) == (None, "no_search")
    assert a.description == "The description of a." and a.reasons == "Why a."
    assert a.found_for is not None and a.found_for[0].idea == 1 and a.found_for[0].avoid == ("gore",)
    assert second.picks[0].found_for == ()

    prompt = build_prompt(rubric, data)
    assert "Reader profile" not in prompt
    heist = IDEAS[0]
    # The id and what it was found for come first, the story elements and what to avoid before the context.
    assert (
        "  1. Title a, by Ada Fenwick\n"
        "     Book id: 1.1\n"
        "     Found for: idea 1 of its search, a close idea\n"
        "       Story elements: The Heist; Assembling the Crew; The Masquerade\n"
        "       To avoid: gore\n"
        f"       Kind of book (context): {heist['kind']}\n"
        f"       What makes it special (context): {heist['book_like']}\n"
    ) in prompt
    assert "a stretch idea" in prompt  # book b, idea 3
    assert "     Not asked about: no search handed this book over (an agent asked directly, say)" in prompt
    assert "     Description stored: The description of a." in prompt
    assert '"books"' in prompt and "Book ids to answer for: 1.1, 1.2" in prompt


def test_todays_librarian_is_asked_the_same_question_about_its_catalog_search() -> None:
    searched = _candidates("a", target_tropes=["Heist", "Found Family", "Masquerade"], exclude_tropes=["Gore"])
    record = _record(step(1, tool_calls=(searched,), picks=(_book("a"),)))
    prompt = build_prompt(_rubric(), judge_input(record, _case("recommend"), _rubric(), {}, "send"))
    assert (
        "     Found for: a search of the catalog\n"
        "       Story elements looked for: Heist; Found Family; Masquerade\n"
        "       To leave out: Gore\n"
        "       Genres looked for (context): none named\n"
        "       Style looked for (context): none named"
    ) in prompt


def test_each_side_is_shown_only_what_the_librarian_asked_its_search_to_avoid() -> None:
    # The new side's search went by more than the Librarian asked (a refusal code carried over, the Analyst's reading,
    # a wish that refuses): none of that is sent, as the base side sends only the call's own exclusions.
    ran = search(avoid=("gore",), refused=("romance",), held_to=("gore", "romance", "war"), books=(handed("a", 1),))
    (target,) = found_for(step(1, tool_calls=(ran,)))["a"]
    assert target.avoid == ("gore",)


@pytest.mark.parametrize(
    "args",
    [
        {"target_genres": ["Fantasy"]},
        {"target_styles": ["Fast-Paced"]},
        {"target_genres": ["Fantasy"], "exclude_tropes": ["Gore"]},
    ],
)
def test_a_genre_or_style_search_names_no_story_element_so_its_books_are_not_applicable(args: dict) -> None:
    record = _record(step(1, tool_calls=(_candidates("a", **args),), picks=(_book("a"),)))
    data = judge_input(record, _case("recommend"), _rubric(), {}, "send")
    assert data is not None and not data.judged
    (book,) = data.steps[0].picks
    assert (book.book_id, book.not_asked, book.found_for) == (None, "no_elements", ())
    assert prepare_judge_call(record, _case("recommend"), _rubric(), {}, "send").outcome == "not_checkable"


def test_an_idea_with_no_story_element_gives_nothing_to_judge() -> None:
    bare = {"reach": "close", "kind": "heist novel", "book_like": "A heist.", "why": "x", "tropes": []}
    ran = search(ideas=(bare, *IDEAS[1:]), books=(handed("a", 1), handed("b", 2)))
    linked = found_for(step(1, tool_calls=(ran,)))
    assert "a" not in linked and linked["b"][0].idea == 2


def test_a_book_found_by_a_search_of_an_earlier_step_is_not_applicable_and_says_so() -> None:
    first = step(1, tool_calls=(search(books=(handed("a", 1),)),), picks=(_book("a"),))
    again = step(2, text="Tell me more", picks=(_book("a"),))
    data = judge_input(_record(first, again), _case("recommend", "recommend"), _rubric(), {}, "send")
    assert data is not None
    assert data.steps[1].picks[0].not_asked == "earlier" and not data.steps[1].judged
    assert "a search of an earlier step found it, not one of this step" in build_prompt(_rubric(), data)


def test_a_book_at_a_step_the_question_is_not_about_gets_no_id() -> None:
    # A clarify step that presents a book from a search: no id, so the judge is never shown an id it is not asked for.
    ran = search(books=(handed("a", 1),))
    clarifying = step(1, tool_calls=(ran,), picks=(_book("a"),))
    asked = step(2, tool_calls=(search(books=(handed("b", 1),)),), picks=(_book("b"),))
    data = judge_input(_record(clarifying, asked), _case("clarify", "recommend"), _rubric(), {}, "send")
    assert data is not None
    (context,) = data.steps[0].picks
    assert (context.book_id, context.found_for, context.not_asked) == (None, None, None)
    prompt = build_prompt(_rubric(), data)
    assert "Book id: 1.1" not in prompt and "Book ids to answer for: 2.1" in prompt
    assert prompt.count("Found for:") == 1


def test_a_case_whose_books_came_from_no_search_makes_no_call() -> None:
    record = _record(step(1, picks=(_book("a"),)))
    assert prepare_judge_call(record, _case("recommend"), _rubric(), {}, "send").outcome == "not_checkable"


def test_the_other_rubrics_are_shown_nothing_new() -> None:
    plain = Rubric(
        name="x",
        version=1,
        question="Q?",
        instructions="I.",
        applies_to=["recommend"],
        needs=["picks"],
        sha256="0" * 64,
    )
    data = judge_input(_new_cycle_record(), _case("recommend", "recommend"), plain, {}, "send")
    assert data is not None
    assert all(p.book_id is None and p.found_for is None for s in data.steps for p in s.picks)
    # Every recommend step is judged for them, as before.
    assert all(s.judged for s in data.steps)
    prompt = build_prompt(plain, data)
    assert "Book id" not in prompt and "Found for" not in prompt and '"books"' not in prompt


# --- the answer -----------------------------------------------------------------------------------------------------


def _answer(books: object, verdict: str = "no", **more: object) -> str:
    import json

    return "Thinking.\n" + json.dumps({"books": books, "verdict": verdict, "reason": "Book 1.2 is a cookbook.", **more})


def test_a_per_book_answer_is_read_book_by_book() -> None:
    verdict = parse_verdict(_answer({"1.1": "yes", "1.2": "no", "2.1": "cannot_tell"}), books=("1.1", "1.2", "2.1"))
    assert verdict.value is False and verdict.reason == "Book 1.2 is a cookbook."
    assert verdict.books == (("1.1", True), ("1.2", False), ("2.1", None))
    assert parse_verdict(_answer({"1.1": "yes"}, "yes"), books=("1.1",)).value is True
    assert (
        parse_verdict(_answer({"1.1": "yes", "1.2": "cannot_tell"}, "cannot_tell"), books=("1.1", "1.2")).value is None
    )


@pytest.mark.parametrize(
    ("books", "verdict", "problem"),
    [
        ({"1.1": "yes"}, "yes", "every book"),  # 1.2 missing
        ({"1.1": "yes", "1.2": "yes", "9.9": "no"}, "yes", "every book"),  # one not asked about
        ({"1.1": "yes", "1.2": "maybe"}, "yes", "book's verdict"),
        ({"1.1": "yes", "1.2": "no"}, "yes", "does not follow"),  # the whole must follow from the books
        ({"1.1": "yes", "1.2": "cannot_tell"}, "no", "does not follow"),
        (["yes", "no"], "no", "'books'"),
    ],
)
def test_a_malformed_list_of_books_is_an_unreadable_answer_never_a_pass(
    books: object, verdict: str, problem: str
) -> None:
    with pytest.raises(UnreadableVerdict, match=problem):
        parse_verdict(_answer(books, verdict), books=("1.1", "1.2"))


def test_a_per_book_answer_without_its_books_is_unreadable_and_the_plain_answer_keeps_its_rule() -> None:
    with pytest.raises(UnreadableVerdict):
        parse_verdict('{"verdict": "yes", "reason": "ok"}', books=("1.1",))
    with pytest.raises(UnreadableVerdict):
        parse_verdict(_answer({"1.1": "yes"}, "yes"))  # a plain rubric's answer may not carry books
    assert parse_verdict('{"verdict": "yes", "reason": "ok"}').books is None


# --- the owner's screen ---------------------------------------------------------------------------------------------


def test_the_owner_is_asked_about_one_marked_book_in_plain_words() -> None:
    question = labels.owner_question(NAME)
    assert len(question) <= labels.INSTRUCTION_MAX
    for words in (
        "one book",
        labels.STAR,
        "found for",
        "more than half",
        "cannot tell",
        "own knowledge",
        "reason sent alone",
    ):
        assert words.lower() in question.lower(), words
    assert labels.owner_name(NAME) == "Books fit what they were found for"


def _long_record(books: int) -> CaseRecord:
    """One recommend step with ``books`` books from one search, each with a 2,000-character description."""
    ids = [f"w{n}" for n in range(books)]
    ran = search(avoid=("gore",), books=tuple(handed(i, 1 + n % 3) for n, i in enumerate(ids)))
    picks = tuple(
        pick(i, n, authors=("Ada Fenwick",), justification=f"Why {i}.", description=f"{i} " + "x" * 2_100)
        for n, i in enumerate(ids)
    )
    return _record(step(1, text="Six heists?", reply="Here they are.", tool_calls=(ran,), picks=picks))


@pytest.mark.parametrize("books", [3, 6])
def test_the_view_comes_in_parts_none_cut_and_every_book_is_whole(books: int) -> None:
    # The review's shapes: three books of 2,000-character descriptions made 8,582 characters in one tag, six kept 2.
    rubric = _rubric()
    data = judge_input(_long_record(books), _case("recommend"), rubric, {}, "send")
    star = rubrics.starred_book("tr-0001", rubrics.asked_books(data))
    parts = labels.review_view_parts(rubric, data, star)
    assert not any(part.endswith(labels.VIEW_CUT_NOTE) for part in parts)
    assert len(parts) == 2 + books  # the head, the one step, one description each
    text = "\n".join(parts)
    for n in range(books):
        assert f"- Book id: 1.{n + 1}" in text and f"### Step 1, book {n + 1}" in text
        assert f"w{n} " + "x" * 1_990 in text  # the description (cut at 2,000 as the judge got it), whole
    assert text.count(labels.STAR) == 3  # the head, the book's line, its description's heading
    assert f"book {star}" in parts[0] and "profile" not in text.lower()
    # Within the step, each book's id and what it was found for stand before its reason; no description is there.
    step_part = parts[1]
    assert step_part.index("- Book id: 1.1") < step_part.index("- Found for: idea") < step_part.index("- Reasons sent")
    assert "x" * 100 not in step_part
    assert [labels.review_part_tag(NAME, n) for n in (1, 2, 12)] == [
        "eval.review.books_fit_idea",
        "eval.review.books_fit_idea.02",
        "eval.review.books_fit_idea.12",
    ]


def test_a_part_longer_than_a_tag_serves_is_split_into_more_tags_never_cut() -> None:
    rubric = _rubric()
    data = judge_input(_long_record(3), _case("recommend"), rubric, {}, "send")
    parts = labels.review_view_parts(rubric, data, None)
    values = labels.review_tag_values(parts, limit=1_500)
    assert len(values) > len(parts) and all(len(value) < 1_500 for value in values)
    assert "".join(values) == "".join(parts)


def test_the_marked_book_is_chosen_by_the_trace_alone_whatever_the_order() -> None:
    ids = ["2.1", "1.10", "1.2", "1.1"]
    assert rubrics.starred_book("tr-x", ids) == rubrics.starred_book("tr-x", list(reversed(ids)))
    assert rubrics.starred_book("tr-x", ids) in ids and rubrics.starred_book("tr-x", []) is None
    assert len({rubrics.starred_book(f"tr-{n}", ids) for n in range(40)}) == 4  # every book can be chosen


def test_agreement_compares_the_label_with_the_marked_books_verdict_not_the_cases() -> None:
    from agentic_librarian.evals.report import CaseResult

    name = f"judge.{NAME}"
    books = {"1.1": True, "1.2": False, "1.3": True}
    # A trace whose marked book is 1.2, judged no, in a case whose whole verdict is also no; and one marked 1.1 (yes).
    no_trace = next(f"tr-{n}" for n in range(200) if rubrics.starred_book(f"tr-{n}", books) == "1.2")
    yes_trace = next(f"tr-{n}" for n in range(200) if rubrics.starred_book(f"tr-{n}", books) == "1.1")

    def labelled(trace: str, label: bool | None) -> object:
        return CaseResult(
            case=_case("recommend"),
            record=None,
            scores={name: False},
            labels={name: label},
            trace_id=trace,
            judge_books={name: books},
        )

    assert labels.compared_verdict(labelled(yes_trace, True), name) == (True, True)
    # The owner says yes to the marked book 1.1: that agrees, although the case's verdict is no.
    agreement = labels.agreement_by_name([labelled(yes_trace, True), labelled(no_trace, True)])[name]
    assert (agreement.labelled, agreement.agreed, agreement.confusion) == (2, 1, {(True, True): 1, (True, False): 1})
    # A verdict of this question without readable books has no verdict for the marked book: never the case's instead.
    bare = CaseResult(case=_case("recommend"), record=None, scores={name: True}, labels={name: True}, trace_id="t")
    assert labels.compared_verdict(bare, name) == (False, None)
    counted = labels.agreement_by_name([bare])[name]
    assert (counted.no_verdict, counted.labelled) == (1, 0)
    # Another question's verdict is compared as a case, as before.
    other = CaseResult(
        case=_case("recommend"), record=None, scores={"judge.x": True}, labels={"judge.x": True}, trace_id="t"
    )
    assert labels.compared_verdict(other, "judge.x") == (True, True)


def test_the_questions_asked_book_by_book_are_named_as_the_rubric_files_say() -> None:
    files = load_rubrics(_REPO / "evals" / "rubrics")
    assert {name for name, rubric in files.items() if "found_for" in rubric.needs} == rubrics.BOOK_BY_BOOK


def test_the_evidence_span_keeps_what_each_book_was_found_for() -> None:
    from agentic_librarian.evals import evidence

    rubric = _rubric()
    data = judge_input(_new_cycle_record(), _case("recommend", "recommend"), rubric, {}, "send")
    assert data is not None
    assert evidence.input_from_dict(evidence.input_to_dict(data)) == data
    built = evidence.build_evidence(_new_cycle_record(), _case("recommend", "recommend"), {NAME: rubric}, {}, "send")
    assert built["format"] == 4 and evidence.matches_judge(built, NAME, data)
    assert "Found for: idea 1 of its search" in built["conversation"]
    assert "what each book was found for" in built["questions"]
    # An input written before the field existed reads back with nothing found for.
    old = evidence.input_to_dict(data)
    for raw in old["steps"][0]["picks"]:
        raw.pop("found_for")
        raw.pop("book_id")
    assert all(p.found_for is None for p in evidence.input_from_dict(old).steps[0].picks)


# --- the judge pass -------------------------------------------------------------------------------------------------


def test_the_pass_asks_once_per_case_and_keeps_each_books_verdict_on_the_feedback(experiment: str) -> None:
    from test.unit.test_evals_judging import FakeClock, FakeJudge, _feedback, _judge, _log_run

    fitting = _case("recommend", "recommend")
    unlinked = Case.model_validate({**_case("recommend").model_dump(), "id": "c-none"})
    run_id = _log_run(
        experiment,
        [(fitting, _new_cycle_record()), (unlinked, replace(_record(step(1, picks=(_book("q"),))), case_id="c-none"))],
    )
    answer = '{"books": {"1.1": "yes", "1.2": "cannot_tell"}, "verdict": "cannot_tell", "reason": "1.2 says little."}'
    clock = FakeClock()
    client = FakeJudge(answer, clock)

    summary = _judge([run_id], [_rubric()], client, clock)

    # One call for the case whose books came from a search; none for the case whose book came from none.
    (prompt,) = client.prompts
    assert "Book ids to answer for: 1.1, 1.2" in prompt
    found = _feedback(run_id)
    assert found["c-none"] == []
    (feedback,) = found["c-fit"]
    assert feedback.name == f"judge.{NAME}" and feedback.feedback.value is None
    assert feedback.metadata["books"] == "1.1=yes;1.2=cannot_tell"
    assert feedback.metadata["steps"] == "1"
    counts = summary.rubrics[NAME]
    assert (counts.judged, counts.cannot_tell, counts.not_checkable) == (1, 1, 1)
    assert (counts.book_yes, counts.book_no, counts.book_cannot_tell) == (1, 0, 1)
    assert "books: yes 1, no 0, cannot tell 1" in counts.line(NAME)


def test_an_answer_that_skips_a_book_is_retried_then_an_error_never_a_verdict(experiment: str) -> None:
    from test.unit.test_evals_judging import FakeClock, FakeJudge, _feedback, _judge, _log_run

    run_id = _log_run(experiment, [(_case("recommend", "recommend"), _new_cycle_record())])
    clock = FakeClock()
    client = FakeJudge('{"books": {"1.1": "yes"}, "verdict": "yes", "reason": "Fine."}', clock)
    summary = _judge([run_id], [_rubric()], client, clock)
    (feedback,) = _feedback(run_id)["c-fit"]
    assert feedback.feedback.error is not None and feedback.feedback.value is None
    assert "books" not in feedback.metadata
    assert len(client.prompts) == 3 and summary.rubrics[NAME].errors == 1


# --- the report: a share of books, never without its counts --------------------------------------------------------


def test_book_verdicts_are_read_from_the_feedback_and_a_malformed_list_reads_as_none() -> None:
    from agentic_librarian.evals.verdicts import book_verdicts

    assert book_verdicts("1.1=yes;1.2=no;2.1=cannot_tell") == {"1.1": True, "1.2": False, "2.1": None}
    for broken in ("", "1.1=maybe", "1.1", "1.1=yes;1.1=no", None):
        assert book_verdicts(broken) is None, broken


def _fit_result(record: CaseRecord, books: dict[str, bool | None] | None, case: Case | None = None) -> object:
    from agentic_librarian.evals.report import CaseResult

    name = f"judge.{NAME}"
    whole = None if books is None else rubrics_whole(books)
    return CaseResult(
        case=case or _case("recommend", "recommend"),
        record=record,
        scores={} if books is None else {name: whole},
        judge_books={} if books is None else {name: books},
    )


def rubrics_whole(books: dict[str, bool | None]) -> bool | None:
    from agentic_librarian.evals.rubrics import whole_verdict

    return whole_verdict(list(books.values()))


def _summary(*results: object) -> object:
    from agentic_librarian.evals.report import RepeatResult, summarise_repeats
    from test.unit.test_evals_report import PARAMS, PRICES

    return summarise_repeats([RepeatResult("run-1", PARAMS, {}, tuple(results))], PRICES)


def _later_record() -> CaseRecord:
    """Four steps: an errored one, one asking about two books (one from a search with no story element), one asking
    about three (looked for with three, two and one story elements), and one whose book came from no search."""
    first = step(1, error="RuntimeError: boom", error_kind="crashed")
    second = step(
        2,
        tool_calls=(search(books=(handed("a", 1),)), _candidates("g", target_genres=["Fantasy"])),
        picks=(_book("a"), _book("g", 1)),
    )
    third = step(
        3,
        tool_calls=(
            _candidates("b", target_tropes=["Heist", "Found Family", "Masquerade"]),
            _candidates("c", target_tropes=["Heist", "Found Family"]),
            _candidates("d", target_tropes=["Heist"]),
        ),
        picks=(_book("b"), _book("c", 1), _book("d", 2)),
    )
    fourth = step(4, picks=(_book("e"),))
    return _record(first, second, third, fourth)


def _later_case() -> Case:
    return _case("recommend", "recommend", "recommend", "recommend")


def test_the_report_counts_books_at_later_steps_left_out_steps_and_each_reason_apart() -> None:
    judged = _fit_result(_later_record(), {"2.1": True, "3.1": False, "3.2": True, "3.3": None}, _later_case())
    waiting = _fit_result(_later_record(), None, _later_case())
    fit = _summary(judged, waiting).book_fit

    # Per record: 6 books at recommend steps that ran (step 1 errored: left out); 5 at steps asked about.
    assert (fit.presented, fit.at_judged_steps) == (12, 10)
    assert (fit.yes, fit.no, fit.cannot_tell, fit.judged, fit.not_judged) == (2, 1, 1, 4, 4)
    assert fit.not_applicable == {"no_elements": 2, "no_search": 2}
    assert fit.by_elements == {3: 4, 2: 2, 1: 2}
    assert (fit.share, fit.share_of_all, fit.share_of_presented) == (0.5, 0.2, 2 / 12)
    assert fit.share_decided == 2 / 3
    assert fit.per_case == {"c-fit": (0.5,)}


def test_the_report_prints_every_row_with_its_count_and_says_what_a_gap_means() -> None:
    from agentic_librarian.evals.report import BOOK_FIT_NOISE, to_markdown

    judged = _fit_result(_later_record(), {"2.1": True, "3.1": False, "3.2": True, "3.3": None}, _later_case())
    text = to_markdown(_summary(judged))
    for row in (
        "| Books judged fit (fit / judged) | 2 of 4 (50.0%) |",
        "| Fit among the books decided (yes of yes + no) | 2 of 3 (66.7%) |",
        "| Books judged fit, of all books at the steps asked about (not asked, not judged and cannot tell count as"
        " not fitting) | 2 of 5 (40.0%) |",
        "| Fit of all books presented at recommend steps (every book not judged yes counts as not fitting) | 2 of 6"
        " (33.3%) |",
        "| Judged not to fit | 1 |",
        "| Could not be told (counted as not fitting) | 1 |",
        "| Not judged yet (no counting verdict, or it errored) | 0 |",
        "| Not applicable: found by a search of an earlier step | 0 |",
        "| Not applicable: from no search at all (an agent asked directly, such as the Explorer) | 1 |",
        "| Not applicable: from a search or idea that looked for no story element | 1 |",
        "| Books asked about, looked for with 1 story element | 1 |",
        "| Books asked about, looked for with 2 story elements | 1 |",
        "| Books asked about, looked for with 3 or more story elements | 2 |",
        "| Books presented at recommend steps | 6 |",
    ):
        assert row in text, row
    assert BOOK_FIT_NOISE in text and "one marked book of a case each" in text


def test_a_report_with_no_book_judged_says_nothing_of_it() -> None:
    from agentic_librarian.evals.report import to_markdown

    assert "Books fit what they were found for" not in to_markdown(_summary(_fit_result(_new_cycle_record(), None)))


def test_the_pass_and_the_report_agree_end_to_end(experiment: str) -> None:
    from agentic_librarian.evals import report
    from agentic_librarian.evals.verdicts import JudgeContext
    from test.unit.test_evals_judging import MODEL, FakeClock, FakeJudge, _judge, _log_run
    from test.unit.test_evals_report import PRICES

    run_id = _log_run(experiment, [(_case("recommend", "recommend"), _new_cycle_record())])
    clock = FakeClock()
    answer = '{"books": {"1.1": "yes", "1.2": "no"}, "verdict": "no", "reason": "1.2 is no heist."}'
    _judge([run_id], [_rubric()], FakeJudge(answer, clock), clock)

    repeat = report.read_repeat(run_id, JudgeContext({NAME: _rubric()}, MODEL))
    (result,) = repeat.cases
    assert result.judge_books == {f"judge.{NAME}": {"1.1": True, "1.2": False}}
    assert result.scores[f"judge.{NAME}"] is False
    fit = report.summarise_repeats([repeat], PRICES).book_fit
    assert (fit.yes, fit.no, fit.not_applicable, fit.not_judged) == (1, 1, {"no_search": 1}, 0)


def test_the_label_views_are_written_in_tags_each_served_whole_and_the_long_trace_is_kept(experiment: str) -> None:
    import mlflow

    from test.unit.test_evals_judging import FakeClock, FakeJudge, _judge, _log_run

    six = _case("recommend")
    loud = Case.model_validate({**_case("recommend").model_dump(), "id": "c-loud"})
    shouting = replace(_long_record(3), case_id="c-loud")
    shouting = replace(shouting, steps=(replace(shouting.steps[0], reply="y" * 9_000),))
    run_id = _log_run(experiment, [(six, _long_record(6)), (loud, shouting)])
    clock = FakeClock()

    def answer(prompt: str) -> str:
        ids = prompt.rsplit("Book ids to answer for: ", 1)[1].split(", ")
        books = ", ".join(f'"{i.strip()}": "yes"' for i in ids)
        return '{"books": {' + books + '}, "verdict": "yes", "reason": "All fit."}'

    _judge([run_id], [_rubric()], FakeJudge(answer, clock), clock)
    from mlflow import MlflowClient

    traces = mlflow.search_traces(locations=[mlflow.get_run(run_id).info.experiment_id], return_type="list")
    for trace in traces:  # a view written earlier in more parts
        MlflowClient().set_trace_tag(trace.info.trace_id, labels.review_part_tag(NAME, 20), "stale")
    views = labels.write_review_views([run_id], {NAME: _rubric()})

    assert views.cut == 0 and len(views.tag_traces[NAME]) == 2  # the loud case is split, not refused
    limit = review.conversation_tag_limit()
    for trace_id in views.tag_traces[NAME]:
        book_view = views.book_views[(trace_id, NAME)]
        expected = labels.review_view_parts(_rubric(), book_view.data, book_view.star)
        tags = mlflow.get_trace(trace_id).info.tags
        count = sum(1 for tag in tags if tag.startswith(labels.review_tag(NAME)))
        values = [tags[labels.review_part_tag(NAME, n)] for n in range(1, count + 1)]  # numbered with no gap
        assert count < 20 and labels.review_part_tag(NAME, 20) not in tags  # the earlier, longer view's tag is gone
        assert all(len(value) < limit for value in values) and labels.STAR in values[0]
        assert "".join(values) == "".join(expected)
        assert book_view.star == rubrics.starred_book(trace_id, rubrics.asked_books(book_view.data))
        if book_view.data.case_id == "c-loud":
            assert "y" * 9_000 in "".join(values) and count > len(expected)
    assert NAME not in views.span_traces


def _book_fit_comparison(labelled: int | None) -> object:
    """Six cases where the candidate's books fit better; the case-level judge row has ``labelled`` agreeing labels a side.

    None leaves the case-level row out, as when no case score for the judge was read.
    """
    from types import SimpleNamespace

    from agentic_librarian.evals.labels import Agreement
    from agentic_librarian.evals.report import BookFit
    from agentic_librarian.evals.verdicts import FEEDBACK_PREFIX

    name = FEEDBACK_PREFIX + NAME
    agreement = None if labelled is None else Agreement(rubric=name, labelled=labelled, agreed=labelled)
    scorers = (
        ()
        if labelled is None
        else (SimpleNamespace(name=name, base_agreement=agreement, candidate_agreement=agreement),)
    )
    per_base = {f"c{n}": (0.5, 0.5) for n in range(6)}
    per_candidate = {f"c{n}": (1.0, 0.9) for n in range(6)}
    return SimpleNamespace(
        scorers=scorers,
        base=SimpleNamespace(
            book_fit=BookFit(presented=10, at_judged_steps=9, yes=6, no=2, cannot_tell=1, per_case=per_base)
        ),
        candidate=SimpleNamespace(
            book_fit=BookFit(
                presented=9,
                at_judged_steps=8,
                not_applicable={"no_search": 2},
                yes=3,
                no=1,
                cannot_tell=2,
                per_case=per_candidate,
            )
        ),
    )


def test_compare_shows_both_sides_in_one_table_and_reads_the_gap_over_cases() -> None:
    from types import SimpleNamespace

    from agentic_librarian.evals.compare import book_fit_section
    from agentic_librarian.evals.report import BookFit

    both = _book_fit_comparison(10)
    text = "\n".join(book_fit_section(both))  # type: ignore[arg-type]
    assert "| Books | Base | Candidate |" in text
    assert "| Books judged fit (fit / judged) | 6 of 9 (66.7%) | 3 of 6 (50.0%) |" in text
    assert "| Not applicable: from no search at all (an agent asked directly, such as the Explorer) | 0 | 2 |" in text
    assert "6 cases judged on both sides" in text and ": better." in text
    assert "not shown by the description or the stored data', not 'does not fit'" in text
    none = SimpleNamespace(base=SimpleNamespace(book_fit=BookFit()), candidate=SimpleNamespace(book_fit=BookFit()))
    assert book_fit_section(none) == []  # type: ignore[arg-type]


@pytest.mark.parametrize(("labelled", "qualifier"), [(10, ""), (3, " (judge unchecked)"), (None, " (judge unchecked)")])
def test_the_book_by_book_gap_is_qualified_as_the_case_level_judge_row_is(labelled: int | None, qualifier: str) -> None:
    # The per-book reading must not read as confirmed where the case-level row of the same judge says unchecked.
    from agentic_librarian.evals.compare import book_fit_section

    (gap,) = [line for line in book_fit_section(_book_fit_comparison(labelled)) if line.startswith("Per case")]  # type: ignore[arg-type]
    assert gap == (
        "Per case (each case's share of its books that fit, the mean over repeats; 6 cases judged on both sides): base"
        " 50.0%, candidate 95.0%, difference +45.0 pts, 95% interval [+45.0, +45.0] pts: better" + qualifier + "."
    )


def test_the_whole_comparison_holds_the_book_fit_table() -> None:
    from agentic_librarian.evals.compare import comparison_markdown
    from agentic_librarian.evals.report import CaseResult
    from test.unit.test_evals_compare import _compare, _repeat

    name = f"judge.{NAME}"

    def side(prefix: str, verdicts: dict[str, bool | None]) -> list[object]:
        results = []
        for n in range(6):
            case = Case.model_validate({**_case("recommend", "recommend").model_dump(), "id": f"case-{n}"})
            record = replace(_new_cycle_record(), case_id=case.id)
            results.append(
                CaseResult(
                    case=case,
                    record=record,
                    scores={name: rubrics.whole_verdict(list(verdicts.values()))},
                    trace_id=f"{prefix}-{n}",
                    judge_books={name: verdicts},
                )
            )
        return [_repeat(f"{prefix}-run", results)]

    found = _compare(side("b", {"1.1": False, "1.2": None}), side("c", {"1.1": True, "1.2": True}))
    markdown = comparison_markdown(found, None)
    assert "| Books | Base | Candidate |" in markdown
    assert "| Books judged fit (fit / judged) | 0 of 12 (0.0%) | 12 of 12 (100.0%) |" in markdown
    assert "6 cases judged on both sides" in markdown and "same question" in markdown


def test_a_book_two_searches_returned_is_shown_both_and_counted_by_the_larger() -> None:
    both = (
        _candidates("a", target_tropes=["Heist"]),
        _candidates("a", target_tropes=["Heist", "Found Family", "Masquerade"], exclude_tropes=["Gore"]),
    )
    record = _record(step(1, tool_calls=both, picks=(_book("a"),)))
    data = judge_input(record, _case("recommend"), _rubric(), {}, "send")
    (book,) = data.steps[0].picks
    assert [len(target.tropes) for target in book.found_for] == [1, 3]
    prompt = build_prompt(_rubric(), data)
    assert prompt.count("Found for: a search of the catalog") == 2
    assert "judged against the one it fits best" in _rubric().instructions
    fit = _summary(_fit_result(record, {"1.1": True}, _case("recommend"))).book_fit
    assert fit.by_elements == {3: 1}


def test_an_errored_step_that_presented_books_is_left_out_of_what_the_judge_and_the_report_count() -> None:
    broken = step(
        1,
        tool_calls=(search(books=(handed("a", 1),)),),
        picks=(_book("a"),),
        error="RuntimeError: boom",
        error_kind="crashed",
    )
    fine = step(2, tool_calls=(search(books=(handed("b", 1),)),), picks=(_book("b"),))
    data = judge_input(_record(broken, fine), _case("recommend", "recommend"), _rubric(), {}, "send")
    assert [s.number for s in data.steps] == [2] and data.left_out == ("step 1: errored",)
    assert rubrics.asked_books(data) == ("2.1",)
    fit = _summary(_fit_result(_record(broken, fine), {"2.1": True})).book_fit
    assert (fit.presented, fit.yes) == (1, 1)
