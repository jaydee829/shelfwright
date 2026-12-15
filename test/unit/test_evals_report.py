"""The run summary: counting rules, spread across repeats, persona overlap, the markdown.

The maths runs on hand-built repeats; one test reads real evaluation runs back from a
throwaway sqlite MLflow store. Nothing here opens a database or calls a model.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from agentic_librarian.evals import report
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import ModelPrice, Prices
from agentic_librarian.evals.records import CaseRecord, ModelCall, Pick, ReaderState, StepRecord
from agentic_librarian.evals.report import CaseResult, RepeatResult, summarise_repeats, to_markdown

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
    "models.librarian": "m",
    "git_revision": "abc123",
    "git_dirty": "False",
    "snapshot_id": "20261215",
    "case_set_hash": "f" * 64,
    "prompt_sha256.librarian": "1" * 64,
    "today": "2026-12-15",
}


def _case(case_id: str, reader: str = "cosy", tags: tuple[str, ...] = (), say: str = "Something to read?") -> Case:
    return Case.model_validate(
        {"id": case_id, "reader": reader, "tags": list(tags), "steps": [{"say": say, "expect": {"move": "recommend"}}]}
    )


def _pick(work_id: str, title: str = "A Book") -> Pick:
    return Pick(
        pitch_id=f"p-{work_id}",
        work_id=work_id,
        title=title,
        position=0,
        state="pitched",
        justification=None,
        because_tropes=(),
        because_title=None,
        tropes=(),
        styles={},
        genres=(),
    )


def _record(case: Case, picks: tuple[Pick, ...] = (), calls: tuple[ModelCall, ...] = (), seconds: float = 2.0):
    step = StepRecord(
        index=1,
        kind="message",
        turn_id="t1",
        text=case.steps[0].say or "",
        reply="ok",
        tool_calls=(),
        model_calls=calls,
        picks=picks,
        refusals=(),
        state_before=EMPTY,
        state_after=EMPTY,
        seconds=seconds,
        error=None,
        applicable=True,
    )
    return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,))


def _result(
    case: Case,
    scores: dict[str, bool | float | None],
    *,
    errors: frozenset[str] = frozenset(),
    record: CaseRecord | None = None,
    rationales: dict[str, str] | None = None,
) -> CaseResult:
    return CaseResult(
        case=case,
        record=record if record is not None else _record(case),
        scores=scores,
        errors=errors,
        rationales=rationales or {},
    )


def _repeat(run_id: str, results: list[CaseResult], usd: float = 0.5) -> RepeatResult:
    return RepeatResult(run_id=run_id, params=PARAMS, metrics={"measured_usd": usd}, cases=tuple(results))


CASES = [_case(f"c{i}", tags=("smoke",) if i < 2 else ("recommend",)) for i in range(5)]


def _two_repeats() -> list[RepeatResult]:
    # Repeat 1: 3 of 4 checkable pass, one not checkable. Repeat 2: 4 of 4 pass, one scorer error.
    first = [
        _result(CASES[0], {"pick_count": True}),
        _result(CASES[1], {"pick_count": True}),
        _result(CASES[2], {"pick_count": False}, rationales={"pick_count": "step 1: presented 2 picks, wanted 3"}),
        _result(CASES[3], {"pick_count": True}),
        _result(CASES[4], {"pick_count": None}),
    ]
    second = [
        _result(CASES[0], {"pick_count": True}),
        _result(CASES[1], {"pick_count": True}),
        _result(CASES[2], {"pick_count": True}),
        _result(CASES[3], {"pick_count": True}),
        _result(CASES[4], {"pick_count": None}, errors=frozenset({"pick_count"})),
    ]
    return [_repeat("run-1", first), _repeat("run-2", second)]


def test_pass_rate_pools_repeats_and_spread_is_the_per_repeat_min_and_max() -> None:
    summary = summarise_repeats(_two_repeats(), PRICES)

    tally = summary.scorers["pick_count"]
    assert (tally.passed, tally.failed, tally.not_checkable, tally.scorer_errors) == (7, 1, 1, 1)
    assert tally.pass_rate == pytest.approx(0.875)
    assert tally.spread == (pytest.approx(0.75), pytest.approx(1.0))
    assert summary.run_ids == ("run-1", "run-2")
    assert summary.measured_usd == pytest.approx(1.0)


def test_tags_get_their_own_tallies_with_their_own_spread() -> None:
    summary = summarise_repeats(_two_repeats(), PRICES)

    smoke = summary.by_tag["smoke"]["pick_count"]
    assert (smoke.passed, smoke.failed, smoke.not_checkable, smoke.scorer_errors) == (4, 0, 0, 0)
    assert smoke.spread == (1.0, 1.0)
    recommend = summary.by_tag["recommend"]["pick_count"]
    assert (recommend.passed, recommend.failed, recommend.not_checkable, recommend.scorer_errors) == (3, 1, 1, 1)
    assert recommend.spread == (pytest.approx(0.5), pytest.approx(1.0))


def test_nothing_checkable_is_no_rate_not_zero_or_one_hundred_percent() -> None:
    results = [_result(CASES[0], {"why_grounded": None}), _result(CASES[1], {"why_grounded": None})]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    tally = summary.scorers["why_grounded"]
    assert tally.pass_rate is None and tally.spread is None
    assert tally.not_checkable == 2
    markdown = to_markdown(summary)
    row = next(line for line in markdown.splitlines() if line.startswith("| why_grounded "))
    assert "n/a" in row and "0.0%" not in row and "100.0%" not in row


def test_a_scorer_error_is_neither_a_pass_nor_a_fail() -> None:
    results = [_result(CASES[0], {"presented": None}, errors=frozenset({"presented"}))]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    tally = summary.scorers["presented"]
    assert (tally.passed, tally.failed, tally.not_checkable, tally.scorer_errors) == (0, 0, 0, 1)
    assert tally.pass_rate is None


def test_a_rate_scorer_is_averaged_not_counted_as_pass_or_fail() -> None:
    results = [_result(CASES[0], {"refusal_rate": 0.5}), _result(CASES[1], {"refusal_rate": 0.0})]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    tally = summary.scorers["refusal_rate"]
    assert (tally.passed, tally.failed) == (0, 0)
    assert tally.mean == pytest.approx(0.25)
    assert tally.pass_rate is None


def test_persona_overlap_pairs_different_personas_on_the_same_generic_request() -> None:
    cosy = _case("generic-cosy", reader="cosy", tags=("generic",))
    dark = _case("generic-dark", reader="dark", tags=("generic",))
    cosy_again = _case("generic-cosy-2", reader="cosy", tags=("generic",))
    other_request = _case("generic-other", reader="dark", tags=("generic",), say="Something funny?")
    untagged = _case("plain", reader="dark")
    results = [
        _result(cosy, {}, record=_record(cosy, (_pick("w1"), _pick("w2"), _pick("w3")))),
        _result(dark, {}, record=_record(dark, (_pick("w2"), _pick("w3"), _pick("w4")))),
        # Same persona as `cosy`: not a pair. Different request: not a pair. Not generic: ignored.
        _result(cosy_again, {}, record=_record(cosy_again, (_pick("w9"),))),
        _result(other_request, {}, record=_record(other_request, (_pick("w1"), _pick("w2"), _pick("w3")))),
        _result(untagged, {}, record=_record(untagged, (_pick("w1"), _pick("w2"), _pick("w3")))),
    ]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    # cosy vs dark: {w2, w3} / {w1..w4} = 0.5; cosy-2 vs dark: {} / {w2, w3, w4, w9} = 0.
    assert summary.overlap_pairs == 2
    assert summary.persona_overlap == pytest.approx(0.25)


def test_persona_overlap_is_none_without_a_pair() -> None:
    lone = _case("generic-cosy", reader="cosy", tags=("generic",))
    summary = summarise_repeats([_repeat("run-1", [_result(lone, {})])], PRICES)

    assert summary.persona_overlap is None and summary.overlap_pairs == 0
    assert "Persona overlap: n/a" in to_markdown(summary)


def test_cost_and_speed_are_weighted_by_message_steps() -> None:
    call = ModelCall("Librarian", "m", None, 1_000_000, 0, None)
    one = _record(CASES[0], calls=(call,), seconds=2.0)
    two = _record(CASES[1], calls=(call, call, call), seconds=4.0)
    summary = summarise_repeats(
        [_repeat("run-1", [_result(CASES[0], {}, record=one), _result(CASES[1], {}, record=two)])], PRICES
    )

    assert summary.measures["message_steps"] == 2
    assert summary.measures["model_calls_per_step"] == pytest.approx(2.0)
    assert summary.measures["cost_usd_per_step"] == pytest.approx(2.0)
    assert summary.measures["seconds_per_step"] == pytest.approx(3.0)


def test_untraced_and_early_failed_steps_add_up_missing_metrics_as_zero() -> None:
    one = RepeatResult("r1", PARAMS, {"steps_calls_not_traced": 2.0}, ())
    two = RepeatResult("r2", PARAMS, {"steps_failed_before_model_call": 1.0}, ())
    summary = summarise_repeats([one, two], PRICES)

    assert (summary.steps_calls_not_traced, summary.steps_failed_before_model_call) == (2, 1)
    markdown = to_markdown(summary)
    assert "whose model calls were not traced: 2" in markdown
    assert "failed before their first model call: 1" in markdown
    quiet = to_markdown(summarise_repeats([RepeatResult("r3", PARAMS, {}, ())], PRICES))
    assert "not traced" not in quiet and "before their first model call" not in quiet


def test_markdown_names_every_scorer_the_parameters_and_the_not_checkable_counts() -> None:
    results = [
        _result(CASES[0], {"pick_count": True, "no_held_back": None, "refusal_rate": 0.25}),
        _result(CASES[2], {"pick_count": False, "no_held_back": True, "refusal_rate": None}),
    ]
    markdown = to_markdown(summarise_repeats([_repeat("run-1", results)], PRICES))

    for name in ("pick_count", "no_held_back", "refusal_rate"):
        assert f"| {name} |" in markdown
    assert "Not checkable" in markdown
    held_back = next(line for line in markdown.splitlines() if line.startswith("| no_held_back "))
    assert [cell.strip() for cell in held_back.strip("|").split("|")][:5] == ["no_held_back", "1", "0", "1", "0"]
    for key, value in PARAMS.items():
        assert f"| {key} | {value} |" in markdown
    assert markdown.index("| config.name |") < markdown.index("| pick_count |")
    assert "run-1" in markdown


def test_markdown_lists_synthetic_failures_with_their_evidence() -> None:
    markdown = to_markdown(summarise_repeats(_two_repeats(), PRICES))

    assert "c2" in markdown and "presented 2 picks, wanted 3" in markdown


def test_markdown_never_names_a_real_readers_titles_or_works() -> None:
    marker = "MARKER-TITLE-7f3a"
    real = _case("real-a-generic", reader="reader_a", tags=("generic",))
    synthetic = _case("synthetic-generic", reader="cosy", tags=("generic",))
    record = _record(real, (_pick("work-marker-1d2e", title=marker),))
    results = [
        _result(
            real,
            {"no_already_read": False, "pick_count": True},
            record=record,
            rationales={"no_already_read": f"step 1: pick 1 {marker!r} (work work-marker-1d2e) is already read"},
        ),
        _result(synthetic, {"no_already_read": True, "pick_count": True}, record=_record(synthetic, (_pick("w1"),))),
    ]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)
    markdown = to_markdown(summary)

    assert marker not in markdown
    assert "work-marker-1d2e" not in markdown
    assert "real-a-generic" not in markdown
    # Its counts still reach the totals.
    assert summary.scorers["no_already_read"].failed == 1
    assert "1 failure in the real readers' cases" in markdown


def test_the_real_readers_are_the_ones_the_copy_knows() -> None:
    from agentic_librarian.evals.readers import READER_EMAIL_ENV

    assert frozenset(READER_EMAIL_ENV) == report.REAL_READERS


# --- reading runs back from MLflow ------------------------------------------------------------


@pytest.fixture()
def mlflow_store(tmp_path: Path) -> Iterator[str]:
    """A throwaway tracking store, with MLflow's process-wide tracking settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path / 'mlflow.db').as_posix()}"
    try:
        yield uri
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved_uri
        mlflow.tracking.fluent._active_experiment_id = saved_experiment


