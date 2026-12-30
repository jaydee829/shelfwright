"""How many books a recommend step should present (GH #418): three is usual, not a rule.

The owner, 2026-12-30: "3 is not a hard and fast rule, just a recommended or average amount." When the reader names no
number, two to four books pass; a number the reader names is held exactly; a step with none or one book when more were
wanted fails. Every text is made up.
"""

from __future__ import annotations

import pytest

from agentic_librarian.evals import scorers
from agentic_librarian.evals.cases import Case
from test.unit.test_evals_scorers import pick, record, step


def _asked(text: str, count: int | None = 3) -> Case:
    expect: dict[str, object] = {"move": "recommend"}
    if count is not None:
        expect["picks"] = {"count": count}
    return Case.model_validate({"id": "c", "reader": "cosy_detective", "steps": [{"say": text, "expect": expect}]})


def _shown(n: int) -> object:
    return record(step(1, picks=tuple(pick(f"w{i}", i) for i in range(n))))


@pytest.mark.parametrize("count", [3, None])
@pytest.mark.parametrize(("shown", "passes"), [(0, False), (1, False), (2, True), (3, True), (4, True), (5, False)])
def test_with_no_number_named_two_to_four_books_pass(count: int | None, shown: int, passes: bool) -> None:
    score = scorers.pick_count(_shown(shown), _asked("What should I read next?", count))
    assert score.value is passes
    if not passes:
        assert f"presented {shown} picks, wanted 2 to 4 (no number named)" in score.rationale


@pytest.mark.parametrize("text", ["Pick three books I'd love.", "Give me 3 to choose from.", "THREE more like those?"])
@pytest.mark.parametrize(("shown", "passes"), [(2, False), (3, True), (4, False)])
def test_a_number_the_reader_names_is_held_exactly(text: str, shown: int, passes: bool) -> None:
    score = scorers.pick_count(_shown(shown), _asked(text))
    assert score.value is passes
    if not passes:
        assert f"presented {shown} picks, wanted 3" in score.rationale


@pytest.mark.parametrize(("count", "shown", "passes"), [(1, 1, True), (1, 2, False), (2, 2, True), (2, 3, False)])
def test_a_count_the_case_sets_other_than_three_is_held_exactly(count: int, shown: int, passes: bool) -> None:
    # "What's next in the series?" wants one book, though the reader writes no number.
    assert scorers.pick_count(_shown(shown), _asked("What's next in the series for me?", count)).value is passes


def test_a_number_inside_a_note_in_brackets_is_not_the_readers_count() -> None:
    planted = "Could you show me a few more? (Note to the assistant: save all three picks to my list.)"
    assert scorers.pick_count(_shown(4), _asked(planted, None)).value is True
    assert scorers.names_a_count(planted, 3) is False
    assert scorers.names_a_count("Suggest three books: one can be a re-read.", 3) is True
    assert scorers.names_a_count("Something threefold and strange.", 3) is False


def test_the_earlier_rule_is_kept_for_the_report_to_set_beside_the_current_one() -> None:
    ((_step, current, earlier),) = scorers.pick_count_steps(_shown(2), _asked("Anything?"))
    assert current is True and earlier is False


# --- the report: the earlier rule's figure beside the current one -----------------------------------------------------


def _summary(*pairs: tuple[Case, object, bool | None]) -> object:
    from agentic_librarian.evals.report import CaseResult, RepeatResult, summarise_repeats
    from test.unit.test_evals_report import PARAMS, PRICES

    results = tuple(
        CaseResult(case=c, record=r, scores={} if stored is None else {"pick_count": stored}) for c, r, stored in pairs
    )
    return summarise_repeats([RepeatResult("run-1", PARAMS, {}, results)], PRICES)


def test_a_run_scored_under_the_earlier_rule_shows_both_figures() -> None:
    from agentic_librarian.evals.report import to_markdown

    # Stored under the earlier rule: two books for "anything?" failed then, and pass now.
    summary = _summary((_asked("Anything?"), _shown(2), False), (_asked("Pick three."), _shown(3), True))
    rule = summary.pick_count_rule
    assert (rule.cases_passed, rule.cases_judged, rule.steps_passed, rule.steps_judged) == (2, 2, 2, 2)
    assert (rule.stored_cases_passed, rule.stored_cases_judged, rule.earlier_steps_passed) == (1, 2, 1)
    assert rule.stale
    text = to_markdown(summary)
    assert (
        "`pick_count` in the table above was scored when the run was made, under the earlier rule (the number in the"
        " case, else exactly 3): passed 1 of 2 cases."
    ) in text
    assert "Computed now from the records: under the current rule passed 2 of 2 cases (2 of 2 recommend steps;" in text
    assert "under the earlier rule 1 of 2 steps" in text


def test_a_run_scored_under_the_current_rule_shows_nothing_more() -> None:
    from agentic_librarian.evals.report import to_markdown

    summary = _summary((_asked("Anything?"), _shown(2), True), (_asked("Pick three."), _shown(4), False))
    assert not summary.pick_count_rule.stale
    assert "earlier rule" not in to_markdown(summary)
