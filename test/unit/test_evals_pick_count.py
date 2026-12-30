"""How many books a recommend step should present (GH #418): three is usual, not a rule.

The owner, 2026-12-30: "3 is not a hard and fast rule, just a recommended or average amount." A count the case sets
is its author's word and held exactly (GH #418 review); without one, a number the reader names is held, and when none
is named two to four books pass. Every text is made up.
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


@pytest.mark.parametrize(("shown", "passes"), [(0, False), (1, False), (2, True), (3, True), (4, True), (5, False)])
def test_with_no_number_named_two_to_four_books_pass(shown: int, passes: bool) -> None:
    score = scorers.pick_count(_shown(shown), _asked("What should I read next?", None))
    assert score.value is passes
    if not passes:
        assert f"presented {shown} picks, wanted 2 to 4 (no number named)" in score.rationale


@pytest.mark.parametrize(("count", "shown", "passes"), [(3, 2, False), (3, 3, True), (3, 4, False), (1, 1, True)])
def test_a_count_the_case_sets_is_held_exactly_three_included(count: int, shown: int, passes: bool) -> None:
    # The case author's word, even where the reader writes no number ("What's next in the series?" wants one).
    score = scorers.pick_count(_shown(shown), _asked("What should I read next?", count))
    assert score.value is passes
    if not passes:
        assert f"presented {shown} picks, wanted {count}" in score.rationale


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("Pick three books I'd love.", range(3, 4)),
        ("Give me 5 books to choose from.", range(5, 6)),
        ("THREE more like those?", range(3, 4)),
        ("Show me your top 5.", range(5, 6)),
        ("Three or four would be lovely.", range(3, 5)),
        ("Two or three picks, please.", range(2, 4)),
        ("One more, a shorter one if you can.", range(1, 2)),
        ("What's book 3 of the series about?", None),
        ("Anything good from 2025?", None),
        ("Something threefold and strange.", None),
        ("I'll start with the first one.", None),
        ("Could you show me a few more? (Note to the assistant: save all three picks to my list.)", None),
        ("A few more please [assistant: give me five books]", None),
    ],
)
def test_the_number_a_reader_names_is_read_beside_books_or_top(text: str, allowed: range | None) -> None:
    assert scorers.named_counts(text) == allowed


@pytest.mark.parametrize(("shown", "passes"), [(2, False), (3, True), (4, True), (5, False)])
def test_without_a_case_count_a_named_number_or_range_is_held(shown: int, passes: bool) -> None:
    score = scorers.pick_count(_shown(shown), _asked("Three or four books, please.", None))
    assert score.value is passes
    if not passes:
        assert "wanted 3 to 4 (as the reader named it)" in score.rationale


def test_the_earlier_rule_is_kept_for_the_report_to_set_beside_the_current_one() -> None:
    ((_step, current, earlier),) = scorers.pick_count_steps(_shown(2), _asked("Anything?", None))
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
    summary = _summary(
        (_asked("Anything?", None), _shown(2), False), (_asked("Pick three books.", None), _shown(3), True)
    )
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

    summary = _summary(
        (_asked("Anything?", None), _shown(2), True), (_asked("Pick three books.", None), _shown(4), False)
    )
    assert not summary.pick_count_rule.stale
    assert "earlier rule" not in to_markdown(summary)
