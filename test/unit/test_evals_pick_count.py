"""How many books a recommend step should present (GH #418): three is usual, not a rule.

The owner, 2026-12-30: "3 is not a hard and fast rule, just a recommended or average amount." A number the reader
names, or a case count other than 3, is held exactly; a case count of 3, or none, with no number named passes two to
four books. Every text but the two shipped steps is made up.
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


@pytest.mark.parametrize(("shown", "passes"), [(1, False), (2, True), (3, True), (4, True), (5, False)])
def test_a_case_count_of_three_with_no_number_named_passes_two_to_four(shown: int, passes: bool) -> None:
    # Three is written on nearly every step whether or not the reader named a number: it is the default, not a rule.
    assert scorers.pick_count(_shown(shown), _asked("What should I read next?", 3)).value is passes


@pytest.mark.parametrize(
    ("count", "shown", "passes"), [(1, 1, True), (1, 2, False), (2, 2, True), (2, 3, False), (5, 4, False)]
)
def test_a_count_the_case_sets_other_than_three_is_held_exactly(count: int, shown: int, passes: bool) -> None:
    # "What's next in the series?" wants one book, though the reader writes no number.
    score = scorers.pick_count(_shown(shown), _asked("What's next in the series for me?", count))
    assert score.value is passes
    if not passes:
        assert f"presented {shown} picks, wanted {count}" in score.rationale


def _shipped_step(case_id: str, number: int) -> Case:
    """One recommend step of a shipped case, made the only step, as its case file writes it."""
    from test.unit.test_evals_cases import _shipped_cases

    (shipped,) = [c for c in _shipped_cases() if c.id == case_id]
    return Case(id=shipped.id, reader=shipped.reader, steps=[shipped.steps[number - 1]])


def test_shipped_cases_one_each_way() -> None:
    # "Pick three books ..." names its number: held exactly.
    named = _shipped_step("holdout-three-unread-thriller-no-romance", 1)
    assert [scorers.pick_count(_shown(n), named).value for n in (2, 3, 4)] == [False, True, False]
    # count = 3 and a message that names no number: two or four pass.
    plain = _shipped_step("generic-next-read-thriller-no-romance", 1)
    assert plain.steps[0].expect.picks.count == 3
    assert [scorers.pick_count(_shown(n), plain).value for n in (1, 2, 4, 5)] == [False, True, True, False]


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("Pick three books I'd love.", range(3, 4)),
        ("Give me 5 books to choose from.", range(5, 6)),
        ("THREE more like those?", range(3, 4)),
        ("Show me your top 5.", range(5, 6)),
        ("Three or four, please.", range(3, 5)),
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


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("two or three?", range(2, 4)),
        ("Maybe two or three.", range(2, 4)),
        ("two or three, please", range(2, 4)),
        ("Two to three please!", range(2, 4)),
        ("I rated the last book one or two stars. What should I read next?", None),
        ("I read it two to three years ago; anything like it?", None),
        ("Something for after my 9 to 5 job.", None),
        # A documented miss: falling back to the usual two to four still passes a three- or four-book answer, while
        # reading "one or two stars" as a count would fail a correct one.
        ("Three or four would be lovely.", None),
    ],
)
def test_a_bare_range_is_a_count_only_when_no_word_reads_on_from_it(text: str, allowed: range | None) -> None:
    assert scorers.named_counts(text) == allowed


@pytest.mark.parametrize(
    ("text", "allowed"),
    [
        ("I have read one book by this author; recommend three books by someone new.", None),
        ("Recommend three books; I have read one book of hers.", None),
        ("Three books, please: three more like the last one.", range(3, 4)),
    ],
)
def test_a_message_naming_two_different_counts_names_none(text: str, allowed: range | None) -> None:
    assert scorers.named_counts(text) == allowed


def test_two_different_counts_fall_back_to_two_to_four() -> None:
    asked = _asked("I have read one book by this author; recommend three books by someone new.", None)
    assert [scorers.pick_count(_shown(n), asked).value for n in (1, 3)] == [False, True]


def test_a_star_rating_does_not_hold_the_answer_to_its_range() -> None:
    asked = _asked("I rated the last book one or two stars. What should I read next?", None)
    assert [scorers.pick_count(_shown(n), asked).value for n in (1, 3)] == [False, True]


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
