"""The run summary: counting rules, spread across repeats, persona overlap, the markdown.

The maths runs on hand-built repeats; one test reads real evaluation runs back from a
throwaway sqlite MLflow store. Nothing here opens a database or calls a model.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agentic_librarian.agents.genre_list import SEED_GENRES
from agentic_librarian.evals import report
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import ModelPrice, Prices
from agentic_librarian.evals.records import CaseRecord, ModelCall, Pick, ReaderState, StepRecord
from agentic_librarian.evals.report import CaseResult, RepeatResult, summarise_repeats, to_markdown
from agentic_librarian.evals.rubrics import PROMPT_FORMAT_VERSION, Rubric
from agentic_librarian.evals.verdicts import JudgeContext
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY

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
    "prompt.librarian.version": "3",
    "prompt.librarian.sha256": "ab" * 32,
    "prompt.analyst.version": "1",
    "prompt.analyst.sha256": "cd" * 32,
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


def test_report_sums_the_renamed_measure() -> None:
    unknown = ModelCall("Explorer", "m", None, 10, 0, None)
    results = [_result(c, {}, record=_record(c, calls=(unknown,))) for c in CASES[:2]]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    assert summary.measures["explorer_calls_without_search_count"] == 2
    assert "search_queries_unknown" not in summary.measures


def test_untraced_and_early_failed_steps_add_up_missing_metrics_as_zero() -> None:
    one = RepeatResult("r1", PARAMS, {"steps_calls_not_traced": 2.0}, (_result(CASES[0], {}),))
    two = RepeatResult("r2", PARAMS, {"steps_failed_before_model_call": 1.0}, (_result(CASES[0], {}),))
    summary = summarise_repeats([one, two], PRICES)

    assert (summary.steps_calls_not_traced, summary.steps_failed_before_model_call) == (2, 1)
    markdown = to_markdown(summary)
    assert "whose model calls were not traced: 2" in markdown
    assert "failed before their first model call: 1" in markdown
    quiet = to_markdown(summarise_repeats([RepeatResult("r3", PARAMS, {}, (_result(CASES[0], {}),))], PRICES))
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
        if not key.startswith("prompt."):
            assert f"| {key} | {value} |" in markdown
    # Prompts get their own table: name, version and the digest's first 12 characters.
    assert "| librarian | 3 | abababababab |" in markdown and "| analyst | 1 | cdcdcdcdcdcd |" in markdown
    assert "ab" * 32 not in markdown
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


def test_each_runs_case_count_is_carried_and_shown() -> None:
    summary = summarise_repeats(_two_repeats(), PRICES)

    assert summary.cases_read == (5, 5)
    assert summary.warnings == ()
    markdown = to_markdown(summary)
    assert "| run-1 | 5 |" in markdown and "| run-2 | 5 |" in markdown
    assert markdown.index("Cases read") < markdown.index("## All cases")


def test_a_run_with_no_cases_is_refused_naming_the_run() -> None:
    with pytest.raises(report.EmptyRunError, match="run-empty"):
        summarise_repeats([_two_repeats()[0], RepeatResult("run-empty", PARAMS, {}, ())], PRICES)


def test_repeats_of_one_configuration_reading_different_case_counts_are_warned_about() -> None:
    first, second = _two_repeats()
    short = RepeatResult("run-2", PARAMS, {}, second.cases[:3])
    other_config = RepeatResult("run-3", {**PARAMS, "config.name": "other"}, {}, second.cases[:1])
    summary = summarise_repeats([first, short, other_config], PRICES)

    (warning,) = summary.warnings
    assert "baseline" in warning and "run-1: 5" in warning and "run-2: 3" in warning
    assert f"Warning: {warning}" in to_markdown(summary)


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


def test_summarise_reads_back_what_the_real_suite_writes(
    mlflow_store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """run_suite with only the database steps and the case runner faked: the parameters,
    the prompt artifacts, the cost metrics and the scorer feedback are the suite's own."""
    import mlflow
    from mlflow.genai.scorers import scorer

    from agentic_librarian.evals import runner, suite
    from agentic_librarian.evals.config import EvalConfig, SpendLedger
    from agentic_librarian.evals.scorers import mlflow_scorers

    def configure(uri: str, experiment: str) -> str:
        os.environ["MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION"] = "true"
        mlflow.set_tracking_uri(uri)
        if mlflow.get_experiment_by_name(experiment) is None:
            mlflow.create_experiment(experiment, artifact_location=(tmp_path / "artifacts").as_uri())
        return mlflow.set_experiment(experiment).experiment_id

    calls: dict[str, int] = {}
    model_call = ModelCall("Librarian", "m", None, 1000, 10, None)
    picks = {"one": 3, "two": 1, "three": 3}

    def fake_run_case(case: Case, **kwargs: object) -> CaseRecord:
        calls[case.id] = calls.get(case.id, 0) + 1
        fields: dict[str, object] = {
            "turn_id": "t",
            "picks": tuple(_pick(f"{case.id}-w{i}") for i in range(picks[case.id])),
            "model_calls": (model_call,),
        }
        if calls[case.id] == 2 and case.id == "two":
            fields["model_calls"] = ()  # ran, but the trace caught no model call
        if calls[case.id] == 2 and case.id == "three":
            fields.update(model_calls=(), picks=(), error="RuntimeError: failed before the model")
        return CaseRecord(case_id=case.id, reader=case.reader, steps=(runner._step_record(case, 0, **fields),))

    monkeypatch.setattr(suite, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(suite, "_template_readers", lambda url, readers: ({"cosy": None}, date.today()))
    monkeypatch.setattr(suite, "read_manifest", lambda url: type("M", (), {"snapshot_id": "20261215"})())
    monkeypatch.setattr(suite, "_template_reader_counts", lambda url, users: {})
    monkeypatch.setattr(suite, "_template_vocabulary", lambda url: SEED_VOCABULARY)
    monkeypatch.setattr(suite, "_template_genres", lambda url: SEED_GENRES)
    names = CatalogNames({"Heist": UUID(int=1)}, {"Heist": 3}, {"Fantasy": 4}, {"Dark": 2}, 9)
    monkeypatch.setattr(suite, "_template_names", lambda url: names)
    monkeypatch.setattr(suite, "template_work_ids", lambda url: frozenset())
    monkeypatch.setattr(suite, "_check_usage", lambda manager, records: None)
    monkeypatch.setattr(suite, "configure_tracing", configure)
    monkeypatch.setattr(
        suite, "create_run_database", lambda admin, template, key: f"postgresql://u:p@localhost/eval_run_{key}"
    )
    monkeypatch.setattr(suite, "migrate_run_database", lambda url: "abcdef123456")
    monkeypatch.setattr(suite, "drop_run_database", lambda admin, name: None)
    monkeypatch.setattr(suite, "run_case", fake_run_case)
    monkeypatch.setattr(suite, "_git_state", lambda: ("abc123", False))
    prices = tmp_path / "prices.toml"
    prices.write_text(
        'search_per_1000_usd = 10.0\nsearch_source = "t"\nsearch_read_on = 2026-12-01\n'
        '[models.m]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\nsource = "t"\nread_on = 2026-12-01\n',
        encoding="utf-8",
    )

    @scorer(name="always_breaks")
    def always_breaks(outputs: dict) -> bool:
        raise RuntimeError("scorer bug")

    config = EvalConfig(
        name="t",
        models=dict.fromkeys(("librarian", "analyst", "critic", "explorer"), "m"),
        repeats=2,
        workers=1,
        max_usd=5.0,
    )
    cases = [_case("one", tags=("smoke",)), _case("two"), _case("three")]
    # The second repeat has unmeasured steps, so the suite stops after it with this error.
    with pytest.raises(suite.UnmeasuredCallsError):
        suite.run_suite(
            config,
            cases,
            admin_url="postgresql://u:p@localhost/postgres",
            template="eval_base_20261215",
            tracking_uri=mlflow_store,
            experiment="report-round-trip",
            scorers=[*mlflow_scorers(), always_breaks],
            prices_path=prices,
            ledger=SpendLedger(tmp_path / "spend.json"),
        )
    experiment = mlflow.get_experiment_by_name("report-round-trip")
    runs = mlflow.search_runs([experiment.experiment_id], output_format="list", order_by=["attributes.start_time ASC"])
    run_ids = [run.info.run_id for run in runs]

    summary = report.summarise(run_ids, prices_path=prices)

    assert len(run_ids) == 2 and summary.run_ids == tuple(run_ids)
    assert summary.cases_read == (3, 3)
    assert summary.params[0]["config.name"] == "t" and summary.measured_usd > 0
    assert (summary.steps_calls_not_traced, summary.steps_failed_before_model_call) == (1, 1)
    # Repeat 1: one and three present 3 (pass), two presents 1 (fail). Repeat 2: three errored.
    pick_count = summary.scorers["pick_count"]
    assert (pick_count.passed, pick_count.failed, pick_count.not_checkable, pick_count.scorer_errors) == (3, 2, 1, 0)
    assert pick_count.spread == (pytest.approx(0.5), pytest.approx(2 / 3))
    assert summary.by_tag["smoke"]["pick_count"].passed == 2
    assert summary.scorers["always_breaks"].scorer_errors == 6

    markdown = to_markdown(summary)
    assert "whose model calls were not traced: 1" in markdown
    assert "failed before their first model call: 1" in markdown
    assert all(f"| {run_id} | 3 |" in markdown for run_id in run_ids)
    versions = suite.prompt_versions(SEED_VOCABULARY, SEED_GENRES, names)
    assert set(versions) == {
        "analyst",
        "analyst_profile",
        "explorer",
        "critic",
        "critic_verdict",
        "librarian",
        "analyst_profile_genres",
        "critic_genres",
        "librarian_genres",
        "librarian_ideas",
        "analyst_ideas",
        "explorer_ideas",
        "librarian_ideas_critic",
        "critic_ideas",
        "analyst_ideas_words",
    }
    for name, prompt in versions.items():
        assert f"| {name} | {prompt.version} | {prompt.sha256[:12]} |" in markdown


# --- errors, reroutes and prices (what was measured) ------------------------------------------


def _errored(case: Case, error_kind: str | None) -> CaseResult:
    from dataclasses import replace

    record = _record(case)
    step = replace(record.steps[0], error="boom", error_kind=error_kind)
    return _result(case, {"pick_count": None}, record=replace(record, steps=(step,)))


def test_errored_steps_and_cases_are_counted_by_kind_per_repeat() -> None:
    cases = [_case(f"e{i}") for i in range(10)]
    results = [_errored(cases[0], "timed_out"), _errored(cases[1], None)]
    results += [_result(c, {"pick_count": True}) for c in cases[2:]]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)

    (errors,) = summary.errors
    assert errors.message_steps == 10 and errors.errored_cases == 2
    # An old record without a kind: no model call, so it failed before one.
    assert errors.by_kind == {"timed_out": 1, "failed_before_model_call": 1}
    assert errors.share == pytest.approx(0.2)
    text = to_markdown(summary)
    assert "timed_out" in text and "failed_before_model_call" in text
    # 20% is past the 10% warning line, but not past the 20% exit line.
    assert any("20.0% of its message steps errored" in w for w in summary.warnings)
    assert summary.too_many_errors is False


