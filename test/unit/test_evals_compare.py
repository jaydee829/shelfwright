"""The comparison report: like for like, the paired bootstrap, failed turns, flips and privacy.

The maths and the markdown run on hand-built repeats (judge feedback goes through the real
``report._case_result`` where the test is about which verdicts count); finding runs by their
comparison tag uses a throwaway sqlite MLflow store. Nothing here opens a database, calls a
model or contacts a tracking server: the http tracking URI is only a string to build links from.
"""

from __future__ import annotations

import inspect
import os
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentic_librarian.evals import compare, report
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.compare import (
    MIN_PAIRED_CASES,
    SideMismatch,
    check_like_for_like,
    compare_repeats,
    comparison_markdown,
    paired_difference,
)
from agentic_librarian.evals.config import ModelPrice, Prices
from agentic_librarian.evals.records import CaseRecord, ModelCall, ReaderState, StepRecord
from agentic_librarian.evals.report import CaseResult, RepeatResult
from agentic_librarian.evals.rubrics import PROMPT_FORMAT_VERSION, Rubric
from agentic_librarian.evals.scorers import SCORER_FUNCTIONS, cost_and_speed
from agentic_librarian.evals.verdicts import JudgeContext

EMPTY = ReaderState(*(frozenset() for _ in range(6)))
PRICES = Prices(
    models={
        "m": ModelPrice(input_per_million_usd=1.0, output_per_million_usd=2.0, source="test", read_on="2026-12-01")
    },
    search_per_1000_usd=10.0,
    search_source="test",
    search_read_on="2026-12-01",
)
PARAMS = {
    "config.name": "baseline",
    "config.repeats": "3",
    "models.librarian": "m",
    "git_revision": "abc123",
    "git_dirty": "False",
    "snapshot_id": "20261215",
    "template": "eval_base_20261215",
    "case_set_hash": "f" * 64,
    "template_readers_sha256": "1" * 64,
    "prices_sha256": "2" * 64,
    "personas_sha256": "3" * 64,
    "prompt.librarian.version": "3",
    "prompt.librarian.sha256": "ab" * 32,
    "alembic_head": "a1b2c3",
    "today": "2026-12-16",
}
SERVER = "http://127.0.0.1:9"
FAST = 200  # resamples in tests: the interval's shape, not its precision, is under test


def _case(case_id: str, reader: str = "cosy") -> Case:
    return Case.model_validate(
        {"id": case_id, "reader": reader, "steps": [{"say": "Something to read?", "expect": {"move": "recommend"}}]}
    )


def _record(case: Case, *, error_kind: str | None = None, seconds: float = 2.0, tokens: int = 1000) -> CaseRecord:
    step = StepRecord(
        index=1,
        kind="message",
        turn_id="t1",
        text="Something to read?",
        reply="ok",
        tool_calls=(),
        model_calls=(ModelCall("Librarian", "m", None, tokens, 10, None),),
        picks=(),
        refusals=(),
        state_before=EMPTY,
        state_after=EMPTY,
        seconds=seconds,
        error="boom" if error_kind else None,
        applicable=True,
        error_kind=error_kind,
    )
    return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))


def _result(case: Case, scores: dict[str, Any], trace_id: str, **fields: Any) -> CaseResult:
    record = fields.pop("record", None) or _record(case)
    return CaseResult(case=case, record=record, scores=scores, trace_id=trace_id, **fields)


def _repeat(run_id: str, results: list[CaseResult], params: dict[str, str] | None = None) -> RepeatResult:
    return RepeatResult(
        run_id=run_id,
        params=dict(params or PARAMS),
        metrics={"measured_usd": 0.5},
        cases=tuple(results),
        experiment_id="7",
    )


def _side(
    side: str, values: dict[str, list[Any]], scorer: str = "pick_count", params: dict[str, str] | None = None
) -> list[RepeatResult]:
    """One repeat per position in the value lists; case ids are the dict's keys."""
    repeats = len(next(iter(values.values())))
    return [
        _repeat(
            f"{side}-run-{n}",
            [_result(_case(cid), {scorer: vals[n]}, f"{side}-tr-{cid}-{n}") for cid, vals in values.items()],
            params,
        )
        for n in range(repeats)
    ]


def _compare(base: list[RepeatResult], candidate: list[RepeatResult], **kwargs: Any) -> compare.Comparison:
    return compare_repeats(base, candidate, PRICES, resamples=FAST, **kwargs)


# --- like for like ----------------------------------------------------------------------------


def test_compare_refuses_different_case_sets() -> None:
    base = _side("b", {f"c{i}": [True] for i in range(5)})
    candidate = _side("c", {f"c{i}": [True] for i in range(5)}, params={**PARAMS, "case_set_hash": "e" * 64})

    with pytest.raises(SideMismatch) as refused:
        check_like_for_like(base, candidate)

    message = str(refused.value)
    assert "case_set_hash" in message and "f" * 64 in message and "e" * 64 in message
    with pytest.raises(SideMismatch):
        _compare(base, candidate)  # the comparison itself refuses, not only the check


def test_compare_refuses_different_snapshots() -> None:
    base = _side("b", {f"c{i}": [True] for i in range(5)})
    other = {**PARAMS, "snapshot_id": "20261201", "template": "eval_base_20261201"}
    candidate = _side("c", {f"c{i}": [True] for i in range(5)}, params=other)

    with pytest.raises(SideMismatch) as refused:
        check_like_for_like(base, candidate)

    message = str(refused.value)
    assert "snapshot_id" in message and "20261215" in message and "20261201" in message
    assert "template" in message and "eval_base_20261201" in message


@pytest.mark.parametrize("key", ["template_readers_sha256", "prices_sha256", "personas_sha256"])
def test_compare_refuses_other_readers_prices_or_personas(key: str) -> None:
    base = _side("b", {"c0": [True]})
    candidate = _side("c", {"c0": [True]}, params={**PARAMS, key: "9" * 64})

    with pytest.raises(SideMismatch, match=key):
        check_like_for_like(base, candidate)


def test_a_parameter_missing_on_one_side_is_a_mismatch_named_as_missing() -> None:
    older = {key: value for key, value in PARAMS.items() if key != "template_readers_sha256"}
    base = _side("b", {"c0": [True]}, params=older)
    candidate = _side("c", {"c0": [True]})

    with pytest.raises(SideMismatch) as refused:
        check_like_for_like(base, candidate)

    assert "template_readers_sha256" in str(refused.value) and "missing" in str(refused.value)


def test_repeats_within_one_side_must_be_one_configuration() -> None:
    base = _side("b", {"c0": [True, True]})
    base[1] = replace(base[1], params={**PARAMS, "models.librarian": "other"})
    candidate = _side("c", {"c0": [True]})

    with pytest.raises(SideMismatch) as refused:
        check_like_for_like(base, candidate)

    message = str(refused.value)
    assert "base" in message and "models.librarian" in message and "b-run-1" in message and "other" in message


