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

from agentic_librarian.evals import labels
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
    # Step 2's only book came from no search of its step: shown, not asked about, and the step is context.
    assert first.judged and not second.judged
    a, b = first.picks
    assert (a.book_id, b.book_id, second.picks[0].book_id) == ("1.1", "1.2", None)
    assert a.description == "The description of a." and a.reasons == "Why a."
    assert a.found_for is not None and a.found_for[0].idea == 1 and a.found_for[0].avoid == ("gore",)
    assert second.picks[0].found_for == ()

    prompt = build_prompt(rubric, data)
    assert "Reader profile" not in prompt
    assert "     Book id: 1.1" in prompt and "     Book id: 1.2" in prompt
    heist = IDEAS[0]
    assert (
        "     Found for: idea 1 of its search, a close idea\n"
        f"       Kind of book: {heist['kind']}\n"
        f"       What makes it special: {heist['book_like']}\n"
        "       Story elements: The Heist; Assembling the Crew; The Masquerade\n"
        "       To avoid: gore"
    ) in prompt
    assert "a stretch idea" in prompt  # book b, idea 3
    assert "     Not asked about: no search of its step handed this book over" in prompt
    assert "     Description stored: The description of a." in prompt
    # The answer is per book, and names the ids to answer for.
    assert '"books"' in prompt and "Book ids to answer for: 1.1, 1.2" in prompt


def test_todays_librarian_is_asked_the_same_question_about_its_catalog_search() -> None:
    searched = _candidates("a", target_tropes=["Heist", "Found Family", "Masquerade"], exclude_tropes=["Gore"])
    record = _record(step(1, tool_calls=(searched,), picks=(_book("a"),)))
    prompt = build_prompt(_rubric(), judge_input(record, _case("recommend"), _rubric(), {}, "send"))
    assert (
        "     Found for: a search of the catalog\n"
        "       Story elements looked for: Heist; Found Family; Masquerade\n"
        "       Genres looked for: none named\n"
        "       Style looked for: none named\n"
        "       To leave out: Gore"
    ) in prompt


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


def test_the_owner_is_asked_in_plain_words_and_shown_what_the_judge_saw_per_book() -> None:
    question = labels.owner_question(NAME)
    assert len(question) <= labels.INSTRUCTION_MAX
    for words in ("found for", "book id", "more than half", "cannot tell", "own knowledge"):
        assert words in question.lower(), words
    assert labels.owner_name(NAME) == "Books fit what they were found for"

    rubric = _rubric()
    data = judge_input(_new_cycle_record(), _case("recommend", "recommend"), rubric, {}, "send")
    view = labels.review_view(rubric, data, limit=100_000)
    assert "- Book id: 1.1" in view and "- Description stored: The description of a." in view
    assert "- Found for: idea 1 of its search, a close idea" in view
    assert "Story elements: The Heist; Assembling the Crew; The Masquerade" in view
    assert "- Not asked about: no search of its step handed this book over" in view
    assert "Reader's profile" not in view and "profile" not in view.lower()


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


def test_the_report_counts_books_judged_fit_not_judged_and_not_applicable() -> None:
    from agentic_librarian.evals.report import to_markdown

    judged = _fit_result(_new_cycle_record(), {"1.1": True, "1.2": None})
    waiting = _fit_result(_new_cycle_record(), None)
    fit = _summary(judged, waiting).book_fit

    # Each record: two books from a search at step 1, one from none at step 2.
    assert (fit.presented, fit.not_linked, fit.not_judged) == (6, 2, 2)
    assert (fit.yes, fit.no, fit.cannot_tell, fit.judged) == (1, 0, 1, 2)
    assert fit.share == 0.5
    text = to_markdown(_summary(judged, waiting))
    assert (
        "Books fit what they were found for (judge `books_fit_idea`, book by book): 1 of 2 books judged fit (50.0%);"
        " 0 did not, 1 could not be told (counted as not fitting)."
    ) in text
    assert "Of 6 books presented at recommend steps, 2 came from no search of their step (not applicable" in text
    assert "2 were not judged" in text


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
    assert (fit.yes, fit.no, fit.not_linked, fit.not_judged) == (1, 1, 1, 0)


def test_compare_shows_each_sides_share_with_its_counts_and_says_how_far_they_compare() -> None:
    from types import SimpleNamespace

    from agentic_librarian.evals.compare import book_fit_section
    from agentic_librarian.evals.report import BookFit

    side = SimpleNamespace
    both = SimpleNamespace(
        base=side(book_fit=BookFit(presented=10, not_linked=1, not_judged=0, yes=6, no=2, cannot_tell=1)),
        candidate=side(book_fit=BookFit(presented=9, not_linked=2, not_judged=1, yes=3, no=1, cannot_tell=2)),
    )
    text = "\n".join(book_fit_section(both))  # type: ignore[arg-type]
    assert "the base side: 6 of 9 books judged fit (66.7%)" in text
    assert "the candidate side: 3 of 6 books judged fit (50.0%)" in text
    assert "Of 10 books presented" in text and "Of 9 books presented" in text
    assert "same question with the same bar" in text
    none = SimpleNamespace(base=side(book_fit=BookFit()), candidate=side(book_fit=BookFit()))
    assert book_fit_section(none) == []  # type: ignore[arg-type]