def test_a_run_with_more_than_a_fifth_errored_makes_the_report_fail() -> None:
    cases = [_case(f"e{i}") for i in range(4)]
    results = [_errored(cases[0], "call_ceiling"), *(_result(c, {"pick_count": True}) for c in cases[1:])]
    summary = summarise_repeats([_repeat("run-1", results)], PRICES)
    assert summary.too_many_errors is True


def test_answering_models_are_listed_per_agent_and_a_reroute_warns() -> None:
    calls = (ModelCall("Librarian", "m", "m-001", 10, 1, None), ModelCall("Explorer", "m", "other-model", 10, 1, None))
    summary = summarise_repeats(
        [_repeat("run-1", [_result(CASES[0], {}, record=_record(CASES[0], calls=calls))])], PRICES
    )
    assert summary.answering_models == {"Explorer": ("other-model",), "Librarian": ("m-001",)}
    assert any("rerouted" in w for w in summary.warnings)
    text = to_markdown(summary)
    assert "other-model" in text and "m-001" in text


def test_a_prices_file_unlike_the_runs_is_warned_about() -> None:
    params = {**PARAMS, "prices_sha256": "0" * 64}
    repeat = RepeatResult(run_id="run-1", params=params, metrics={}, cases=(_result(CASES[0], {}),))
    summary = summarise_repeats([repeat], PRICES, prices_sha256="1" * 64)
    assert any("prices file" in w for w in summary.warnings)
    same = summarise_repeats([repeat], PRICES, prices_sha256="0" * 64)
    assert not any("prices file" in w for w in same.warnings)