def test_summarise_reads_cases_scores_and_records_back_from_mlflow(mlflow_store: str, tmp_path: Path) -> None:
    import mlflow
    from mlflow.genai.scorers import scorer

    from agentic_librarian.evals.scorers import mlflow_scorers

    mlflow.set_tracking_uri(mlflow_store)
    mlflow.set_experiment("report-round-trip")
    os.environ["MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION"] = "True"
    prices = tmp_path / "prices.toml"
    prices.write_text(
        'search_per_1000_usd = 10.0\nsearch_source = "t"\nsearch_read_on = 2026-12-01\n'
        '[models.m]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\nsource = "t"\nread_on = 2026-12-01\n',
        encoding="utf-8",
    )
    cases = {c.id: c for c in (_case("one", tags=("smoke",)), _case("two"))}
    call = ModelCall("Librarian", "m", None, 1000, 10, None)
    picks = {"one": (_pick("w1"), _pick("w2"), _pick("w3")), "two": (_pick("w4"),)}

    @mlflow.trace(name="case", span_type="CHAIN")
    def predict_fn(case_id: str) -> dict:
        return _record(cases[case_id], picks[case_id], (call,)).to_dict()

    @scorer(name="always_breaks")
    def always_breaks(outputs: dict) -> bool:
        raise RuntimeError("scorer bug")

    rows = [
        {
            "inputs": {"case_id": c.id},
            "expectations": {"case": c.model_dump(mode="json")},
            "tags": {"case_id": c.id, "reader": c.reader},
        }
        for c in cases.values()
    ]
    run_ids = []
    for repeat in (1, 2):
        with mlflow.start_run(run_name=f"t-{repeat}") as run:
            mlflow.log_params({"config.name": "t", "snapshot_id": "20261215"})
            mlflow.log_metric("measured_usd", 0.25)
            mlflow.genai.evaluate(data=rows, scorers=[*mlflow_scorers(), always_breaks], predict_fn=predict_fn)
        run_ids.append(run.info.run_id)

    summary = report.summarise(run_ids, prices_path=prices)

    assert summary.run_ids == tuple(run_ids)
    assert summary.params[0]["config.name"] == "t" and summary.measured_usd == pytest.approx(0.5)
    # "one" presents the 3 picks it should, "two" presents 1: pick_count passes one case per repeat.
    pick_count = summary.scorers["pick_count"]
    assert (pick_count.passed, pick_count.failed, pick_count.not_checkable, pick_count.scorer_errors) == (2, 2, 0, 0)
    assert pick_count.spread == (0.5, 0.5)
    assert summary.by_tag["smoke"]["pick_count"].passed == 2
    # No step names tools: not checkable, every case, every repeat.
    assert summary.scorers["tools_expected"].not_checkable == 4
    assert summary.scorers["always_breaks"].scorer_errors == 4
    assert summary.measures["message_steps"] == 4
    assert summary.measures["model_calls_per_step"] == pytest.approx(1.0)