def test_what_is_compared_is_shown_and_more_than_one_change_is_said_plainly() -> None:
    one_change = _side("c", {"c0": [True]}, params={**PARAMS, "models.librarian": "m2"})
    two_changes = _side("c", {"c0": [True]}, params={**PARAMS, "models.librarian": "m2", "git_revision": "def456"})

    warnings_one = check_like_for_like(_side("b", {"c0": [True]}), one_change)
    warnings_two = check_like_for_like(_side("b", {"c0": [True]}), two_changes)

    assert any("models.librarian" in w and "m2" in w for w in warnings_one)
    assert not any("not a one-change comparison" in w for w in warnings_one)
    assert "not a one-change comparison" in warnings_two[0]
    assert "models" in warnings_two[0] and "revision" in warnings_two[0]
    assert any("git_revision" in w and "def456" in w for w in warnings_two)


# --- the paired bootstrap ---------------------------------------------------------------------

BASE_VALUES = {"a": [1.0, 0.0, 1.0], "b": [0.0, 0.0], "c": [1.0], "d": [0.0, 1.0, 1.0], "e": [1.0, 1.0, 0.0]}
CANDIDATE_VALUES = {"a": [1.0, 1.0, 1.0], "b": [1.0, 0.0], "c": [1.0], "d": [1.0, 1.0, 1.0], "e": [0.0, 1.0, 1.0]}


def test_paired_difference_is_seeded_and_paired() -> None:
    first = paired_difference(BASE_VALUES, CANDIDATE_VALUES, resamples=FAST, seed=3)
    again = paired_difference(BASE_VALUES, CANDIDATE_VALUES, resamples=FAST, seed=3)
    assert first is not None and first == again

    # Per case: the mean of its repeats. Base 2/3, 0, 1, 2/3, 2/3; candidate 1, 1/2, 1, 1, 2/3.
    assert first.cases == 5
    assert first.base_mean == pytest.approx((2 / 3 + 0 + 1 + 2 / 3 + 2 / 3) / 5)
    assert first.candidate_mean == pytest.approx((1 + 0.5 + 1 + 1 + 2 / 3) / 5)
    assert first.diff == pytest.approx(first.candidate_mean - first.base_mean)
    assert first.low <= first.diff <= first.high

    # A case with a value on one side only takes no part; neither does one with no value at all.
    lopsided = paired_difference(
        {**BASE_VALUES, "only_base": [0.0, 0.0], "empty": []},
        {**CANDIDATE_VALUES, "only_candidate": [1.0], "empty": [1.0]},
        resamples=FAST,
        seed=3,
    )
    assert lopsided == first

    same = paired_difference(BASE_VALUES, BASE_VALUES, resamples=FAST)
    assert same is not None and same.diff == 0 and (same.low, same.high) == (0, 0) and same.within_noise


def test_paired_difference_needs_enough_paired_cases() -> None:
    four = {key: BASE_VALUES[key] for key in list(BASE_VALUES)[: MIN_PAIRED_CASES - 1]}

    assert paired_difference(four, four, resamples=FAST) is None
    assert MIN_PAIRED_CASES == 5


def test_the_default_resample_count_is_ten_thousand() -> None:
    assert inspect.signature(paired_difference).parameters["resamples"].default == 10_000


def test_clear_improvement_is_outside_noise() -> None:
    base = {f"c{i}": [0.0, 0.0, 0.0] for i in range(20)}
    candidate = {f"c{i}": [1.0, 1.0, 1.0] for i in range(20)}

    found = paired_difference(base, candidate, resamples=FAST)

    assert found is not None and found.low > 0 and not found.within_noise and found.diff == 1


def test_the_interval_is_the_percentiles_of_resampled_case_means() -> None:
    """Re-derived independently from the same seeded draws: inclusive (linear) percentiles."""
    import random
    import statistics

    found = paired_difference(BASE_VALUES, CANDIDATE_VALUES, resamples=FAST, seed=11)
    diffs = [statistics.fmean(CANDIDATE_VALUES[c]) - statistics.fmean(BASE_VALUES[c]) for c in sorted(BASE_VALUES)]
    rng = random.Random(11)
    means = sorted(statistics.fmean(rng.choices(diffs, k=len(diffs))) for _ in range(FAST))
    cuts = statistics.quantiles(means, n=40, method="inclusive")

    assert found is not None
    assert (found.low, found.high) == pytest.approx((cuts[0], cuts[-1]))


# --- directions -------------------------------------------------------------------------------


_MECHANISM_COUNTS = (
    "analyst_consulted",
    "reader_profile_read",
    "styles_to_search",
    "genres_to_search",
    "critic_genres_to_search",
    "candidates_in_wanted_genres",
    # Books from outside the catalog are wanted and no share is set (docs/purpose.md); a hidden favourite rewards
    # likeness to what the reader read before (GH #347).
    "web_asked",
    "books_from_outside",
    "books_by_new_authors",
    "holdout_in_candidates",
    "holdout_presented",
    "holdout_closeness",
)


def test_every_scorer_and_measure_has_an_explicit_direction() -> None:
    measures = cost_and_speed(_record(_case("c0")), PRICES)

    assert set(SCORER_FUNCTIONS) <= set(compare.DIRECTIONS)
    assert set(measures) <= set(compare.DIRECTIONS)
    assert compare.DIRECTIONS["refusal_rate"] == compare.LOWER
    assert compare.DIRECTIONS["cost_usd_per_step"] == compare.LOWER
    assert compare.DIRECTIONS["seconds_per_step"] == compare.LOWER
    assert compare.DIRECTIONS["no_unasked_exclusions"] == compare.HIGHER
    # Mechanism counts (GH #258): they say whether the profile was read and used, not whether
    # the picks were better, so a change is never called better or worse.
    for count in _MECHANISM_COUNTS:
        assert count in compare.DIRECTIONS and compare.DIRECTIONS[count] is None, count
    assert compare.DIRECTIONS["wanted_kind_in_picks"] == compare.HIGHER
    assert compare.DIRECTIONS["wanted_kind_share"] == compare.HIGHER
    assert compare.direction_of("judge.fits") == compare.HIGHER
    assert compare.direction_of("someone_elses_scorer") is None


@pytest.mark.parametrize("count", _MECHANISM_COUNTS)
def test_a_mechanism_count_that_moves_is_higher_or_lower_never_better_or_worse(count: str) -> None:
    cases = [f"c{i}" for i in range(8)]
    base = _side("b", {c: [0.0, 0.0] for c in cases}, scorer=count)
    candidate = _side("c", {c: [1.0, 1.0] for c in cases}, scorer=count)

    risen = next(row for row in _compare(base, candidate).scorers if row.name == count)
    fallen = next(row for row in _compare(candidate, base).scorers if row.name == count)

    assert risen.reading == "higher, beyond noise" and fallen.reading == "lower, beyond noise"