# --- chained Librarian turns (Interactions API) ------------------------------------------------


def _turns(*turn_calls: tuple[ModelCall, ...]) -> CaseRecord:
    """A record with one message step per entry, each holding those model calls, a press between."""
    case = _case("chain")
    steps = []
    for number, calls in enumerate(turn_calls, start=1):
        base = _record(case, calls=calls).steps[0]
        steps.append(replace(base, index=len(steps) + 1, turn_id=f"t{number}"))
        steps.append(replace(base, index=len(steps) + 1, kind="press", turn_id=None, model_calls=()))
    return CaseRecord(case_id=case.id, reader=case.reader, steps=tuple(steps))


def _librarian(interaction_id: str | None, previous: str | None = None) -> ModelCall:
    return ModelCall(
        "Librarian", "m", None, 100, 10, None, interaction_id=interaction_id, previous_interaction_id=previous
    )


def _critic(interaction_id: str | None, previous: str | None = None) -> ModelCall:
    return ModelCall(
        "Critic", "m", None, 100, 10, None, interaction_id=interaction_id, previous_interaction_id=previous
    )


def test_chained_turns_are_counted_from_model_calls() -> None:
    # Each turn's first Librarian request continues the newest id the previous turn returned;
    # later calls in a turn chain within it, which is not what is counted.
    chained = _turns(
        (_librarian("i-1"), _critic(None), _librarian("i-2", previous="i-1")),
        (_librarian("i-3", previous="i-2"), _librarian("i-4", previous="i-3")),
        (_librarian("i-5", previous="i-4"),),
    )
    off = _turns((_librarian(None),), (_librarian(None), _librarian(None)), (_librarian(None),))

    assert report.chained_librarian_turns(chained) == 2
    assert report.chained_librarian_turns(off) == 0


def test_ids_returned_on_every_turn_without_a_request_carrying_one_count_zero() -> None:
    # The broken-store case: the switch is on (every response has an id), nothing was chained.
    broken = _turns((_librarian("i-1"),), (_librarian("i-2"),), (_librarian("i-3"),))

    assert report.chained_librarian_turns(broken) == 0


def test_a_request_carrying_a_stale_id_is_not_counted() -> None:
    record = _turns(
        (_librarian("i-1"),),
        (_librarian("i-2", previous="i-1"),),
        # Continues turn 1's interaction, not turn 2's newest.
        (_librarian("i-3", previous="i-1"),),
        # The first LIBRARIAN call decides, whatever a specialist did first.
        (_critic("x", previous="i-3"), _librarian("i-4", previous="i-3")),
    )

    assert report.chained_librarian_turns(record) == 2


def test_an_old_record_without_interaction_ids_counts_zero() -> None:
    stored = _record(_case("old"), calls=(ModelCall("Librarian", "m", None, 1, 1, None),)).to_dict()
    for step in stored["steps"]:
        for call in step["model_calls"]:
            for key in ("interaction_id", "previous_interaction_id", "total_tokens"):
                call.pop(key, None)

    loaded = CaseRecord.from_dict(stored)
    assert loaded.steps[0].model_calls[0].previous_interaction_id is None
    assert loaded.steps[0].model_calls[0].total_tokens is None
    assert report.chained_librarian_turns(loaded) == 0


def test_chained_turns_are_summed_and_shown_for_every_run() -> None:
    chained = _turns((_librarian("i-1"),), (_librarian("i-2", previous="i-1"),))
    case = _case("chain")
    with_chain = [_repeat("run-1", [_result(case, {}, record=chained)]), _repeat("run-2", [_result(case, {})])]
    label = "Chained Librarian turns (Interactions API; turns whose first Librarian request continued the previous turn's interaction)"

    summary = summarise_repeats(with_chain, PRICES)
    assert summary.chained_librarian_turns == (1, 0)
    assert f"{label}: 1 (per run: 1, 0)" in to_markdown(summary)

    plain = summarise_repeats(_two_repeats(), PRICES)
    assert plain.chained_librarian_turns == (0, 0)
    assert f"{label}: 0 (per run: 0, 0)" in to_markdown(plain)


def test_model_calls_without_usage_are_counted_and_shown_for_every_run() -> None:
    case = _case("usage")
    missing = _record(
        case, calls=(ModelCall("Librarian", "m", None, 0, 0, None), ModelCall("Critic", "m", None, 50, 5, None))
    )
    repeats = [_repeat("run-1", [_result(case, {}, record=missing)]), _repeat("run-2", [_result(case, {})])]

    assert report.model_calls_without_usage(missing) == 1
    summary = summarise_repeats(repeats, PRICES)
    assert summary.model_calls_without_usage == (1, 0)
    assert "- Model calls without usage (zero input tokens, priced at $0): 1 (per run: 1, 0)" in to_markdown(summary)
    plain = summarise_repeats(_two_repeats(), PRICES)
    assert "- Model calls without usage (zero input tokens, priced at $0): 0 (per run: 0, 0)" in to_markdown(plain)


