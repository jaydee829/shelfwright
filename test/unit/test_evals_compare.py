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
from agentic_librarian.evals.labels import count_preferences
from agentic_librarian.evals.records import CaseRecord, ModelCall, ReaderState, StepRecord
from agentic_librarian.evals.report import CaseResult, RepeatResult
from agentic_librarian.evals.rubrics import Rubric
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
SERVER = "http://localhost:5000"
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


def test_every_scorer_and_measure_has_an_explicit_direction() -> None:
    measures = cost_and_speed(_record(_case("c0")), PRICES)

    assert set(SCORER_FUNCTIONS) <= set(compare.DIRECTIONS)
    assert set(measures) <= set(compare.DIRECTIONS)
    assert compare.DIRECTIONS["refusal_rate"] == compare.LOWER
    assert compare.DIRECTIONS["cost_usd_per_step"] == compare.LOWER
    assert compare.DIRECTIONS["seconds_per_step"] == compare.LOWER
    assert compare.DIRECTIONS["holdout_closeness"] == compare.HIGHER
    assert compare.direction_of("judge.fits") == compare.HIGHER
    assert compare.direction_of("someone_elses_scorer") is None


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


def _judge_feedback(name: str, value: Any, *, version: str = "2", rationale: str | None = None) -> Any:
    from mlflow.entities import AssessmentSource, AssessmentSourceType, Feedback

    return Feedback(
        name=name,
        value=value,
        source=AssessmentSource(source_type=AssessmentSourceType.LLM_JUDGE, source_id=f"claude:{JUDGE_MODEL}"),
        metadata={"rubric_version": version, "rubric_sha256": SHA, "judge_model": JUDGE_MODEL},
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


def test_judge_column_dropped_on_rubric_mismatch() -> None:
    """Base judged under rubric version 1, candidate under the current version 2: judge.fits
    has no counting verdict on the base side, so its row is left out with a warning; a judge
    judged at the current version on both sides keeps its row."""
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
                        _judge_feedback("judge.fits", True, version="1"),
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
    preferred = {"owner.preference": "candidate better"}
    candidate = [replace(r, cases=tuple(replace(c, labels=preferred) for c in r.cases)) for r in candidate]

    found = _compare(base, candidate, preferences=count_preferences(c for r in candidate for c in r.cases))
    markdown = comparison_markdown(found, SERVER)

    headings = [line for line in markdown.splitlines() if line.startswith("## ")]
    assert headings == [
        "## What each side ran",
        "## Failed turns per side",
        "## Per scorer",
        "## Cost and speed (per message step)",
        "## Cases that changed",
        "## The owner's preferences",
        "## How to read this",
    ]
    assert "paired bootstrap over cases" in markdown and "2 repeats per side" in markdown
    assert "by chance" in markdown and "p-value" not in markdown
    assert "a change must not make any code scorer worse beyond noise" in markdown
    assert f"{SERVER}/#/experiments/7/runs/b-run-0" in markdown and f"{SERVER}/#/experiments/7/runs/c-run-1" in markdown
    assert "candidate better: 12" in markdown
    assert "winner" not in markdown.lower().replace("picks no winner", "")
    row = next(line for line in markdown.splitlines() if line.startswith("| pick_count |"))
    assert "50.0%" in row and "100.0%" in row and "6" in row


def test_the_owner_preferences_section_is_left_out_when_none_exist() -> None:
    cases = [f"c{i}" for i in range(5)]
    found = _compare(_side("b", {c: [True] for c in cases}), _side("c", {c: [True] for c in cases}))

    assert "## The owner's preferences" not in comparison_markdown(found, None)