def test_a_rise_in_refusals_or_seconds_is_worse_never_better() -> None:
    cases = [f"c{i}" for i in range(8)]
    base = _side("b", {c: [0.0, 0.0] for c in cases}, scorer="refusal_rate")
    candidate = _side("c", {c: [0.5, 0.5] for c in cases}, scorer="refusal_rate")
    # Slower candidate: every record takes 9 seconds instead of 2.
    candidate = [
        replace(r, cases=tuple(replace(c, record=_record(c.case, seconds=9.0)) for c in r.cases)) for r in candidate
    ]

    found = _compare(base, candidate)

    refusal = next(row for row in found.scorers if row.name == "refusal_rate")
    seconds = next(row for row in found.measures if row.name == "seconds_per_step")
    assert refusal.reading == "worse" and seconds.reading == "worse"


def test_an_unknown_scorer_is_shown_without_a_better_or_worse_word() -> None:
    cases = [f"c{i}" for i in range(6)]
    found = _compare(
        _side("b", {c: [False] for c in cases}, scorer="custom_check"),
        _side("c", {c: [True] for c in cases}, scorer="custom_check"),
    )

    row = next(row for row in found.scorers if row.name == "custom_check")
    assert row.reading == "higher, beyond noise"


# --- judges -----------------------------------------------------------------------------------


class _Trace:
    """Just enough of an MLflow trace for ``report._case_result``."""

    def __init__(self, trace_id: str, assessments: list[Any]) -> None:
        self.info = SimpleNamespace(trace_id=trace_id)
        self.data = SimpleNamespace(spans=[])
        self._assessments = assessments

    def search_assessments(self, name: str | None = None, *, type: str | None = None) -> list[Any]:
        from mlflow.entities import Expectation, Feedback

        kinds = {"expectation": Expectation, "feedback": Feedback}
        return [
            a
            for a in self._assessments
            if (name is None or a.name == name) and (type is None or isinstance(a, kinds[type]))
        ]


JUDGE_MODEL = "claude-test-model"
SHA = "a" * 64
CONTEXT = JudgeContext(
    rubrics={
        name: Rubric(name=name, version=2, question="Q?", instructions="I.", applies_to=["recommend"], sha256=SHA)
        for name in ("fits", "reasons")
    },
    model=JUDGE_MODEL,
)


def _judge_feedback(
    name: str,
    value: Any,
    *,
    version: str = "2",
    sha: str = SHA,
    model: str = JUDGE_MODEL,
    rationale: str | None = None,
) -> Any:
    from mlflow.entities import AssessmentSource, AssessmentSourceType, Feedback

    return Feedback(
        name=name,
        value=value,
        source=AssessmentSource(source_type=AssessmentSourceType.LLM_JUDGE, source_id=f"claude:{model}"),
        metadata={
            "rubric_version": version,
            "rubric_sha256": sha,
            "judge_model": model,
            "prompt_format": str(PROMPT_FORMAT_VERSION),
        },
        rationale=rationale,
    )


def _code_feedback(name: str, value: Any) -> Any:
    from mlflow.entities import AssessmentSource, AssessmentSourceType, Feedback

    return Feedback(
        name=name, value=value, source=AssessmentSource(source_type=AssessmentSourceType.CODE, source_id="x")
    )


def _read(case: Case, trace_id: str, feedbacks: list[Any]) -> CaseResult:
    from mlflow.entities import Expectation

    expectation = Expectation(name="case", value=case.model_dump(mode="json"))
    return report._case_result(_Trace(trace_id, [expectation, *feedbacks]), CONTEXT)


@pytest.mark.parametrize(
    "stale",
    [{"version": "1"}, {"sha": "b" * 64}, {"model": "claude-other-model"}],
    ids=["rubric-version", "rubric-sha", "judge-model"],
)
def test_judge_column_dropped_on_rubric_mismatch(stale: dict[str, str]) -> None:
    """Base judged under another rubric version, rubric file or judge model than the current
    ones, the candidate under the current ones: judge.fits has no counting verdict on the base
    side, so its row is left out with a warning and named under the scorer table; a judge
    judged at the current rubric and model on both sides keeps its row."""
    cases = [_case(f"c{i}") for i in range(6)]
    base = [
        _repeat(
            "b-run-0",
            [
                _read(
                    c,
                    f"b-{c.id}",
                    [
                        _code_feedback("pick_count", True),
                        _judge_feedback("judge.fits", True, **stale),
                        _judge_feedback("judge.reasons", True),
                    ],
                )
                for c in cases
            ],
        )
    ]
    candidate = [
        _repeat(
            "c-run-0",
            [
                _read(
                    c,
                    f"c-{c.id}",
                    [
                        _code_feedback("pick_count", True),
                        _judge_feedback("judge.fits", False),
                        _judge_feedback("judge.reasons", True),
                    ],
                )
                for c in cases
            ],
        )
    ]

    found = _compare(base, candidate)

    names = [row.name for row in found.scorers]
    assert "judge.fits" not in names and "judge.reasons" in names and "pick_count" in names
    assert any("judge.fits" in w and "left out" in w and "base" in w for w in found.warnings)
    markdown = comparison_markdown(found, None)
    assert "| judge.fits |" not in markdown and "| judge.reasons |" in markdown
    assert "judge.fits" in markdown  # named in the warning, not hidden
    per_scorer = markdown.split("## Per scorer", 1)[1].split("\n## ", 1)[0]
    assert "- left out: judge.fits (see the warnings under What each side ran)" in per_scorer
    assert found.dropped_judges == ("judge.fits",)


def test_a_judge_row_carries_each_sides_agreement_status() -> None:
    cases = [f"c{i}" for i in range(6)]
    base = _side("b", {c: [True] for c in cases}, scorer="judge.fits")
    candidate = _side("c", {c: [True] for c in cases}, scorer="judge.fits")
    agreement = {"judge.fits": report.Agreement(rubric="judge.fits", labelled=4, agreed=4)}

    found = _compare(base, candidate, base_agreement=agreement, candidate_agreement=agreement)

    markdown = comparison_markdown(found, None)
    row = next(line for line in markdown.splitlines() if line.startswith("| judge.fits |"))
    assert "unchecked: 4 labels" in row