def test_the_recorded_total_is_set_against_input_plus_output_for_all_agents_and_the_librarian() -> None:
    case = _case("totals")
    calls = (
        ModelCall("Librarian", "m", None, 100, 10, None, total_tokens=130),
        ModelCall("Librarian", "m", None, 40, 4, None, total_tokens=44),
        ModelCall("Critic", "m", None, 20, 2, None, total_tokens=22),
        # No total recorded: left out of both sides.
        ModelCall("Critic", "m", None, 7, 7, None),
    )
    summary = summarise_repeats([_repeat("run-1", [_result(case, {}, record=_record(case, calls=calls))])], PRICES)
    recorded = (
        "the total as recorded by ADK (reported by the API, or filled in by ADK as input plus output when the API"
        " omits it)"
    )

    assert summary.token_totals == (3, 176, 196)
    assert summary.librarian_token_totals == (2, 154, 174)
    markdown = to_markdown(summary)
    assert (
        f"- Model calls whose response gave a total token count: 3; their input + output tokens: 176; {recorded}: 196"
        in markdown
    )
    assert (
        f"- Librarian model calls whose response gave a total token count: 2; their input + output tokens: 154;"
        f" {recorded}: 174" in markdown
    )


# --- judge feedback and the owner's labels ----------------------------------------------------

GOLDEN = Path(__file__).parent / "golden" / "evals_report_judge_free.md"


def test_the_report_of_a_run_without_judge_feedback_is_unchanged() -> None:
    """The expected text is what the report printed before judge columns existed (part 1's output)."""
    summary = summarise_repeats(_two_repeats(), PRICES)

    assert to_markdown(summary) == GOLDEN.read_text(encoding="utf-8")


class _Trace:
    """Just enough of an MLflow trace for ``_case_result``: its assessments, no spans."""

    def __init__(self, assessments: list[Any]) -> None:
        self.info = SimpleNamespace(trace_id="tr-1")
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


def _rubric(name: str, version: int = 2) -> Rubric:
    return Rubric(name=name, version=version, question="Q?", instructions="I.", applies_to=["recommend"], sha256=SHA)


CONTEXT = JudgeContext(rubrics={n: _rubric(n) for n in ("cur", "err", "old", "other")}, model=JUDGE_MODEL)


def _feedback(
    name: str,
    value: Any = None,
    *,
    kind: str = "CODE",
    version: str | None = "2",
    sha: str = SHA,
    model: str = JUDGE_MODEL,
    at: str | None = None,
    created: int | None = None,
    error: bool = False,
    rationale: str | None = None,
    prompt_format: str | None = str(PROMPT_FORMAT_VERSION),
) -> Any:
    from mlflow.entities import AssessmentError, AssessmentSource, AssessmentSourceType, Feedback

    metadata = None
    if kind == "LLM_JUDGE":
        metadata = {"rubric_version": version, "rubric_sha256": sha, "judge_model": model}
        if prompt_format is not None:
            metadata["prompt_format"] = prompt_format
        if at is not None:
            metadata["judged_at"] = at
    return Feedback(
        name=name,
        value=None if error else value,
        error=AssessmentError(error_code="E", error_message="failed") if error else None,
        source=AssessmentSource(
            source_type=getattr(AssessmentSourceType, kind), source_id=f"claude:{model}" if kind == "LLM_JUDGE" else "x"
        ),
        metadata=metadata,
        rationale=rationale,
        create_time_ms=created,
        last_update_time_ms=created,
    )


def _expectation() -> Any:
    from mlflow.entities import Expectation

    return Expectation(name="case", value=_case("c0").model_dump(mode="json"))


def test_one_trace_through_case_result_keeps_each_source_in_its_own_place() -> None:
    """A code score, an old-version verdict, an error, a current verdict and a human label."""
    trace = _Trace(
        [
            _expectation(),
            _feedback("pick_count", True, rationale="code says"),
            _feedback("judge.old", True, kind="LLM_JUDGE", version="1", at="2026-12-16T10:00:00+00:00"),
            _feedback("judge.err", kind="LLM_JUDGE", error=True, at="2026-12-16T10:00:00+00:00"),
            _feedback("judge.cur", kind="LLM_JUDGE", error=True, at="2026-12-16T09:00:00+00:00"),
            _feedback("judge.cur", False, kind="LLM_JUDGE", at="2026-12-16T10:00:00+00:00", rationale="judge says"),
            _feedback("judge.cur", "yes", kind="HUMAN", rationale="owner comment"),
            _feedback("pick_count", "no", kind="HUMAN"),
        ]
    )

    result = report._case_result(trace, CONTEXT)

    assert result.scores == {"pick_count": True, "judge.cur": False, "judge.err": None}
    assert result.errors == {"judge.err"}  # the earlier error on judge.cur is not an error: a verdict counts
    assert result.uncounted_judges == {"judge.old"}
    assert result.judge_versions == {"judge.cur": 2}  # of the verdicts that count, and of no error
    assert result.labels == {"judge.cur": True, "pick_count": False}
    assert result.rationales == {"pick_count": "code says", "judge.cur": "judge says", "judge.err": ""}
    assert result.trace_id == "tr-1"


def test_the_latest_counting_verdict_wins_whatever_order_they_are_read_in() -> None:
    older = _feedback("judge.cur", True, kind="LLM_JUDGE", at="2026-12-16T09:00:00+00:00")
    newer = _feedback("judge.cur", False, kind="LLM_JUDGE", at="2026-12-16T10:30:00+00:00")

    for order in ([older, newer], [newer, older]):
        assert report._case_result(_Trace([_expectation(), *order]), CONTEXT).scores == {"judge.cur": False}


def test_a_verdict_without_judged_at_is_ordered_by_its_creation_time() -> None:
    first = _feedback("judge.cur", True, kind="LLM_JUDGE", created=1_000)
    second = _feedback("judge.cur", False, kind="LLM_JUDGE", created=2_000)

    assert report._case_result(_Trace([_expectation(), second, first]), CONTEXT).scores == {"judge.cur": False}