def test_judge_rationales_of_real_readers_stay_out_of_the_comparison() -> None:
    real = [_case(f"secret{i}", reader="reader_a") for i in range(3)] + [_case("secret3", reader="reader_b")]
    made_up = [_case(f"open{i}") for i in range(3)]

    def side(name: str, real_verdict: bool) -> list[RepeatResult]:
        results = [
            _read(c, f"{name}-{c.id}", [_judge_feedback("judge.fits", real_verdict, rationale="ZQX-REAL-RATIONALE")])
            for c in real
        ]
        results += [
            _read(c, f"{name}-{c.id}", [_judge_feedback("judge.fits", True, rationale="ZQX-OPEN-RATIONALE")])
            for c in made_up
        ]
        return [_repeat(f"{name}-run-0", results)]

    found = _compare(side("b", True), side("c", False))

    row = next(row for row in found.scorers if row.name == "judge.fits")
    assert row.difference is not None and row.difference.cases == 7  # the real readers' verdicts count
    assert row.difference.base_mean == pytest.approx(1.0)
    assert row.difference.candidate_mean == pytest.approx(3 / 7)
    markdown = comparison_markdown(found, SERVER)
    assert "ZQX-REAL-RATIONALE" not in markdown and "ZQX-OPEN-RATIONALE" not in markdown
    assert "secret" not in markdown  # no case id or trace id of theirs
    assert "4 of the real readers' cases" in markdown


# --- failed turns -----------------------------------------------------------------------------


def test_failed_turns_are_shown_per_side() -> None:
    cases = [_case(f"c{i}") for i in range(10)]
    base = [_repeat("b-run-0", [_result(c, {"pick_count": True}, f"b-{c.id}") for c in cases])]
    candidate = [
        _repeat(
            "c-run-0",
            [
                _result(c, {"pick_count": None}, f"c-{c.id}", record=_record(c, error_kind="failed_during_turn"))
                if i < 3
                else _result(c, {"pick_count": True}, f"c-{c.id}")
                for i, c in enumerate(cases)
            ],
        ),
        _repeat(
            "c-run-1",
            [
                _result(c, {"pick_count": None}, f"c1-{c.id}", record=_record(c, error_kind="timed_out"))
                if i < 1
                else _result(c, {"pick_count": True}, f"c1-{c.id}")
                for i, c in enumerate(cases)
            ],
        ),
    ]

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, None)

    section = markdown.split("## Failed turns per side", 1)[1].split("\n## ", 1)[0]
    header = next(line for line in section.splitlines() if line.startswith("| Side |"))
    columns = [cell.strip() for cell in header.strip("|").split("|")]
    rows = {
        tuple(cell.strip() for cell in line.strip("|").split("|")[:2]): line
        for line in section.splitlines()
        if line.startswith("| base") or line.startswith("| candidate")
    }

    def cell(side: str, run: str, column: str) -> str:
        return [c.strip() for c in rows[(side, run)].strip("|").split("|")][columns.index(column)]

    assert cell("candidate", "c-run-0", "failed_during_turn") == "3"
    assert cell("candidate", "c-run-0", "Errored") == "3 (30.0%)"
    assert cell("candidate", "c-run-1", "timed_out") == "1"
    assert cell("candidate", "total", "Errored") == "4 (20.0%)"
    assert cell("candidate", "total", "failed_during_turn") == "3"
    assert cell("base", "b-run-0", "Errored") == "0 (0.0%)"
    assert cell("base", "total", "failed_during_turn") == "0"
    # 30% of c-run-0's steps errored: past report.ERROR_FAIL_SHARE, so the candidate is flagged.
    assert found.too_many_errors and found.unreliable_sides == ("candidate",)
    top = markdown.split("## What each side ran", 1)[0]
    assert "candidate side's numbers are not reliable" in top


# --- flips ------------------------------------------------------------------------------------


def test_flips_name_synthetic_cases_and_count_real_ones() -> None:
    open_worse, open_better, steady = _case("open_worse"), _case("open_better"), _case("open_steady")
    real_worse = [_case("hidden_a", reader="reader_a"), _case("hidden_b", reader="reader_b")]
    filler = [_case(f"fill{i}") for i in range(3)]

    def results(side: str, n: int, worse_value: bool, better_value: bool) -> list[CaseResult]:
        out = [
            _result(open_worse, {"pick_count": worse_value}, f"{side}{n}-worse"),
            _result(open_better, {"pick_count": better_value}, f"{side}{n}-better"),
            _result(steady, {"pick_count": True}, f"{side}{n}-steady"),
        ]
        out += [_result(c, {"pick_count": worse_value}, f"{side}{n}-{c.id}") for c in real_worse]
        out += [_result(c, {"pick_count": True}, f"{side}{n}-{c.id}") for c in filler]
        return out

    base = [_repeat(f"b-run-{n}", results("b", n, True, n == 1)) for n in range(2)]
    # The candidate fails open_worse in its second repeat only: "failing in some candidate repeat".
    candidate = [_repeat(f"c-run-{n}", results("c", n, n == 0, True)) for n in range(2)]

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, SERVER)

    section = markdown.split("## Cases that changed", 1)[1].split("\n## ", 1)[0]
    worse_line = next(line for line in section.splitlines() if "open_worse" in line)
    assert "pick_count" in worse_line
    assert f"{SERVER}/#/experiments/7/traces?selectedEvaluationId=b0-worse" in worse_line
    assert f"{SERVER}/#/experiments/7/traces?selectedEvaluationId=c1-worse" in worse_line
    better_line = next(line for line in section.splitlines() if "open_better" in line)
    assert "b0-better" in better_line and "c0-better" in better_line
    assert "open_steady" not in section
    assert "hidden" not in markdown
    assert "pick_count: 2 of the real readers' cases became failing, 0 became passing" in section


# --- runs found by their comparison tag -------------------------------------------------------