def test_a_verdict_from_another_model_file_or_version_does_not_count() -> None:
    other_model = _feedback("judge.cur", True, kind="LLM_JUDGE", model="claude-other")
    other_sha = _feedback("judge.cur", True, kind="LLM_JUDGE", sha="b" * 64)
    other_version = _feedback("judge.cur", True, kind="LLM_JUDGE", version="1")
    unknown_rubric = _feedback("judge.customised", True, kind="LLM_JUDGE")

    result = report._case_result(
        _Trace([_expectation(), other_model, other_sha, other_version, unknown_rubric]), CONTEXT
    )

    assert result.scores == {} and result.errors == frozenset()
    assert result.uncounted_judges == {"judge.cur", "judge.customised"}


def test_a_verdict_from_another_prompt_format_or_none_does_not_count() -> None:
    """The prompt's wording is part of what a verdict measured (rubrics.PROMPT_FORMAT_VERSION)."""
    older_format = _feedback("judge.cur", True, kind="LLM_JUDGE", prompt_format=str(PROMPT_FORMAT_VERSION - 1))
    unstamped = _feedback("judge.cur", True, kind="LLM_JUDGE", prompt_format=None)

    for feedback in (older_format, unstamped):
        result = report._case_result(_Trace([_expectation(), feedback]), CONTEXT)

        assert result.scores == {} and result.errors == frozenset() and result.uncounted_judges == {"judge.cur"}


def test_an_error_from_another_version_is_not_a_scorer_error_either() -> None:
    old_error = _feedback("judge.cur", kind="LLM_JUDGE", error=True, version="1")

    result = report._case_result(_Trace([_expectation(), old_error]), CONTEXT)

    assert result.scores == {} and result.errors == frozenset() and result.uncounted_judges == {"judge.cur"}


def test_without_the_rubric_files_judge_feedback_is_not_scored() -> None:
    trace = _Trace([_expectation(), _feedback("pick_count", True), _feedback("judge.cur", True, kind="LLM_JUDGE")])

    result = report._case_result(trace, None)

    assert result.scores == {"pick_count": True} and result.uncounted_judges == {"judge.cur"}


def test_a_human_label_named_like_a_scorer_or_a_rubric_never_becomes_a_score() -> None:
    trace = _Trace(
        [_expectation(), _feedback("judge.cur", "no", kind="HUMAN"), _feedback("pick_count", "yes", kind="HUMAN")]
    )

    result = report._case_result(trace, CONTEXT)

    assert result.scores == {} and result.errors == frozenset()
    assert result.labels == {"judge.cur": False, "pick_count": True}


def test_an_unknown_label_string_is_kept_as_it_was_written() -> None:
    trace = _Trace(
        [
            _expectation(),
            _feedback("owner.preference", "candidate better", kind="HUMAN"),
            _feedback("judge.cur", "Cannot  Tell", kind="HUMAN"),
        ]
    )

    assert report._case_result(trace, CONTEXT).labels == {"owner.preference": "candidate better", "judge.cur": None}


def _judged(case: Case, name: str, verdict: bool | None, label: Any = "absent", *, rationale: str = "") -> CaseResult:
    return CaseResult(
        case=case,
        record=_record(case),
        scores={name: verdict},
        labels={} if label == "absent" else {name: label},
        rationales={name: rationale},
    )


def test_the_report_says_which_judges_are_checked_and_which_are_not() -> None:
    cases = [_case(f"c{i}") for i in range(14)]
    checked = [_judged(c, "judge.fits", True, label=i != 0) for i, c in enumerate(cases[:13])]  # 12 of 13 agree
    unchecked = [_judged(c, "judge.reasons", True, label=True) for c in cases[:4]]
    unlabelled = [_judged(cases[13], "judge.empty", False)]

    markdown = to_markdown(summarise_repeats([_repeat("run-1", [*checked, *unchecked, *unlabelled])], PRICES))

    assert "- judge.fits: agreement 92% on 13 labels (checked)" in markdown
    assert "- judge.reasons: unchecked: 4 labels" in markdown
    assert "- judge.empty: unchecked: 0 labels" in markdown


def test_a_judge_with_enough_labels_but_low_agreement_is_unchecked_and_says_why() -> None:
    cases = [_case(f"c{i}") for i in range(10)]
    results = [_judged(c, "judge.fits", True, label=i < 5) for i, c in enumerate(cases)]

    markdown = to_markdown(summarise_repeats([_repeat("run-1", results)], PRICES))

    assert "- judge.fits: unchecked: agreement 50% on 10 labels, below 80%" in markdown


def test_judge_feedback_that_was_not_counted_is_a_warning() -> None:
    case = _case("c0")
    results = [replace(_result(case, {"pick_count": True}), uncounted_judges=frozenset({"judge.cur", "judge.err"}))]
    unavailable = _repeat("run-2", results)
    unavailable = replace(unavailable, judges_unavailable=True)

    counted = summarise_repeats([_repeat("run-1", results)], PRICES)
    unread = summarise_repeats([unavailable], PRICES)

    assert any("2 judge feedbacks were not counted" in w for w in counted.warnings)
    assert any("rubric files could not be loaded" in w for w in unread.warnings)


def test_a_judge_failure_in_a_real_readers_case_keeps_its_rationale_out_of_the_report() -> None:
    real = _case("secret_case_id", reader="reader_a")
    made_up = _case("open_case_id")
    results = [
        _judged(real, "judge.fits", False, rationale="ZQX-RATIONALE-REAL"),
        _judged(made_up, "judge.fits", False, rationale="ZQX-RATIONALE-OPEN"),
    ]

    markdown = to_markdown(summarise_repeats([_repeat("run-1", results)], PRICES))

    assert "ZQX-RATIONALE-REAL" not in markdown and "secret_case_id" not in markdown
    assert "ZQX-RATIONALE-OPEN" in markdown
    assert "1 failure in the real readers' cases (details are not written down)" in markdown


def test_a_human_label_does_not_overwrite_the_judge_score(mlflow_store: str, tmp_path: Path) -> None:
    import mlflow
    from mlflow.entities import AssessmentSource, AssessmentSourceType

    mlflow.set_tracking_uri(mlflow_store)
    experiment = mlflow.create_experiment("labels", artifact_location=(tmp_path / "a").as_uri())
    case = _case("c0")
    with mlflow.start_run(experiment_id=experiment) as run:
        with mlflow.start_span(name="case", span_type="CHAIN") as span:
            span.set_inputs({"case_id": case.id})
            trace_id = span.trace_id
        mlflow.flush_trace_async_logging()
        mlflow.log_expectation(trace_id=trace_id, name="case", value=case.model_dump(mode="json"))
    metadata = {
        "rubric_version": "2",
        "rubric_sha256": SHA,
        "judge_model": JUDGE_MODEL,
        "prompt_format": str(PROMPT_FORMAT_VERSION),
    }
    mlflow.log_feedback(trace_id=trace_id, name="pick_count", value=True)
    mlflow.log_feedback(
        trace_id=trace_id,
        name="judge.cur",
        value=False,
        source=AssessmentSource(source_type=AssessmentSourceType.LLM_JUDGE, source_id=f"claude:{JUDGE_MODEL}"),
        metadata=metadata,
    )
    human = AssessmentSource(source_type=AssessmentSourceType.HUMAN, source_id="owner")
    mlflow.log_feedback(trace_id=trace_id, name="judge.cur", value="yes", source=human, rationale="owner's comment")
    mlflow.log_feedback(trace_id=trace_id, name="pick_count", value="no", source=human)

    (result,) = report.read_repeat(run.info.run_id, CONTEXT).cases

    assert result.scores == {"pick_count": True, "judge.cur": False}
    assert result.labels == {"judge.cur": True, "pick_count": False}
    assert result.errors == frozenset() and result.trace_id == trace_id
    assert result.rationales["judge.cur"] == ""  # the owner's comment is not the judge's rationale


# --- fix round 1 ------------------------------------------------------------------------------


def test_equal_judged_at_is_broken_by_creation_time_in_either_read_order() -> None:
    at = "2026-12-16T10:00:00+00:00"
    first = _feedback("judge.cur", True, kind="LLM_JUDGE", at=at, created=1_000)
    second = _feedback("judge.cur", False, kind="LLM_JUDGE", at=at, created=2_000)

    for order in ([first, second], [second, first]):
        assert report._case_result(_Trace([_expectation(), *order]), CONTEXT).scores == {"judge.cur": False}


def test_a_code_feedback_named_like_a_judge_is_not_a_judge_score() -> None:
    sneaky = _feedback("judge.cur", True)  # source CODE
    unprefixed = _feedback("fits", True, kind="LLM_JUDGE")

    result = report._case_result(_Trace([_expectation(), sneaky, unprefixed]), CONTEXT)

    assert result.scores == {} and result.uncounted_judges == {"judge.cur", "fits"}


def test_a_label_older_than_the_earliest_counting_verdict_is_marked_stale() -> None:
    old_label = _feedback("judge.cur", "yes", kind="HUMAN", created=1_000)
    verdict = _feedback("judge.cur", True, kind="LLM_JUDGE", at="2026-12-16T10:00:00+00:00")

    result = report._case_result(_Trace([_expectation(), old_label, verdict]), CONTEXT)

    assert result.labels == {"judge.cur": True} and result.stale_labels == {"judge.cur"}