@pytest.fixture()
def mlflow_store(tmp_path: Path) -> Iterator[str]:
    """A throwaway tracking store, with MLflow's process-wide tracking settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    mlflow.set_tracking_uri(uri)
    try:
        yield uri
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


def _tagged_run(experiment_id: str, tags: dict[str, str]) -> str:
    import mlflow

    with mlflow.start_run(experiment_id=experiment_id, tags=tags) as run:
        pass
    return run.info.run_id


def test_runs_found_by_comparison_tag(mlflow_store: str, tmp_path: Path) -> None:
    import mlflow

    experiment = mlflow.create_experiment("compare", artifact_location=(tmp_path / "a").as_uri())
    tag = "eval.comparison"
    base = [_tagged_run(experiment, {tag: "flash-lite", "eval.role": "base"}) for _ in range(2)]
    candidate = [_tagged_run(experiment, {tag: "flash-lite", "eval.role": "candidate"}) for _ in range(3)]
    _tagged_run(experiment, {tag: "another", "eval.role": "base"})
    _tagged_run(experiment, {"eval.role": "candidate"})

    found_base, found_candidate = compare.find_comparison_runs("flash-lite")

    assert sorted(found_base) == sorted(base) and sorted(found_candidate) == sorted(candidate)


def test_a_comparison_tag_is_refused_when_a_side_or_a_role_is_missing_or_experiments_differ(
    mlflow_store: str, tmp_path: Path
) -> None:
    import mlflow

    first = mlflow.create_experiment("one", artifact_location=(tmp_path / "a").as_uri())
    second = mlflow.create_experiment("two", artifact_location=(tmp_path / "b").as_uri())
    tag = "eval.comparison"
    _tagged_run(first, {tag: "lonely", "eval.role": "base"})
    _tagged_run(first, {tag: "roleless", "eval.role": "base"})
    _tagged_run(first, {tag: "roleless", "eval.role": "candidate"})
    no_role = _tagged_run(first, {tag: "roleless"})
    _tagged_run(first, {tag: "split", "eval.role": "base"})
    _tagged_run(second, {tag: "split", "eval.role": "candidate"})

    with pytest.raises(compare.EvalInputError, match="candidate"):
        compare.find_comparison_runs("lonely")
    with pytest.raises(compare.EvalInputError, match=no_role):
        compare.find_comparison_runs("roleless")
    with pytest.raises(compare.EvalInputError, match="experiment"):
        compare.find_comparison_runs("split")
    with pytest.raises(compare.EvalInputError, match="no run"):
        compare.find_comparison_runs("nothing-here")


# --- the whole report -------------------------------------------------------------------------


def test_the_report_has_its_sections_in_order_and_picks_no_winner() -> None:
    cases = [f"c{i}" for i in range(6)]
    base = _side("b", {c: [True, False] for c in cases})
    candidate = _side("c", {c: [True, True] for c in cases}, params={**PARAMS, "models.librarian": "m2"})

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, SERVER)

    headings = [line for line in markdown.splitlines() if line.startswith("## ")]
    assert headings == [
        "## What each side ran",
        "## Failed turns per side",
        "## Per scorer",
        "## Cost and speed (per message step)",
        "## Cases that changed",
        "## How to read this",
    ]
    assert "paired bootstrap over cases" in markdown and "2 repeats per side" in markdown
    assert "by chance" in markdown and "p-value" not in markdown
    assert "a change must not make any code scorer worse beyond noise" in markdown
    assert f"{SERVER}/#/experiments/7/runs/b-run-0" in markdown and f"{SERVER}/#/experiments/7/runs/c-run-1" in markdown
    assert "winner" not in markdown.lower().replace("picks no winner", "")
    row = next(line for line in markdown.splitlines() if line.startswith("| pick_count |"))
    assert "50.0%" in row and "100.0%" in row and "6" in row


def test_verdicts_and_answers_of_retired_questions_still_open_and_say_that_they_are_retired() -> None:
    """Runs from before 2026-12-28 carry ``judge.customized`` verdicts and could carry ``owner.preference`` answers."""
    cases = [f"c{i}" for i in range(5)]
    sides = [_side(name, {c: [True] for c in cases}) for name in ("b", "c")]
    old = {"uncounted_judges": frozenset({"judge.customized"}), "labels": {"owner.preference": "candidate better"}}
    base, candidate = ([replace(r, cases=tuple(replace(c, **old) for c in r.cases)) for r in side] for side in sides)

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, None)

    assert found.dropped_judges == ("judge.customized",)
    (dropped,) = [w for w in found.warnings if w.startswith("judge.customized left out")]
    assert "retired on 2026-12-28" in dropped and "another rubric version" not in dropped
    shown = "5 verdicts of judge.customized are on these traces and are not shown: retired on 2026-12-28"
    assert [w for w in found.warnings if shown in w and w.startswith("base side: ")]
    assert not any("judge feedbacks were not counted" in w for w in found.warnings)
    assert "owner.preference" not in markdown and "preferences" not in markdown


# --- fix round 1 ------------------------------------------------------------------------------


def _multi_step(case_id: str, steps: int, seconds: float) -> tuple[Case, CaseRecord]:
    case = Case.model_validate(
        {
            "id": case_id,
            "reader": "cosy",
            "steps": [{"say": f"message {n}", "expect": {"move": "recommend"}} for n in range(steps)],
        }
    )
    one = _record(case, seconds=seconds).steps[0]
    record = CaseRecord(
        case_id=case.id,
        reader=case.reader,
        steps=tuple(replace(one, index=n + 1, text=f"message {n}") for n in range(steps)),
    )
    return case, record


def test_a_cost_or_speed_row_shows_one_estimator_and_its_word_agrees_with_it() -> None:
    """Ten one-step cases get faster (1.0 to 0.6 s), ten five-step cases slower (1.0 to 1.1 s).
    Over all steps the candidate is slower (+0.017 s); over cases it is faster (-0.15 s). The row's
    Difference, interval and word all come from the case means; the all-steps figures sit apart."""

    def side(name: str, quick: float, slow: float) -> list[RepeatResult]:
        results = []
        for i in range(10):
            for case_id, steps, seconds in ((f"one{i}", 1, quick), (f"five{i}", 5, slow)):
                case, record = _multi_step(case_id, steps, seconds)
                results.append(_result(case, {"pick_count": True}, f"{name}-{case_id}", record=record))
        return [_repeat(f"{name}-run-0", results)]

    found = _compare(side("b", 1.0, 1.0), side("c", 0.6, 1.1))

    row = next(m for m in found.measures if m.name == "seconds_per_step")
    assert row.difference is not None
    assert row.difference.diff == pytest.approx(-0.15)
    assert row.difference.low <= row.difference.diff <= row.difference.high
    assert row.difference.high < 0 and row.reading == "better"  # lower is better for seconds
    assert row.base_all_steps == pytest.approx(1.0)
    assert row.candidate_all_steps == pytest.approx((10 * 0.6 + 50 * 1.1) / 60)
    markdown = comparison_markdown(found, None)
    line = next(line for line in markdown.splitlines() if line.startswith("| seconds_per_step |"))
    cells = [cell.strip() for cell in line.strip("|").split("|")]
    shown_diff = float(cells[3])
    low, high = (float(x) for x in cells[4].strip("[]").split(","))
    assert low <= shown_diff <= high and shown_diff < 0 and cells[7] == "better"
    assert cells[8:] == ["1", "1.017"]
    assert "Per message step, all steps: base" in markdown and "the reading comes only from them" in markdown


def test_sparse_single_repeat_failures_read_as_the_header_says() -> None:
    """43 cases x 3 repeats all passing at base; the candidate fails single repeats of a few
    cases. With the default resamples, 4 such failures read "worse" and 3 "within noise": the
    behaviour the header sentence warns about."""
    cases = [f"c{i:02d}" for i in range(43)]
    base = _side("b", {c: [True, True, True] for c in cases})

    def candidate(failures: int) -> list[RepeatResult]:
        return _side("c", {c: [True, True, i >= failures] for i, c in enumerate(cases)})

    four = compare_repeats(base, candidate(4), PRICES)
    three = compare_repeats(base, candidate(3), PRICES)

    assert next(r for r in four.scorers if r.name == "pick_count").reading == "worse"
    assert next(r for r in three.scorers if r.name == "pick_count").reading == "within noise"
    markdown = comparison_markdown(four, None)
    header = markdown.split("## What each side ran", 1)[0]
    assert compare.INTERVAL_LEAVES_OUT in header
    assert "does not include a case's own run-to-run variation" in header and "Cases that changed" in header
    assert "Base: pooled pass rate (spread across repeats)" in markdown


def test_a_code_scorers_regression_reads_worse_and_its_improvement_better() -> None:
    cases = [f"c{i}" for i in range(8)]
    base = _side("b", {c: [True] for c in cases}, scorer="presented")
    worse = _side("c", {c: [False] for c in cases}, scorer="presented")
    better_base = _side("b", {c: [False] for c in cases}, scorer="presented")

    def reading_in_markdown(found: compare.Comparison) -> str:
        markdown = comparison_markdown(found, None)
        line = next(line for line in markdown.splitlines() if line.startswith("| presented |"))
        return [cell.strip() for cell in line.strip("|").split("|")][7]

    assert reading_in_markdown(_compare(base, worse)) == "worse"
    assert reading_in_markdown(_compare(better_base, _side("c", {c: [True] for c in cases}, scorer="presented"))) == (
        "better"
    )


def test_an_unchecked_judges_reading_says_so() -> None:
    cases = [f"c{i}" for i in range(8)]
    base = _side("b", {c: [False] for c in cases}, scorer="judge.fits")
    candidate = _side("c", {c: [True] for c in cases}, scorer="judge.fits")
    checked = {"judge.fits": report.Agreement(rubric="judge.fits", labelled=10, agreed=10)}
    unchecked = {"judge.fits": report.Agreement(rubric="judge.fits", labelled=3, agreed=3)}

    def reading(agreement: dict[str, report.Agreement] | None) -> str:
        found = _compare(base, candidate, base_agreement=agreement, candidate_agreement=agreement)
        return next(r for r in found.scorers if r.name == "judge.fits").reading

    assert reading(checked) == "better"
    assert reading(unchecked) == "better (judge unchecked)"
    assert reading(None) == "better (judge unchecked)"
    same = _compare(base, _side("c", {c: [False] for c in cases}, scorer="judge.fits"))
    assert next(r for r in same.scorers if r.name == "judge.fits").reading == "within noise (judge unchecked)"


def test_a_revision_change_a_dirty_tree_and_a_backend_change_are_called_out() -> None:
    revised = {**PARAMS, "git_revision": "def456", "git_dirty": "True"}
    warnings = check_like_for_like(_side("b", {"c0": [True]}), _side("c", {"c0": [True]}, params=revised))

    assert any("scored and recorded by its own revision's code" in w for w in warnings)
    assert any("candidate side ran from a tree with uncommitted changes" in w for w in warnings)
    assert not any("not a one-change comparison" in w for w in warnings)

    backend_and_model = {**PARAMS, "config.backend": "claude", "models.librarian": "m2"}
    base = _side("b", {"c0": [True]}, params={**PARAMS, "config.backend": "adk"})
    two = check_like_for_like(base, _side("c", {"c0": [True]}, params=backend_and_model))
    assert "not a one-change comparison" in two[0] and "backend" in two[0] and "models" in two[0]


def test_the_backend_is_shown_in_what_each_side_ran() -> None:
    cases = [f"c{i}" for i in range(5)]
    params = {**PARAMS, "config.backend": "adk"}
    found = _compare(
        _side("b", {c: [True] for c in cases}, params=params), _side("c", {c: [True] for c in cases}, params=params)
    )

    assert "| config.backend | adk | adk |" in comparison_markdown(found, None)


def test_what_each_side_ran_lists_every_env_param_set_on_either_side() -> None:
    """A switch set around a run shows as env.X: one set on both sides is listed too, not only a difference."""
    cases = [f"c{i}" for i in range(5)]
    unset = "(unset)"
    base = {
        **PARAMS,
        "env.CHAT_EXPLORER_LIST": "on",
        "env.CHAT_CRITIC_VERDICT": unset,
        "env.PITCH_COOLDOWN_DAYS": unset,
    }
    candidate = {**base, "env.CHAT_CRITIC_VERDICT": "on"}
    found = _compare(
        _side("b", {c: [True] for c in cases}, params=base), _side("c", {c: [True] for c in cases}, params=candidate)
    )

    markdown = comparison_markdown(found, None)

    table = markdown.split("## Failed turns per side")[0]
    assert "| env.CHAT_EXPLORER_LIST | on | on |" in table
    assert "| env.CHAT_CRITIC_VERDICT | (unset) | on |" in table
    assert "env.PITCH_COOLDOWN_DAYS" not in table.split("The same on both sides")[0]


def test_a_run_given_twice_on_one_side_is_refused() -> None:
    base = _side("b", {"c0": [True]})

    with pytest.raises(SideMismatch, match="b-run-0 is given more than once on the base side"):
        check_like_for_like([base[0], base[0]], _side("c", {"c0": [True]}))


def test_one_experiment_shared_by_both_sides_is_read_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cases = [f"c{i}" for i in range(5)]
    runs = {r.run_id: r for r in (*_side("b", {c: [True] for c in cases}), *_side("c", {c: [True] for c in cases}))}
    reads: list[list[str]] = []

    def agreement(repeats: list[RepeatResult], judge: Any) -> None:
        reads.append([r.run_id for r in repeats])

    monkeypatch.setattr(report, "read_repeat", lambda run_id, judge=None: runs[run_id])
    monkeypatch.setattr(report, "experiment_agreement", agreement)
    prices = tmp_path / "prices.toml"
    prices.write_text(
        'search_per_1000_usd = 10.0\nsearch_source = "t"\nsearch_read_on = 2026-12-01\n'
        '[models.m]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\nsource = "t"\nread_on = 2026-12-01\n',
        encoding="utf-8",
    )

    compare.compare_sides(["b-run-0"], ["c-run-0"], prices_path=prices, resamples=FAST)

    assert reads == [["b-run-0", "c-run-0"]]


# --- final review fix wave: cannot tell, partial judging, a second candidate -------------------


def _judged_side(side: str, verdicts: dict[str, bool | None | str]) -> list[RepeatResult]:
    """One repeat; each case applicable to judge.fits. A verdict of "none" leaves the case unjudged."""
    results = []
    for cid, verdict in verdicts.items():
        scores = {"pick_count": True} if verdict == "none" else {"pick_count": True, "judge.fits": verdict}
        results.append(_result(_case(cid), scores, f"{side}-tr-{cid}", judge_applicable=frozenset({"judge.fits"})))
    return [_repeat(f"{side}-run-0", results)]


def _judge_line(markdown: str) -> str:
    return next(line for line in markdown.splitlines() if line.startswith("| judge.fits |"))


def test_cannot_tell_counts_show_per_side_and_a_lopsided_share_is_warned() -> None:
    cases = [f"c{i}" for i in range(10)]
    base = _judged_side("b", dict.fromkeys(cases, True))
    # The candidate makes the judge say cannot tell on 3 of 10 (30 points more than the base).
    candidate = _judged_side("c", {c: (None if i < 3 else True) for i, c in enumerate(cases)})

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, None)

    row = next(r for r in found.scorers if r.name == "judge.fits")
    assert (row.base.not_checkable, row.candidate.not_checkable) == (0, 3)
    assert row.difference is not None and row.difference.cases == 7  # cannot tell stays out of the rate
    assert "cannot tell: base 0, candidate 3" in _judge_line(markdown)
    warning = next(w for w in found.warnings if "cannot tell" in w)
    assert "judge.fits" in warning and "0.0%" in warning and "30.0%" in warning
    top = markdown.split("## What each side ran", 1)[0]
    assert "cannot tell" in top
    per_scorer = markdown.split("## Per scorer", 1)[1].split("\n## ", 1)[0]
    assert any(line.startswith("Warning:") and "cannot tell" in line for line in per_scorer.splitlines())


def test_a_cannot_tell_share_within_ten_points_is_not_warned() -> None:
    cases = [f"c{i}" for i in range(10)]
    base = _judged_side("b", {c: (None if i < 1 else True) for i, c in enumerate(cases)})
    candidate = _judged_side("c", {c: (None if i < 2 else True) for i, c in enumerate(cases)})

    found = _compare(base, candidate)

    assert not any("cannot tell" in w for w in found.warnings)
    assert "cannot tell: base 1, candidate 2" in _judge_line(comparison_markdown(found, None))


def test_a_partly_judged_side_says_on_how_many_traces_and_different_sets_are_warned() -> None:
    cases = [f"c{i}" for i in range(10)]
    base = _judged_side("b", dict.fromkeys(cases, True))
    candidate = _judged_side("c", {c: ("none" if i >= 6 else True) for i, c in enumerate(cases)})

    found = _compare(base, candidate)
    markdown = comparison_markdown(found, None)

    row = next(r for r in found.scorers if r.name == "judge.fits")
    assert (row.base_coverage, row.candidate_coverage) == ((10, 10), (6, 10))
    line = _judge_line(markdown)
    assert "candidate: verdicts on 6 of 10 applicable case traces" in line
    assert "base: verdicts on" not in line  # a fully judged side says nothing
    warning = next(w for w in found.warnings if "judge.fits" in w and "different sets of cases" in w)
    # Re-judging cannot fill a trace that can never be judged: the warning says so, and how to tell.
    assert report.MISSING_VERDICT_REASONS in warning and "plans 0 judge calls" in warning
    assert "judge the missing traces before reading the row" not in warning
    assert "different sets of cases" in markdown.split("## What each side ran", 1)[0]


def test_fully_judged_sides_on_the_same_cases_carry_no_coverage_warning() -> None:
    cases = [f"c{i}" for i in range(6)]

    found = _compare(_judged_side("b", dict.fromkeys(cases, True)), _judged_side("c", dict.fromkeys(cases, False)))

    assert not any("different sets of cases" in w for w in found.warnings)
    assert "verdicts on" not in _judge_line(comparison_markdown(found, None))


def test_a_comparison_with_two_candidate_configurations_names_them_and_the_option(
    mlflow_store: str, tmp_path: Path
) -> None:
    import mlflow

    experiment = mlflow.create_experiment("two", artifact_location=(tmp_path / "a").as_uri())
    tags = {"eval.comparison": "trial"}
    base = [_tagged_run(experiment, {**tags, "eval.role": "base", "eval.config": "baseline"}) for _ in range(2)]
    first = [_tagged_run(experiment, {**tags, "eval.role": "candidate", "eval.config": "flash-lite"}) for _ in range(2)]
    second = [_tagged_run(experiment, {**tags, "eval.role": "candidate", "eval.config": "critic-on"})]

    with pytest.raises(compare.EvalInputError) as refused:
        compare.find_comparison_runs("trial")
    message = str(refused.value)
    assert "critic-on" in message and "flash-lite" in message and "--candidate-config" in message

    found_base, found_candidate = compare.find_comparison_runs("trial", candidate_config="flash-lite")
    assert sorted(found_base) == sorted(base) and sorted(found_candidate) == sorted(first)
    assert compare.find_comparison_runs("trial", candidate_config="critic-on")[1] == second
    with pytest.raises(compare.EvalInputError, match="no-such-config"):
        compare.find_comparison_runs("trial", candidate_config="no-such-config")


@pytest.mark.parametrize(
    ("before", "after", "reading"),
    [
        ("(unset)", "on", "higher, beyond noise"),
        ("on", "off", "higher, beyond noise"),
        ("on", "on", "worse"),
        ("(unset)", "off", "worse"),
        (None, None, "worse"),
    ],
)
def test_refusals_are_no_better_or_worse_between_sides_that_differ_in_the_rule_that_refuses(
    before: str | None, after: str | None, reading: str
) -> None:
    """With CHAT_SERIES_ORDER on, a later volume is refused on purpose: the row counts the rule at work (GH #300)."""

    def params(value: str | None) -> dict[str, str]:
        return dict(PARAMS) if value is None else {**PARAMS, "env.CHAT_SERIES_ORDER": value}

    cases = [f"c{i}" for i in range(6)]
    base = _side("b", {c: [0.0, 0.0] for c in cases}, scorer="refusal_rate", params=params(before))
    candidate = _side("c", {c: [0.5, 0.5] for c in cases}, scorer="refusal_rate", params=params(after))

    found = _compare(base, candidate)

    (row,) = [r for r in found.scorers if r.name == "refusal_rate"]
    assert row.reading == reading and (row.direction is None) is (reading != "worse")
    text = compare.comparison_markdown(found, SERVER)
    assert ("refusal_rate says nothing about better or worse here" in text) is (reading != "worse")
    assert "| refusal_rate | " in text and reading in text


def test_the_change_in_cost_and_the_median_time_are_printed_as_the_owners_marks_are_worded() -> None:
    """GH #182: his marks are "cost up by no more than 5%" and "median time up by no more than 1 second"."""
    base = _side("b", {f"c{i}": [True, True] for i in range(6)})
    candidate = _side("c", {f"c{i}": [True, True] for i in range(6)})
    # One slow answer in twelve moves the mean by far more than a second, and the median not at all.
    slow = replace(candidate[0].cases[0], record=_record(_case("c0"), seconds=40.0))
    candidate[0] = replace(candidate[0], cases=(slow, *candidate[0].cases[1:]))
    dearer = [
        replace(
            r,
            run_id=f"dear-{r.run_id}",
            cases=tuple(replace(c, record=_record(c.case, seconds=4.5, tokens=1100)) for c in r.cases),
        )
        for r in base
    ]

    outlier, risen = _compare(base, candidate), _compare(base, dearer)

    assert outlier.median_seconds == (2.0, 2.0) and risen.median_seconds == (2.0, 4.5)
    assert "(+0.0%); median time 2.0 s to 2.0 s (+0.0 s)" in comparison_markdown(outlier, None)
    text = comparison_markdown(risen, None)
    assert "cost $0.0010 to $0.0011 a step (+9.8%); median time 2.0 s to 4.5 s (+2.5 s)" in text
    assert compare.COST_NOISE in text  # and why neither is a verdict
    # GH #347: the slowest reply beside it ("no turn over 60 s"), so one stall shows without deciding the mark.
    assert "slowest reply 2.0 s to 40.0 s" in comparison_markdown(outlier, None)
    assert "the time per reply in each side's report" in comparison_markdown(outlier, None)


def test_each_side_shows_how_many_picks_could_not_be_judged_for_the_wanted_kind() -> None:
    """GH #347: a side whose new books carry only "Fiction" must not read as good as one whose books are judged."""
    from agentic_librarian.evals.records import Pick

    def kind_case(case_id: str) -> Case:
        return Case.model_validate(
            {
                "id": case_id,
                "reader": "cosy",
                "steps": [
                    {"say": "A mystery?", "expect": {"move": "recommend", "picks": {"must_have_genres": ["myster"]}}}
                ],
            }
        )

    def with_picks(case: Case, *genres: tuple[str, ...]) -> CaseRecord:
        picks = tuple(
            Pick(f"p{n}", f"w{n}", f"Book {n}", n, "shown", None, (), None, (), {}, g) for n, g in enumerate(genres)
        )
        record = _record(case)
        return replace(record, steps=(replace(record.steps[0], picks=picks),))

    cases = [kind_case(f"k{i}") for i in range(5)]
    base = [_repeat("b-run-0", [_result(c, {}, f"b-{c.id}", record=with_picks(c, ("Mystery",))) for c in cases])]
    candidate = [
        _repeat(
            "c-run-0", [_result(c, {}, f"c-{c.id}", record=with_picks(c, ("Mystery",), ("Fiction",))) for c in cases]
        )
    ]

    text = comparison_markdown(_compare(base, candidate), None)

    assert (
        "Picks of the steps that state a wanted kind, the base side: 5 picks, 5 of the kind, 0 not, 0 could not" in text
    )
    assert (
        "the candidate side: 10 picks, 5 of the kind, 0 not, 5 could not be judged (0 with no genre, 5 with shelf"
        in text
    )


def test_steps_that_never_ran_do_not_pull_the_median_time_down() -> None:
    """GH #347: a run stopped at its cap records its remaining steps as not run, at 0.0 s; they are no replies."""
    from agentic_librarian.evals.records import NOT_RUN

    base = _side("b", {f"c{i}": [True] for i in range(6)})
    candidate = _side("c", {f"c{i}": [True] for i in range(6)})
    stopped = [
        replace(
            r,
            record=replace(
                r.record,
                steps=(replace(r.record.steps[0], seconds=0.0, error="not run: stopped", error_kind=NOT_RUN),),
            ),
        )
        for r in candidate[0].cases[3:]
    ]
    candidate[0] = replace(candidate[0], cases=(*candidate[0].cases[:3], *stopped))
    assert _compare(base, candidate).median_seconds == (2.0, 2.0)


def test_compare_warns_when_the_candidate_brings_more_picks_that_could_not_be_judged() -> None:
    """GH #347: a side can read better only by bringing more books with "Fiction" alone; compare says so."""
    from agentic_librarian.evals.records import Pick

    def kind_case(case_id: str) -> Case:
        return Case.model_validate(
            {
                "id": case_id,
                "reader": "cosy",
                "steps": [
                    {"say": "A mystery?", "expect": {"move": "recommend", "picks": {"must_have_genres": ["myster"]}}}
                ],
            }
        )

    def with_picks(case: Case, *genres: tuple[str, ...]) -> CaseRecord:
        picks = tuple(
            Pick(f"p{n}", f"w{n}", f"Made-up {n}", n, "shown", None, (), None, (), {}, g) for n, g in enumerate(genres)
        )
        record = _record(case)
        return replace(record, steps=(replace(record.steps[0], picks=picks),))

    cases = [kind_case(f"k{i}") for i in range(5)]
    base = [
        _repeat(
            "b-run-0", [_result(c, {}, f"b-{c.id}", record=with_picks(c, ("Mystery",), ("Thriller",))) for c in cases]
        )
    ]
    candidate = [
        _repeat(
            "c-run-0", [_result(c, {}, f"c-{c.id}", record=with_picks(c, ("Mystery",), ("Fiction",))) for c in cases]
        )
    ]
    text = comparison_markdown(_compare(base, candidate), None)
    assert "The candidate side has more picks that could not be judged (5 against 0)" in text
    assert "Picks that could not be judged:" in text and "`k0`, step 1: 'Made-up 1'" in text
    assert "50.0% pooled over picks when the picks that could not be judged count as not of the kind" in text
    same = comparison_markdown(_compare(candidate, [replace(candidate[0], run_id="c-run-1")]), None)
    assert "more picks that could not be judged" not in same


def test_a_small_measured_cost_is_shown_to_four_decimals_on_both_sides() -> None:
    """GH #190: two decimals showed a Claude smoke turn's $0.0043 as $0.00."""
    base = [replace(r, metrics={"measured_usd": 0.0043}) for r in _side("b", {"c1": [True]})]
    candidate = [replace(r, metrics={"measured_usd": 1.5}) for r in _side("c", {"c1": [True]})]

    markdown = comparison_markdown(_compare(base, candidate), None)

    assert "Measured cost of the runs: base $0.0043, candidate $1.50" in markdown


def test_a_comparison_with_a_claude_side_labels_models_explorer_and_names_the_claude_explorer() -> None:
    """GH #190: the base on Gemini, the candidate on Claude; one row each for the scouts' model and the Explorer."""
    claude = {
        **PARAMS,
        "models.explorer": "gemini-3.5-flash-lite",
        "settings.CHAT_PROVIDER": "claude",
        "settings.CLAUDE_EXPLORER_MODEL": "claude-haiku-5-5",
    }
    base = _side("b", {"c1": [True]}, params={**PARAMS, "models.explorer": "gemini-3.5-flash-lite"})
    candidate = _side("c", {"c1": [True]}, params=claude)

    markdown = comparison_markdown(_compare(base, candidate), None)

    assert f"| {report.SCOUTS_MODEL_LABEL} | gemini-3.5-flash-lite | gemini-3.5-flash-lite |" in markdown
    assert f"| {report.CLAUDE_EXPLORER_LABEL} | (not on Claude) | claude-haiku-5-5 |" in markdown