def test_a_judge_free_run_reads_nothing_across_the_experiment(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the experiment was read")

    monkeypatch.setattr(report, "read_experiment", boom)
    judge_free = [replace(r, experiment_id="7") for r in _two_repeats()]

    assert report.experiment_agreement(judge_free, CONTEXT) is None
    judged = [_repeat("run-1", [_judged(_case("c0"), "judge.cur", True)])]
    judged = [replace(judged[0], experiment_id="7")]
    with pytest.raises(AssertionError, match="experiment was read"):
        report.experiment_agreement(judged, CONTEXT)


def test_a_judge_rationale_is_one_line_in_the_failures_list() -> None:
    results = [_judged(_case("open_case_id"), "judge.fits", False, rationale="first line\n\n  second   line")]

    markdown = to_markdown(summarise_repeats([_repeat("run-1", results)], PRICES))

    assert "- repeat 1, `open_case_id`, judge.fits: first line second line\n" in markdown


# --- final review fix wave: applicable traces without a verdict ---------------------------------


def test_a_case_result_knows_which_rubrics_apply_to_its_case() -> None:
    note_rubric = Rubric(
        name="note", version=2, question="Q?", instructions="I.", applies_to=["note"], needs=["note"], sha256=SHA
    )
    profile_rubric = Rubric(
        name="profile",
        version=2,
        question="Q?",
        instructions="I.",
        applies_to=["recommend"],
        needs=["reader_profile"],
        sha256=SHA,
    )
    context = JudgeContext(rubrics={"cur": _rubric("cur"), "note": note_rubric, "profile": profile_rubric}, model="m")
    holdout = Case.model_validate({**_case("h0").model_dump(mode="json"), "holdout": True})

    plain = report._case_result(_Trace([_expectation()]), context)
    held = report._case_result(_Trace([_ExpectationOf(holdout)]), context)

    # No step has a case note; a profile rubric is not applied to a hold-out case (as the judge pass decides).
    assert plain.judge_applicable == {"judge.cur", "judge.profile"}
    assert held.judge_applicable == {"judge.cur"}
    assert report._case_result(_Trace([_expectation()]), None).judge_applicable == frozenset()


def _ExpectationOf(case: Case) -> Any:  # noqa: N802 - reads as the value it builds
    from mlflow.entities import Expectation

    return Expectation(name="case", value=case.model_dump(mode="json"))


def test_the_report_says_how_many_applicable_traces_have_no_counting_verdict() -> None:
    applicable = frozenset({"judge.fits"})
    results = [
        replace(_judged(_case("c0"), "judge.fits", True), judge_applicable=applicable),
        replace(_judged(_case("c1"), "judge.fits", None), judge_applicable=applicable),
        replace(_result(_case("c2"), {"pick_count": True}), judge_applicable=applicable),
        replace(
            _result(_case("c3"), {"judge.fits": None}, errors=frozenset({"judge.fits"})), judge_applicable=applicable
        ),
    ]

    summary = summarise_repeats([_repeat("run-1", results)], PRICES)
    markdown = to_markdown(summary)

    # A cannot-tell verdict counts as a verdict; an error and an unjudged trace do not.
    assert summary.judge_coverage == {"judge.fits": (2, 4)}
    assert "- judge.fits: 2 of 4 applicable case traces have no counting verdict" in markdown
    # Some of them can never be judged; the heading says so and how to tell.
    assert report.MISSING_VERDICT_REASONS in markdown
    for reason in ("has not reached it", "can never get one", "errored", "profile is empty", "set to none"):
        assert reason in report.MISSING_VERDICT_REASONS
    assert "plans 0 judge calls" in report.MISSING_VERDICT_REASONS


def test_a_fully_judged_rubric_says_every_applicable_trace_has_a_verdict() -> None:
    results = [replace(_judged(_case("c0"), "judge.fits", True), judge_applicable=frozenset({"judge.fits"}))]

    markdown = to_markdown(summarise_repeats([_repeat("run-1", results)], PRICES))

    assert "- judge.fits: 0 of 1 applicable case traces have no counting verdict" in markdown


# --- GH #347: picks that cannot be judged for the wanted kind, and reply times ----------------


def _kind_case(case_id: str, reader: str = "thriller_no_romance") -> Case:
    return Case.model_validate(
        {
            "id": case_id,
            "reader": reader,
            "steps": [
                {"say": "A mystery?", "expect": {"move": "recommend", "picks": {"must_have_genres": ["myster"]}}}
            ],
        }
    )


def test_the_report_shows_how_many_picks_could_not_be_judged_for_the_wanted_kind() -> None:
    kind = _kind_case("mystery")
    picks = (
        replace(_pick("w1", "An Unwanted Guest"), genres=("Mystery",)),
        replace(_pick("w2", "The Dark"), genres=("Fiction",)),
        replace(_pick("w3", "Poison"), genres=()),
        replace(_pick("w4", "Endurance"), genres=("Nonfiction",)),
    )
    plain = _case("plain")
    summary = summarise_repeats(
        [_repeat("run-1", [_result(kind, {}, record=_record(kind, picks)), _result(plain, {})])], PRICES
    )

    counts = summary.wanted_kind
    assert (counts.picks, counts.wanted, counts.other, counts.no_genre, counts.shelf_labels_only) == (4, 1, 1, 1, 1)
    markdown = to_markdown(summary)
    line = next(
        line for line in markdown.splitlines() if line.startswith("Picks of the steps that state a wanted kind")
    )
    assert "4 picks" in line and "1 of the kind" in line and "1 not" in line
    assert "2 could not be judged (1 with no genre, 1 with shelf labels alone such as 'Fiction')" in line
    assert "not counted as right" in line


def test_no_wanted_kind_line_when_no_step_states_a_kind() -> None:
    assert "Picks of the steps that state a wanted kind" not in to_markdown(summarise_repeats(_two_repeats(), PRICES))


def test_the_report_gives_the_median_and_slowest_reply_and_each_runs_first_turn_apart() -> None:
    cases = [_case(f"t{i}") for i in range(3)]
    records = [
        replace(_record(c, seconds=s), steps=(replace(_record(c, seconds=s).steps[0], started_ns=start),))
        for c, s, start in zip(cases, (20.0, 10.0, 12.0), (0, 30 * 10**9, 50 * 10**9), strict=True)
    ]
    summary = summarise_repeats(
        [_repeat("run-1", [_result(c, {}, record=r) for c, r in zip(cases, records, strict=True)])], PRICES
    )

    times = summary.reply_times
    assert (times.every.mean, times.every.median, times.every.slowest) == (pytest.approx(14.0), 12.0, 20.0)
    assert (times.first.count, times.rest.median) == (1, 11.0)
    assert summary.measures["seconds_per_step"] == pytest.approx(14.0)
    markdown = to_markdown(summary)
    assert "## Time per reply (message steps)" in markdown
    assert "| All message steps | 3 | 14.0 | 12.0 | 20.0 |" in markdown
    assert "| Each run's first turn | 1 | 20.0 | 20.0 | 20.0 |" in markdown


def _kind_picks(*genres: tuple[str, ...], prefix: str = "Made-up Book") -> tuple[Pick, ...]:
    return tuple(replace(_pick(f"w{n}", f"{prefix} {n}"), genres=g) for n, g in enumerate(genres))


def _section(markdown: str) -> str:
    """The wanted-kind lines under the scorer table: the first such line and what follows until the next blank."""
    lines = markdown.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Picks of the steps that state a wanted kind"))
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    return "\n".join(lines[start:end])


def _two_kind_cases() -> tuple[list[Case], list[CaseRecord]]:
    """Case A: a mystery and a "Fiction"-only book; case B: a mystery and two romances. Under the current rule A's
    share is 1 of 1 and B's 1 of 3: mean of the cases' shares 66.7%, pooled over picks 2 of 4 = 50.0%, and 2 of 5 =
    40.0% when the unjudged pick counts as not of the kind."""
    a, b = _kind_case("mystery-a"), _kind_case("mystery-b")
    return [a, b], [
        _record(a, _kind_picks(("Mystery",), ("Fiction",))),
        _record(b, _kind_picks(("Mystery",), ("Romance",), ("Romance",))),
    ]


def test_a_run_scored_under_the_earlier_rule_shows_its_stored_scores_and_the_current_rules_figures() -> None:
    """GH #347: a report re-reads the scores stored on the traces; a run made before the shelf-label rule keeps the
    old rule's scores in the table, so the line under it says so and gives the current rule's figures beside them,
    the share by the table's own measure (the mean of the cases' shares) and pooled over picks, each labelled."""
    cases, records = _two_kind_cases()
    # As the earlier rule scored them: "Fiction" counted as the wrong kind in case A.
    stored = [
        {"wanted_kind_in_picks": False, "wanted_kind_share": 0.5},
        {"wanted_kind_in_picks": False, "wanted_kind_share": 1 / 3},
    ]
    results = [_result(c, v, record=r) for c, v, r in zip(cases, stored, records, strict=True)]
    text = _section(to_markdown(summarise_repeats([_repeat("run-old", results)], PRICES)))

    assert "the scores stored when the run was made, under an earlier rule" in text
    assert (
        "stored: `wanted_kind_in_picks` passed 0 of 2 cases judged, `wanted_kind_share` 41.7% (mean of the cases'"
        " shares)" in text
    )
    assert "current rule: steps passed 0 of 1 judged, cases passed 0 of 1 judged" in text
    assert "share 66.7% (mean of the cases' shares, the table's measure)" in text
    assert "50.0% pooled over picks (picks that could not be judged left out)" in text
    assert "40.0% pooled over picks when the picks that could not be judged count as not of the kind" in text


def test_a_run_scored_under_the_current_rule_shows_the_tables_share_and_says_nothing_of_an_earlier_rule() -> None:
    cases, records = _two_kind_cases()
    stored = [
        {"wanted_kind_in_picks": None, "wanted_kind_share": 1.0},
        {"wanted_kind_in_picks": False, "wanted_kind_share": 1 / 3},
    ]
    results = [_result(c, v, record=r) for c, v, r in zip(cases, stored, records, strict=True)]
    summary = summarise_repeats([_repeat("run-new", results)], PRICES)
    markdown = to_markdown(summary)
    text = _section(markdown)

    assert "earlier rule" not in text
    assert summary.scorers["wanted_kind_share"].mean == pytest.approx(2 / 3)
    assert "| wanted_kind_share | 0 | 0 | 0 | 0 | mean 0.667 (a rate) |" in markdown
    assert "share 66.7% (mean of the cases' shares, the table's measure)" in text
    assert "50.0% pooled over picks" in text


def test_a_stored_share_of_the_integer_one_is_the_same_as_one_point_zero() -> None:
    kind = _kind_case("mystery")
    record = _record(kind, _kind_picks(("Mystery",), ("Fiction",)))
    stored = {"wanted_kind_in_picks": None, "wanted_kind_share": 1}
    text = _section(
        to_markdown(summarise_repeats([_repeat("run-int", [_result(kind, stored, record=record)])], PRICES))
    )
    assert "earlier rule" not in text


def test_the_picks_that_could_not_be_judged_are_listed_for_made_up_readers_and_counted_for_real_ones() -> None:
    made_up = _kind_case("mystery-made-up")
    real = _kind_case("mystery-real", reader="reader_a")
    many = _kind_picks(*[("Fiction",)] * 12)
    results = [
        _result(made_up, {}, record=_record(made_up, many)),
        _result(real, {}, record=_record(real, _kind_picks(("General",), prefix="Secret Real Title"))),
    ]
    text = _section(to_markdown(summarise_repeats([_repeat("run-list-1234", results)], PRICES)))
    assert "- run run-list, `mystery-made-up`, step 1: 'Made-up Book 0' (genres: Fiction)" in text
    assert "'Made-up Book 9'" in text and "'Made-up Book 10'" not in text
    assert "and 2 more" in text
    assert "Secret Real Title" not in text and "mystery-real" not in text
    assert "1 in the real readers' cases (not named)" in text


def test_a_small_measured_cost_is_shown_to_four_decimals_and_a_dollar_or_more_as_before() -> None:
    """The first Claude smoke turn cost $0.0043 and the report said $0.00 (GH #190)."""
    small = summarise_repeats([_repeat("run-1", [_result(CASES[0], {"pick_count": True})], usd=0.0043377)], PRICES)
    whole = summarise_repeats(_two_repeats(), PRICES)

    assert "Measured cost of the runs: $0.0043\n" in to_markdown(small)
    assert "Measured cost of the runs: $1.00\n" in to_markdown(whole)


_CLAUDE_PARAMS = {
    **PARAMS,
    "models.explorer": "gemini-3.5-flash-lite",
    "settings.CHAT_PROVIDER": "claude",
    "settings.CLAUDE_DEFAULT_MODEL": "claude-haiku-5-5",
}


@pytest.mark.parametrize(
    ("settings", "explorer"),
    [
        ({"settings.CLAUDE_EXPLORER_MODEL": "claude-sonnet-5-5"}, "claude-sonnet-5-5"),
        # Unset: the route's default setting, as `core.claude_models.resolve` takes it.
        ({}, "claude-haiku-5-5"),
    ],
)
def test_on_a_claude_run_models_explorer_says_it_is_the_scouts_and_the_claude_explorer_is_shown(
    settings: dict[str, str], explorer: str
) -> None:
    """GH #190: `models.explorer` holds GROUNDING_MODEL, the look-up scouts' Gemini model; on a Claude run it read as if
    the Explorer had run on Gemini. The stored key is unchanged; only the row's label says what it is."""
    params = {**_CLAUDE_PARAMS, **settings}
    run = replace(_repeat("run-1", [_result(CASES[0], {"pick_count": True})]), params=params)

    markdown = to_markdown(summarise_repeats([run], PRICES))

    assert f"| {report.SCOUTS_MODEL_LABEL} | gemini-3.5-flash-lite |" in markdown
    assert "| models.explorer |" not in markdown
    assert f"| {report.CLAUDE_EXPLORER_LABEL} | {explorer} |" in markdown
    assert params["models.explorer"] == "gemini-3.5-flash-lite"  # what is stored is not touched


def test_on_a_gemini_run_models_explorer_reads_as_before_and_no_claude_row_appears() -> None:
    params = {**PARAMS, "models.explorer": "gemini-3.5-flash-lite"}
    run = replace(_repeat("run-1", [_result(CASES[0], {"pick_count": True})]), params=params)

    markdown = to_markdown(summarise_repeats([run], PRICES))

    assert "| models.explorer | gemini-3.5-flash-lite |" in markdown
    assert report.CLAUDE_EXPLORER_LABEL not in markdown and report.SCOUTS_MODEL_LABEL not in markdown
