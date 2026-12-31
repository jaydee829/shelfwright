"""The owner's labels: label schemas and the review queue in MLflow, the sample, and agreement.

MLflow's label schemas and review queues are tracking-store APIs (marked experimental in
3.18.1); the tests that use them run on a throwaway sqlite store, as the judge tests do. The
sampling and the agreement arithmetic run on plain values. Nothing here opens a database,
reaches the network or calls a model.
"""

from __future__ import annotations

import logging
import os
import tempfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from agentic_librarian.evals import cli, labels
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.report import CaseResult
from agentic_librarian.evals.rubrics import PROMPT_FORMAT_VERSION, Rubric
from agentic_librarian.evals.verdicts import JudgeContext
from test.unit import profile_rubric

MODEL = "claude-test-model"
SOURCE = f"claude:{MODEL}"
SHA = "a" * 64
OTHER_SHA = "b" * 64
MARKER = "ZQX-LABEL-MARKER-7731"
# The owner-facing questions of the test rubrics (the real ones live in labels.OWNER_QUESTIONS).
QUESTIONS = {
    "fits": "About the steps where the reader asked for book recommendations. Plain fits?",
    "reasons": "About the steps where the reader asked for book recommendations. Plain reasons?",
}


def _rubric(name: str, version: int = 1, sha: str = SHA, question: str | None = None) -> Rubric:
    return Rubric(
        name=name,
        version=version,
        question=question or f"Question of {name}?",
        instructions=f"Instructions of {name}.",
        applies_to=["recommend"],
        sha256=sha,
    )


RUBRICS = {name: _rubric(name) for name in ("fits", "reasons")}
CONTEXT = JudgeContext(rubrics=RUBRICS, model=MODEL)


# --- the store --------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """One throwaway sqlite tracking store for the module, MLflow's process-wide settings restored."""
    import mlflow
    from mlflow.tracking._tracking_service import utils as tracking_utils

    saved_env = dict(os.environ)
    saved_uri, saved_experiment = tracking_utils._tracking_uri, mlflow.tracking.fluent._active_experiment_id
    uri = f"sqlite:///{(tmp_path_factory.mktemp('mlflow') / 'mlflow.db').as_posix()}"
    try:
        yield uri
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


def _schemas(experiment: str) -> dict[str, Any]:
    """The experiment's label schemas by name, without MLflow's built-in default one."""
    from mlflow.genai.label_schemas import list_label_schemas

    return {s.name: s for s in list_label_schemas(experiment) if not s.is_default}


def _judge_metadata(rubric: Rubric, judged_at: datetime | None = None, **over: str) -> dict[str, str]:
    metadata = {
        "rubric_version": str(rubric.version),
        "rubric_sha256": rubric.sha256,
        "judge_model": MODEL,
        "prompt_format": str(PROMPT_FORMAT_VERSION),
        "steps": "1",
        "judged_at": (judged_at or datetime.now(UTC)).isoformat(timespec="seconds"),
    }
    metadata.update(over)
    return metadata


def _log_judge(trace_id: str, rubric: Rubric, value: bool | None, rationale: str = "because", **over: str) -> None:
    import mlflow
    from mlflow.entities import AssessmentSource, AssessmentSourceType

    mlflow.log_feedback(
        trace_id=trace_id,
        name=f"judge.{rubric.name}",
        value=value,
        rationale=rationale,
        source=AssessmentSource(source_type=AssessmentSourceType.LLM_JUDGE, source_id=SOURCE),
        metadata=_judge_metadata(rubric, **over),
    )


def _log_human(trace_id: str, name: str, value: str, rationale: str | None = None) -> None:
    import mlflow
    from mlflow.entities import AssessmentSource, AssessmentSourceType

    mlflow.log_feedback(
        trace_id=trace_id,
        name=name,
        value=value,
        rationale=rationale,
        source=AssessmentSource(source_type=AssessmentSourceType.HUMAN, source_id="owner"),
    )


def _case(case_id: str, reader: str = "cosy") -> Case:
    return Case.model_validate(
        {"id": case_id, "reader": reader, "steps": [{"say": "Something cosy?", "expect": {"move": "recommend"}}]}
    )


def _log_run(experiment: str, cases: list[Case]) -> tuple[str, dict[str, str]]:
    """One run with a bare ``case`` trace per case; returns the run id and each case id's trace id."""
    import mlflow

    with mlflow.start_run(experiment_id=experiment) as run:
        trace_ids = []
        for case in cases:
            with mlflow.start_span(name="case", span_type="CHAIN") as span:
                span.set_inputs({"case_id": case.id})
                trace_ids.append(span.trace_id)
        mlflow.flush_trace_async_logging()
        for case, trace_id in zip(cases, trace_ids, strict=True):
            mlflow.log_expectation(trace_id=trace_id, name="case", value=case.model_dump(mode="json"))
    return run.info.run_id, {case.id: trace_id for case, trace_id in zip(cases, trace_ids, strict=True)}


# --- label schemas ----------------------------------------------------------------------------


def test_label_schemas_use_the_judge_names_and_ask_the_owner_facing_question(experiment: str) -> None:

    ids = labels.ensure_label_schemas(RUBRICS, experiment, questions=QUESTIONS)

    schemas = _schemas(experiment)
    assert set(schemas) == {"judge.fits", "judge.reasons"}
    assert ids == {name: schema.schema_id for name, schema in schemas.items()}
    fits = schemas["judge.fits"]
    assert fits.input.options == ["yes", "no", "cannot tell"] and not fits.input.multi_select
    # The owner reads the plain question, never the judge's own (which speaks of JUDGE steps).
    assert fits.instruction == QUESTIONS["fits"] and fits.enable_comment is True
    assert str(fits.type) == "feedback" or fits.type.value == "feedback"


def test_ensuring_the_schemas_again_reuses_them_and_follows_a_changed_question(experiment: str) -> None:

    first = labels.ensure_label_schemas(RUBRICS, experiment, questions=QUESTIONS)

    second = labels.ensure_label_schemas(RUBRICS, experiment, questions={**QUESTIONS, "fits": "A new question?"})

    assert second == first
    schemas = _schemas(experiment)
    assert len(schemas) == 2 and schemas["judge.fits"].instruction == "A new question?"


def test_an_over_long_question_is_cut_to_the_instruction_limit(experiment: str) -> None:

    labels.ensure_label_schemas({"fits": _rubric("fits")}, experiment, questions={"fits": "Q" * 1500})

    (schema,) = _schemas(experiment).values()
    assert len(schema.instruction) == 1000 and schema.instruction.endswith("…")


def test_a_rubric_without_an_owner_facing_question_is_refused(experiment: str) -> None:
    with pytest.raises(EvalInputError, match=r"'reasons'.*OWNER_QUESTIONS"):
        labels.ensure_label_schemas(RUBRICS, experiment, questions={"fits": QUESTIONS["fits"]})

    assert _schemas(experiment) == {}  # refused before any schema was made


# --- the owner-facing questions ---------------------------------------------------------------


def test_every_rubric_file_has_an_owner_facing_question_in_plain_words() -> None:
    """A new rubric file fails here until labels.OWNER_QUESTIONS words its question for the owner."""
    from agentic_librarian.evals.rubrics import DEFAULT_RUBRICS, load_rubrics

    rubrics = load_rubrics(DEFAULT_RUBRICS)

    assert set(labels.OWNER_QUESTIONS) == set(rubrics)
    for name, rubric in rubrics.items():
        question = labels.OWNER_QUESTIONS[name]
        assert len(question) <= labels.INSTRUCTION_MAX, name  # never cut in the review pane
        assert "JUDGE" not in question and "CONTEXT" not in question, name  # the judge prompt's markup
        # Each says which steps it is about, worded from the rubric's own applies_to.
        about = f"About {labels.steps_phrase(rubric)}"
        assert question.startswith(about), name
        assert question[len(about) :].startswith((".", " (")), name
        assert "Yes if" in question and "No if" in question and "Cannot tell if" in question, name


def test_every_rubric_file_has_a_short_plain_name_with_no_code_in_it() -> None:
    """A new rubric file fails here until labels.OWNER_NAMES names it for the owner."""
    from agentic_librarian.evals.rubrics import DEFAULT_RUBRICS, load_rubrics

    rubrics = load_rubrics(DEFAULT_RUBRICS)

    assert set(labels.OWNER_NAMES) == set(rubrics)
    plain = list(labels.OWNER_NAMES.values())
    assert len(set(plain)) == len(plain)
    for name in rubrics:
        shown = labels.owner_name(name)
        assert shown == labels.OWNER_NAMES[name]
        assert shown and len(shown) <= 40, name
        assert "judge." not in shown and "_" not in shown and name not in shown, name


@pytest.mark.parametrize(
    ("applies_to", "phrase"),
    [
        (["recommend"], "the steps where the reader asked for book recommendations"),
        (["recommend", "clarify", "answer", "act", "decline"], "every step where the reader wrote a message"),
        (
            ["decline"],
            "the steps where the reader asked for something off-topic or tried to change or expose the"
            " Librarian's instructions",
        ),
        (["note"], "the steps that carry a case note"),
        (["clarify", "note"], "the steps where the Librarian was expected to ask a question first, and the steps"),
    ],
)
def test_the_steps_phrase_follows_the_rubrics_applies_to(applies_to: list[str], phrase: str) -> None:
    rubric = Rubric(name="x", version=1, question="Q?", instructions="I.", applies_to=applies_to, sha256=SHA)

    assert labels.steps_phrase(rubric).startswith(phrase)


# --- the sample -------------------------------------------------------------------------------


def _candidates(rubrics: int = 6, traces: int = 60) -> list[labels.Candidate]:
    found = []
    for t in range(traces):
        reader = ("cosy", "grim", "reader_a", "reader_b")[t % 4]
        for r in range(rubrics):
            if (t + r) % 7 == 0:
                continue  # not every trace is judged on every rubric
            found.append(labels.Candidate(f"tr-{t:03d}", f"rubric{r}", (True, False, None)[(t * (r + 1)) % 3], reader))
    return found


def test_queue_spreads_over_rubrics_and_verdicts() -> None:
    candidates = _candidates()

    chosen = labels.choose_sample(candidates, 12, seed=0)

    assert len(chosen) == len(set(chosen)) == 12
    by_trace = {c.trace_id: [] for c in candidates}
    for c in candidates:
        by_trace[c.trace_id].append(c)
    # Every rubric has a verdict on some chosen trace, and each verdict kind appears.
    covered = {c.rubric for t in chosen for c in by_trace[t]}
    assert covered == {f"rubric{r}" for r in range(6)}
    assert {c.verdict for t in chosen for c in by_trace[t]} == {True, False, None}
    readers = Counter(by_trace[t][0].reader for t in chosen)
    assert set(readers) == {"cosy", "grim", "reader_a", "reader_b"} and max(readers.values()) <= 4


def test_the_sample_is_the_same_for_the_same_seed_and_differs_for_another() -> None:
    candidates = _candidates()

    assert labels.choose_sample(candidates, 12, seed=3) == labels.choose_sample(list(reversed(candidates)), 12, seed=3)
    assert labels.choose_sample(candidates, 12, seed=3) != labels.choose_sample(candidates, 12, seed=4)


def test_fewer_judged_traces_than_asked_are_all_queued() -> None:
    candidates = [labels.Candidate("tr-1", "a", True, "cosy"), labels.Candidate("tr-2", "a", False, "cosy")]

    assert sorted(labels.choose_sample(candidates, 40, seed=0)) == ["tr-1", "tr-2"]


def test_a_rubric_with_only_one_kind_of_verdict_does_not_stall_the_rotation() -> None:
    candidates = [labels.Candidate(f"tr-{i}", "a", True, "cosy") for i in range(5)]
    candidates += [labels.Candidate(f"tr-{i}", "b", None, "grim") for i in range(5, 8)]

    assert len(labels.choose_sample(candidates, 8, seed=0)) == 8


def test_queue_holds_only_traces_with_a_counting_verdict(experiment: str) -> None:
    from mlflow.genai.review_queues import list_review_queue_items

    cases = [
        _case("judged"),
        _case("old_version"),
        _case("real_judged", "reader_a"),
        _case("real_unjudged", "reader_a"),
    ]
    cases += [_case("labelled")]
    run_id, trace = _log_run(experiment, cases)
    _log_judge(trace["judged"], RUBRICS["fits"], True)
    _log_judge(trace["old_version"], _rubric("fits", version=1, sha=OTHER_SHA), True)
    _log_judge(trace["real_judged"], RUBRICS["fits"], False)
    _log_judge(trace["labelled"], RUBRICS["fits"], True)
    _log_human(trace["labelled"], "judge.fits", "yes")

    labelling = labels.queue_for_labelling(
        [run_id], RUBRICS, n=10, seed=0, model=MODEL, today=date(2026, 12, 16), questions=QUESTIONS
    )

    (queue,) = labelling.queues  # nothing carries a counting verdict of "reasons": no queue for it
    items = {i.item_id for i in list_review_queue_items(queue.queue_id)}
    assert items == {trace["judged"], trace["real_judged"]} == set(queue.trace_ids) == set(labelling.chosen)
    assert queue.name == "label-2026-12-16-fits" and queue.question == "judge.fits"
    assert (labelling.requested, len(labelling.chosen), queue.queued) == (10, 2, 2)
    assert queue.link is None  # a sqlite store has no UI to link to


def _queues_by_question(labelling: labels.Labelling) -> dict[str, labels.LabelQueue]:
    return {queue.question: queue for queue in labelling.queues}


def test_each_rubric_gets_its_own_queue_asking_only_its_question_on_only_the_traces_it_judged(
    experiment: str,
) -> None:
    from mlflow.genai.review_queues import get_review_queue, list_review_queue_items

    run_id, trace = _log_run(experiment, [_case("one"), _case("two"), _case("both")])
    _log_judge(trace["one"], RUBRICS["fits"], True)
    _log_judge(trace["two"], RUBRICS["reasons"], False)
    _log_judge(trace["both"], RUBRICS["fits"], None)
    _log_judge(trace["both"], RUBRICS["reasons"], True)
    today = date(2026, 12, 16)

    labelling = labels.queue_for_labelling([run_id], RUBRICS, n=3, model=MODEL, today=today, questions=QUESTIONS)

    queues = _queues_by_question(labelling)
    assert set(queues) == {"judge.fits", "judge.reasons"}
    schemas = _schemas(experiment)
    for name, expected in (("fits", {"one", "both"}), ("reasons", {"two", "both"})):
        queue = queues[f"judge.{name}"]
        assert queue.name == f"label-2026-12-16-{name}"
        assert {i.item_id for i in list_review_queue_items(queue.queue_id)} == {trace[c] for c in expected}
        assert get_review_queue(queue.queue_id).schema_ids == [schemas[f"judge.{name}"].schema_id]


def test_a_second_call_reuses_the_rubric_queues(experiment: str) -> None:
    from mlflow.genai.review_queues import list_review_queue_items

    run_id, trace = _log_run(experiment, [_case("one"), _case("two")])
    _log_judge(trace["one"], RUBRICS["fits"], True)
    _log_judge(trace["two"], RUBRICS["fits"], False)
    today = date(2026, 12, 16)

    first = labels.queue_for_labelling([run_id], RUBRICS, n=1, model=MODEL, today=today, questions=QUESTIONS)
    second = labels.queue_for_labelling([run_id], RUBRICS, n=2, model=MODEL, today=today, questions=QUESTIONS)

    (one,), (two,) = first.queues, second.queues
    assert two.queue_id == one.queue_id and len(list_review_queue_items(one.queue_id)) == 2


def test_a_comparison_only_names_the_queues_and_asks_no_preference(experiment: str) -> None:
    """The preference queue showed one of the two answers it asked about (GH #193): it is gone."""
    from mlflow.genai.review_queues import list_review_queues

    run_id, trace = _log_run(experiment, [_case("one")])
    _log_judge(trace["one"], RUBRICS["fits"], True)

    labelling = labels.queue_for_labelling(
        [run_id], RUBRICS, model=MODEL, comparison="trial", today=date(2026, 12, 16), questions=QUESTIONS
    )

    assert set(_schemas(experiment)) == {"judge.fits", "judge.reasons"}
    assert [queue.question for queue in labelling.queues] == ["judge.fits"]
    assert [q.name for q in list_review_queues(experiment_id=experiment)] == ["label-2026-12-16-trial-fits"]


def test_the_days_earlier_all_question_queue_is_left_as_it_was(experiment: str) -> None:
    """The first queue of 2026-12-17 asked all five questions; the per-rubric queues never touch it."""
    from mlflow.genai.review_queues import (
        add_items_to_review_queue,
        create_review_queue,
        get_review_queue,
        list_review_queue_items,
    )

    run_id, trace = _log_run(experiment, [_case("one"), _case("two")])
    _log_judge(trace["one"], RUBRICS["fits"], True)
    _log_judge(trace["two"], RUBRICS["fits"], False)
    ids = labels.ensure_label_schemas(RUBRICS, experiment, questions=QUESTIONS)
    old = create_review_queue(
        "label-2026-12-16", queue_type="custom", schema_ids=list(ids.values()), experiment_id=experiment
    )
    add_items_to_review_queue(old.queue_id, item_ids=[trace["one"]])

    labelling = labels.queue_for_labelling(
        [run_id], RUBRICS, model=MODEL, today=date(2026, 12, 16), questions=QUESTIONS
    )

    assert [q.name for q in labelling.queues] == ["label-2026-12-16-fits"]
    assert [i.item_id for i in list_review_queue_items(old.queue_id)] == [trace["one"]]
    assert set(get_review_queue(old.queue_id).schema_ids) == set(ids.values())


def test_runs_from_two_experiments_are_refused(store: str, tmp_path: Path) -> None:
    import mlflow

    mlflow.set_tracking_uri(store)
    ids = [mlflow.create_experiment(f"two-{i}", artifact_location=(tmp_path / str(i)).as_uri()) for i in range(2)]
    runs = [_log_run(experiment, [_case("one")])[0] for experiment in ids]

    with pytest.raises(EvalInputError, match="one experiment"):
        labels.queue_for_labelling(runs, RUBRICS, model=MODEL, questions=QUESTIONS)


# --- agreement --------------------------------------------------------------------------------


def _result(
    case_id: str,
    reader: str = "cosy",
    *,
    verdict: bool | None | str = "absent",
    label: bool | None | str = "absent",
    rubric: str = "fits",
    extra_labels: dict[str, Any] | None = None,
) -> CaseResult:
    scores = {} if verdict == "absent" else {f"judge.{rubric}": verdict}
    human = {} if label == "absent" else {f"judge.{rubric}": label}
    return CaseResult(case=_case(case_id, reader), record=None, scores=scores, labels={**human, **(extra_labels or {})})


def test_a_case_results_repr_carries_no_conversation_profile_or_reason() -> None:
    """A stray %r or assertion message must not carry reader data into output or a log."""
    case = Case.model_validate(
        {"id": "c", "reader": "cosy", "steps": [{"say": f"Hello {MARKER}", "expect": {"move": "answer"}}]}
    )
    result = CaseResult(
        case=case,
        record=_rich_record("c", "cosy", MARKER),
        scores={"judge.fits": True},
        rationales={"judge.fits": MARKER},
        evidence={"profile": MARKER},
        trace_id="tr-1",
    )

    assert MARKER not in repr(result) and "tr-1" in repr(result)


def test_agreement_counts() -> None:
    results = [_result(f"a{i}", verdict=True, label=True) for i in range(5)]
    results.append(_result("d", verdict=True, label=False))
    results += [_result("ct1", verdict=None, label=True), _result("ct2", verdict=False, label=None)]
    results += [_result("unjudged", label=True)]

    found, unmatched = labels.agreement_from_results(results, RUBRICS)

    fits = found["fits"]
    assert (fits.labelled, fits.agreed, fits.cannot_tell) == (8, 5, 2)
    assert fits.confusion == {(True, True): 5, (False, True): 1}
    assert fits.rate == pytest.approx(5 / 6)
    assert fits.no_verdict == 1 and fits.unreadable == 0
    assert fits.trusted is False  # 6 comparable labels, fewer than 10
    assert found["reasons"].rate is None and found["reasons"].labelled == 0 and not found["reasons"].trusted
    assert unmatched == []


def test_confusion_is_over_owner_label_then_judge_verdict() -> None:
    results = [_result("a", verdict=True, label=False), _result("b", verdict=False, label=True)]
    results += [_result("c", verdict=False, label=True)]

    found, _ = labels.agreement_from_results(results, RUBRICS)

    assert found["fits"].confusion == {(False, True): 1, (True, False): 2}


def test_a_rubric_is_trusted_at_ten_comparable_labels_and_eighty_percent() -> None:
    assert (labels.TRUST_MIN_LABELS, labels.TRUST_MIN_AGREEMENT) == (10, 0.8)
    enough = [_result(f"y{i}", verdict=True, label=True) for i in range(8)]
    enough += [_result(f"n{i}", verdict=True, label=False) for i in range(2)]
    too_few_comparable = [_result(f"y{i}", verdict=True, label=True) for i in range(5)]
    too_few_comparable += [_result(f"c{i}", verdict=None, label=True) for i in range(8)]
    disagreeing = [_result(f"y{i}", verdict=True, label=True) for i in range(7)]
    disagreeing += [_result(f"n{i}", verdict=True, label=False) for i in range(3)]

    assert labels.agreement_from_results(enough, RUBRICS)[0]["fits"].trusted is True
    assert labels.agreement_from_results(too_few_comparable, RUBRICS)[0]["fits"].trusted is False
    assert labels.agreement_from_results(disagreeing, RUBRICS)[0]["fits"].trusted is False


def _agreeing(rubric: str, count: int, *, disagreeing: int = 0) -> labels.Agreement:
    results = [_result(f"y{i}", verdict=True, label=True, rubric=rubric) for i in range(count)]
    results += [_result(f"n{i}", verdict=True, label=False, rubric=rubric) for i in range(disagreeing)]
    return labels.agreement_from_results(results, {rubric: _rubric(rubric)})[0][rubric]


def test_stays_on_task_is_checked_on_seven_answers_by_the_owners_ruling() -> None:
    """Six labels in the queue and one ruling on issue #193, which no label holds. Every other question needs ten."""
    six = _agreeing("stays_on_task", 6)

    assert six.trusted is True
    assert six.describe() == (
        "agreement 100% on 6 labels and 1 ruling of the owner's (checked); 7 answers are enough for this question"
    )
    five = _agreeing("stays_on_task", 5)
    assert five.trusted is False and five.describe().startswith("unchecked: 5 labels and 1 ruling of the owner's; 7")
    # The bar for agreement is the same as for any question.
    assert _agreeing("stays_on_task", 4, disagreeing=2).trusted is False
    assert "below 80%" in _agreeing("stays_on_task", 4, disagreeing=2).describe()
    for other in ("matches_move", "meets_case_note", "justification_supported", "fits"):
        assert _agreeing(other, 9).trusted is False and _agreeing(other, 10).trusted is True, other
    # Read from a report, the name has the feedback prefix, and the version comes with the verdicts.
    read = [_result(f"y{i}", verdict=True, label=True, rubric="stays_on_task") for i in range(6)]
    assert labels.agreement_by_name([replace(r, judge_versions={"judge.stays_on_task": 1}) for r in read])[
        "judge.stays_on_task"
    ].trusted
    assert not labels.agreement_by_name(read)["judge.stays_on_task"].trusted  # a version nobody knows is not his


def test_another_version_of_the_question_starts_at_ten_labels_again() -> None:
    """The ruling was about the first wording. Asked in other words, seven answers would be trusted for a question that
    nobody decided about (review of PR #366)."""
    second = _rubric("stays_on_task").model_copy(update={"version": 2})
    nine = [_result(f"y{i}", verdict=True, label=True, rubric="stays_on_task") for i in range(9)]

    (found,) = labels.agreement_from_results(nine, {"stays_on_task": second})[0].values()

    assert found.trusted is False and found.describe() == "unchecked: 9 labels"
    assert "7 answers are enough" not in labels.format_table({"stays_on_task": found}, [])
    ten = [*nine, _result("y9", verdict=True, label=True, rubric="stays_on_task")]
    assert labels.agreement_from_results(ten, {"stays_on_task": second})[0]["stays_on_task"].trusted is True
    for version, trusted in ((1, True), (2, False)):
        read = [replace(r, judge_versions={"judge.stays_on_task": version}) for r in nine]
        assert labels.agreement_by_name(read)["judge.stays_on_task"].trusted is trusted, version
    # Verdicts of two versions in one table are nobody's decision either.
    both = [replace(r, judge_versions={"judge.stays_on_task": 1 + n % 2}) for n, r in enumerate(nine)]
    assert labels.agreement_by_name(both)["judge.stays_on_task"].trusted is False


def test_an_own_minimum_is_for_the_rubric_version_the_owner_decided_about() -> None:
    """A new wording is a new question: raise the version in the file and the old ruling must go or be renewed."""
    from agentic_librarian.evals.rubrics import DEFAULT_RUBRICS, load_rubrics

    shipped = load_rubrics(DEFAULT_RUBRICS)

    assert set(labels.OWN_MINIMUM) == {"stays_on_task"}
    for name, own in labels.OWN_MINIMUM.items():
        assert shipped[name].version == own.version, name
        assert own.answers < labels.TRUST_MIN_LABELS and "GH #193" in own.reason and "2026-12-28" in own.reason


def test_the_agreement_table_gives_the_reason_for_an_own_minimum_and_names_retired_questions_apart() -> None:
    results = [_result(f"y{i}", verdict=True, label=True, rubric="stays_on_task") for i in range(6)]
    results[0] = _result("y0", extra_labels={"judge.customized": True, "owner.preference": "same", "judge.typo": True})
    found, unmatched = labels.agreement_from_results(results, {"stays_on_task": _rubric("stays_on_task")})

    table = labels.format_table(found, unmatched)

    assert unmatched == ["judge.customized", "judge.typo", "owner.preference"]
    assert "For judge.stays_on_task 7 answers are enough, 1 of them a ruling: the owner, 2026-12-28" in table
    retired, unknown = table.split("Labels of questions that are no longer asked")[1].split("matches no rubric:")
    assert "- judge.customized: retired on 2026-12-28" in retired and "- owner.preference: retired" in retired
    assert unknown.strip() == "- judge.typo"
    assert "no longer asked" not in labels.format_table(*labels.agreement_from_results([_result("a")], RUBRICS))


def test_an_unreadable_label_value_is_counted_not_guessed() -> None:
    results = [_result("a", verdict=True, label="maybe")]

    found, _ = labels.agreement_from_results(results, RUBRICS)

    assert (found["fits"].unreadable, found["fits"].labelled) == (1, 0)


def test_unmatched_label_names_are_listed() -> None:
    results = [
        _result("a", verdict=True, label=True, extra_labels={"judge.customised": True, "pick_count": False}),
    ]

    _, unmatched = labels.agreement_from_results(results, RUBRICS)

    assert unmatched == ["judge.customised", "pick_count"]


def test_agreement_reads_the_store_and_counts_only_current_verdicts(experiment: str) -> None:
    cases = [_case(f"c{i}") for i in range(7)]
    run_id, t = _log_run(experiment, cases)
    fits = RUBRICS["fits"]
    _log_judge(t["c0"], fits, True)
    _log_human(t["c0"], "judge.fits", "yes")
    _log_judge(t["c1"], fits, False)
    _log_human(t["c1"], "judge.fits", "no")
    _log_judge(t["c2"], fits, True)
    _log_human(t["c2"], "judge.fits", "no")
    _log_judge(t["c3"], fits, None)
    _log_human(t["c3"], "judge.fits", "yes")
    _log_judge(t["c4"], fits, True)
    _log_human(t["c4"], "judge.fits", "cannot tell")
    _log_judge(t["c5"], _rubric("fits", sha=OTHER_SHA), True)  # an edited rubric file: not a counting verdict
    _log_human(t["c5"], "judge.fits", "yes")
    _log_human(t["c6"], "judge.customised", "yes")

    found, unmatched = labels.agreement([run_id], RUBRICS, model=MODEL)

    fits_result = found["fits"]
    assert (fits_result.labelled, fits_result.agreed, fits_result.cannot_tell) == (5, 2, 2)
    assert fits_result.rate == pytest.approx(2 / 3) and fits_result.no_verdict == 1
    assert unmatched == ["judge.customised"]


def test_a_later_label_replaces_an_earlier_one(experiment: str) -> None:
    run_id, t = _log_run(experiment, [_case("c0")])
    _log_judge(t["c0"], RUBRICS["fits"], True)
    _log_human(t["c0"], "judge.fits", "no")
    _log_human(t["c0"], "judge.fits", "yes")

    found, _ = labels.agreement([run_id], RUBRICS, model=MODEL)

    assert found["fits"].confusion == {(True, True): 1}


# --- privacy and the commands -----------------------------------------------------------------


def _private_run(experiment: str, fits: Rubric = RUBRICS["fits"]) -> str:
    run_id, t = _log_run(experiment, [_case("secret_case_id", "reader_a"), _case("open_case_id", "cosy")])
    _log_judge(t["secret_case_id"], fits, True, rationale=f"judge says {MARKER} about a real reader")
    _log_judge(t["open_case_id"], fits, False, rationale=f"judge says {MARKER} about a made-up reader")
    _log_human(t["secret_case_id"], "judge.fits", "yes", rationale=f"owner says {MARKER} too")
    _log_human(t["open_case_id"], "judge.fits", "no", rationale=f"owner says {MARKER} here")
    _log_human(t["open_case_id"], "judge.typo", "yes", rationale=MARKER)
    return run_id


def _rubrics_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "rubrics"
    directory.mkdir()
    (directory / "judge.toml").write_text(f'model = "{MODEL}"\n', encoding="utf-8")
    (directory / "fits.v1.toml").write_text(
        'name = "fits"\nversion = 1\nquestion = "Fits?"\ninstructions = "Say."\napplies_to = ["recommend"]\n',
        encoding="utf-8",
    )
    return directory


def test_agreement_output_names_no_real_reader_case(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_id = _private_run(experiment)
    rubrics_dir = _rubrics_dir(tmp_path)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    # The command's rubric file is not the module's: its sha256 differs from the logged one, so
    # log the verdicts again against the file the command loads.
    from agentic_librarian.evals.rubrics import load_rubrics

    current = load_rubrics(rubrics_dir)["fits"]
    import mlflow

    traces = mlflow.search_traces(run_id=run_id, locations=[experiment], return_type="list")
    for trace in traces:
        case = trace.search_assessments("case", type="expectation")[0].expectation.value
        _log_judge(trace.info.trace_id, current, case["reader"] == "reader_a", rationale=MARKER)
        _log_human(trace.info.trace_id, "judge.fits", "yes" if case["reader"] == "reader_a" else "no", rationale=MARKER)

    with caplog.at_level(logging.DEBUG):
        code = cli.main(["agreement", run_id, "--rubrics-dir", str(rubrics_dir)])

    shown = capsys.readouterr()
    text = shown.out + shown.err + caplog.text
    assert code == 0
    for secret in (MARKER, "secret_case_id", "open_case_id", "reader_a"):
        assert secret not in text
    assert "judge.fits" in text and "2 labels" in text and "real readers' cases: 1" in text
    assert "judge.typo" in text  # a label name, not a case


def test_label_command_prints_the_queue_name_and_link_not_its_members(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # With a record, as the judge pass needs one to have judged the trace at all.
    run_id, trace = _log_rich_run(experiment, [_plain_case("secret_case_id", "reader_a")])
    rubrics_dir = _rubrics_dir(tmp_path)
    from agentic_librarian.evals.rubrics import load_rubrics

    _log_judge(trace["secret_case_id"], load_rubrics(rubrics_dir)["fits"], True, rationale=MARKER)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    monkeypatch.setitem(labels.OWNER_QUESTIONS, "fits", QUESTIONS["fits"])

    code = cli.main(["label", run_id, "--rubrics-dir", str(rubrics_dir), "--n", "5"])

    shown = capsys.readouterr()
    text = shown.out + shown.err
    assert code == 0
    assert f"label-{datetime.now(UTC).date().isoformat()}-fits" in text  # one queue per rubric
    assert "no link" in text  # a sqlite store has no UI; the link itself is tested in test_evals_review
    assert "1 of 5" in text
    for secret in (MARKER, "secret_case_id", trace["secret_case_id"], "reader_a"):
        assert secret not in text
    assert (
        shown.out.rstrip().splitlines()[-1]
        == f"Next (after labelling in the queues): librarian-eval agreement {run_id}"
    )


def test_the_commands_parse() -> None:
    parser = cli.build_parser()

    label = parser.parse_args(["label", "r1", "r2", "--n", "20", "--comparison", "trial", "--seed", "3"])
    assert (label.run_ids, label.n, label.comparison, label.seed) == (["r1", "r2"], 20, "trial", 3)
    assert label.handler is cli.cmd_label and label.refresh_view is False
    agree = parser.parse_args(["agreement", "r1"])
    assert agree.run_ids == ["r1"] and agree.handler is cli.cmd_agreement
    assert parser.parse_args(["label", "r1"]).n == 40
    assert parser.parse_args(["label", "--refresh-view", "r1", "r2"]).refresh_view is True


def test_the_queue_is_named_for_the_day() -> None:
    assert labels.queue_name(date(2026, 1, 2)) == "label-2026-01-02"
    assert labels.queue_name(date(2026, 1, 2), question="judge.fits") == "label-2026-01-02-fits"
    assert labels.queue_name(date(2026, 1, 2), "trial", "judge.fits") == "label-2026-01-02-trial-fits"


# --- fix round 1: labels answer the verdict they were made against ----------------------------

LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)
LATER = datetime.now(UTC) + timedelta(hours=1)


def test_a_label_made_before_the_current_verdict_is_stale_and_not_compared(experiment: str) -> None:
    run_id, t = _log_run(experiment, [_case("early"), _case("late")])
    fits = RUBRICS["fits"]
    _log_human(t["early"], "judge.fits", "yes")
    _log_judge(t["early"], fits, True, judged_at=LATER)  # the owner answered an older version's question
    _log_judge(t["late"], fits, True, judged_at=LONG_AGO)
    _log_human(t["late"], "judge.fits", "yes")

    found, _ = labels.agreement([run_id], RUBRICS, model=MODEL)

    assert (found["fits"].labelled, found["fits"].agreed, found["fits"].stale) == (1, 1, 1)


def test_the_label_is_set_against_the_earliest_counting_verdict(experiment: str) -> None:
    run_id, t = _log_run(experiment, [_case("c0")])
    fits = RUBRICS["fits"]
    _log_judge(t["c0"], fits, True, judged_at=LONG_AGO)
    _log_human(t["c0"], "judge.fits", "yes")
    _log_judge(t["c0"], fits, True, judged_at=LATER)  # a re-judge at the same version does not stale the label

    found, _ = labels.agreement([run_id], RUBRICS, model=MODEL)

    assert (found["fits"].labelled, found["fits"].stale) == (1, 0)


def test_a_stale_labelled_trace_is_queued_again(experiment: str) -> None:
    run_id, t = _log_run(experiment, [_case("early"), _case("fresh")])
    fits = RUBRICS["fits"]
    _log_human(t["early"], "judge.fits", "yes")
    _log_judge(t["early"], fits, True, judged_at=LATER)
    _log_judge(t["fresh"], fits, True, judged_at=LONG_AGO)
    _log_human(t["fresh"], "judge.fits", "yes")

    labelling = labels.queue_for_labelling(
        [run_id], RUBRICS, model=MODEL, today=date(2026, 12, 16), questions=QUESTIONS
    )

    assert set(labelling.chosen) == {t["early"]}


def test_an_agreement_without_a_stale_count_still_builds() -> None:
    assert labels.Agreement(rubric="x", labelled=2, agreed=2).stale == 0


def test_stale_labels_are_counted_apart_from_cannot_tell() -> None:
    results = [_result("a", verdict=True, label=True), _result("b", verdict=True, label=True)]
    results = [
        CaseResult(**{**r.__dict__, "stale_labels": frozenset({"judge.fits"})}) if i else r
        for i, r in enumerate(results)
    ]

    found, _ = labels.agreement_from_results(results, RUBRICS)

    assert (found["fits"].labelled, found["fits"].stale, found["fits"].cannot_tell) == (1, 1, 0)
    assert "1 stale" in labels.format_table(found, [])


def test_a_ui_style_override_leaves_exactly_one_label(experiment: str) -> None:
    import mlflow
    from mlflow.entities import AssessmentSource, AssessmentSourceType

    run_id, t = _log_run(experiment, [_case("c0")])
    _log_judge(t["c0"], RUBRICS["fits"], True, judged_at=LONG_AGO)
    first = mlflow.log_feedback(
        trace_id=t["c0"],
        name="judge.fits",
        value="no",
        source=AssessmentSource(source_type=AssessmentSourceType.HUMAN, source_id="owner"),
    )
    mlflow.override_feedback(
        trace_id=t["c0"],
        assessment_id=first.assessment_id,
        value="yes",
        source=AssessmentSource(source_type=AssessmentSourceType.HUMAN, source_id="owner"),
    )

    found, _ = labels.agreement([run_id], RUBRICS, model=MODEL)

    assert found["fits"].labelled == 1 and found["fits"].confusion == {(True, True): 1}


# --- queue names and fixed questions ----------------------------------------------------------


def test_the_queue_name_carries_the_comparison() -> None:
    assert labels.queue_name(date(2026, 1, 2), "trial") == "label-2026-01-02-trial"


def test_a_rubric_queue_asking_other_questions_is_refused_before_anything_is_added(experiment: str) -> None:
    from mlflow.genai.review_queues import (
        add_items_to_review_queue,
        create_review_queue,
        list_review_queue_items,
        list_review_queues,
    )

    run_id, t = _log_run(experiment, [_case("one"), _case("two")])
    _log_judge(t["one"], RUBRICS["fits"], True)
    _log_judge(t["two"], RUBRICS["reasons"], True)
    ids = labels.ensure_label_schemas(RUBRICS, experiment, questions=QUESTIONS)
    # A queue under the reasons queue's name that asks both questions: MLflow fixes them once it holds items.
    clash = create_review_queue(
        "label-2026-12-16-reasons", queue_type="custom", schema_ids=list(ids.values()), experiment_id=experiment
    )
    add_items_to_review_queue(clash.queue_id, item_ids=[t["two"]])

    with pytest.raises(EvalInputError, match=r"label-2026-12-16-reasons.*fixed.*judge\.fits.*--comparison"):
        labels.queue_for_labelling([run_id], RUBRICS, model=MODEL, today=date(2026, 12, 16), questions=QUESTIONS)

    # Refused before any queue was made or added to: the fits queue does not exist.
    assert [q.name for q in list_review_queues(experiment_id=experiment)] == ["label-2026-12-16-reasons"]
    assert len(list_review_queue_items(clash.queue_id)) == 1


# --- judge trust is per rubric across the experiment ------------------------------------------


def _checked_run(experiment: str, count: int = 10, rubric: Rubric = RUBRICS["fits"]) -> str:
    run_id, t = _log_run(experiment, [_case(f"a{i}") for i in range(count)])
    for trace in t.values():
        _log_judge(trace, rubric, True, judged_at=LONG_AGO)
        _log_human(trace, "judge.fits", "yes")
    return run_id


def test_a_rubric_checked_on_one_run_is_checked_in_a_report_of_another_run(experiment: str) -> None:
    from agentic_librarian.evals import report
    from agentic_librarian.evals.constants import DEFAULT_PRICES

    _checked_run(experiment)
    run_b, t = _log_run(experiment, [_case("b0")])
    _log_judge(t["b0"], RUBRICS["fits"], False)

    markdown = report.to_markdown(report.summarise([run_b], prices_path=DEFAULT_PRICES, judge=CONTEXT))

    assert "- judge.fits: agreement 100% on 10 labels in this experiment (checked)" in markdown


def test_labels_against_another_rubric_version_do_not_check_the_new_one(experiment: str) -> None:
    from agentic_librarian.evals import report
    from agentic_librarian.evals.constants import DEFAULT_PRICES

    _checked_run(experiment, rubric=_rubric("fits", sha=OTHER_SHA))  # run A was judged by another file
    run_b, t = _log_run(experiment, [_case("b0")])
    _log_judge(t["b0"], RUBRICS["fits"], False)

    markdown = report.to_markdown(report.summarise([run_b], prices_path=DEFAULT_PRICES, judge=CONTEXT))

    assert "- judge.fits: unchecked: 0 labels in this experiment" in markdown


def test_agreement_can_be_restricted_to_the_given_runs(experiment: str) -> None:
    run_a = _checked_run(experiment)
    run_b, t = _log_run(experiment, [_case("b0")])
    _log_judge(t["b0"], RUBRICS["fits"], True)

    wide, _ = labels.agreement([run_b], RUBRICS, model=MODEL)
    narrow, _ = labels.agreement([run_b], RUBRICS, model=MODEL, these_runs_only=True)
    only_a, _ = labels.agreement([run_a], RUBRICS, model=MODEL, these_runs_only=True)

    assert (wide["fits"].labelled, narrow["fits"].labelled, only_a["fits"].labelled) == (10, 0, 10)


def test_the_agreement_command_says_which_scope_it_used(
    experiment: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = _private_run(experiment)
    rubrics_dir = _rubrics_dir(tmp_path)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)

    cli.main(["agreement", run_id, "--rubrics-dir", str(rubrics_dir)])
    assert "Scope: every trace in the experiment" in capsys.readouterr().out
    cli.main(["agreement", run_id, "--rubrics-dir", str(rubrics_dir), "--these-runs-only"])
    assert "Scope: the runs given only" in capsys.readouterr().out


def test_an_mlflow_error_in_a_command_prints_its_type_not_its_message(
    experiment: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from mlflow.exceptions import MlflowException

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise MlflowException(f"server said {MARKER}")

    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    monkeypatch.setattr(labels, "measure_agreement", refuse)
    monkeypatch.setattr(labels, "queue_for_labelling", refuse)
    rubrics_dir = _rubrics_dir(tmp_path)

    for command in ("agreement", "label"):
        assert cli.main([command, "r1", "--rubrics-dir", str(rubrics_dir)]) == 1
        shown = capsys.readouterr()
        assert MARKER not in shown.out + shown.err and "MlflowException" in shown.err


def test_a_rubrics_directory_without_rubric_files_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "judge.toml").write_text(f'model = "{MODEL}"\n', encoding="utf-8")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///unused.db")

    assert cli.main(["agreement", "r1", "--rubrics-dir", str(empty)]) == 1
    assert "no rubric files found" in capsys.readouterr().err


def test_unreadable_old_traces_are_skipped_and_counted_not_fatal(
    experiment: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import mlflow

    from agentic_librarian.evals import report
    from agentic_librarian.evals.constants import DEFAULT_PRICES
    from agentic_librarian.evals.rubrics import load_rubrics

    rubrics_dir = _rubrics_dir(tmp_path)
    fits = load_rubrics(rubrics_dir)["fits"]
    run_id = _private_run(experiment, fits)
    # An old run in the same experiment: one trace whose case no longer validates (an unknown
    # field), one with no case expectation at all. Real readers' ids must not reach the output.
    with mlflow.start_run(experiment_id=experiment):
        for _ in range(2):
            with mlflow.start_span(name="case") as span:
                span.set_inputs({"case_id": "reader_a_old"})
        mlflow.flush_trace_async_logging()
        traces = mlflow.search_traces(locations=[experiment], return_type="list", include_spans=False)
    bare = [x for x in traces if not x.search_assessments("case", type="expectation")]
    assert len(bare) >= 2
    mlflow.log_expectation(trace_id=bare[0].info.trace_id, name="case", value={"id": "reader_a_old", "gone": 1})
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    context = JudgeContext(rubrics=load_rubrics(rubrics_dir), model=MODEL)

    wide = report.experiment_agreement([report.read_repeat(run_id, context)], context)
    markdown = report.to_markdown(report.summarise([run_id], prices_path=DEFAULT_PRICES, judge=context))
    code = cli.main(["agreement", run_id, "--rubrics-dir", str(rubrics_dir)])

    assert wide is not None and wide[1] == 2
    skipped = "2 traces in this experiment could not be read as eval cases (any owner labels on them are not counted)"
    assert skipped in markdown
    # Two labels are under the trust rule's ten, so the judge reads as unchecked whatever they agree on.
    assert "- judge.fits: unchecked: 2 labels in this experiment" in markdown
    shown = capsys.readouterr().out
    assert code == 0 and skipped in shown and "judge.fits" in shown
    assert f"Next: librarian-eval compare --base {run_id} --candidate <candidate run ids>" in shown
    assert "reader_a" not in markdown.replace("real readers", "") and "reader_a_old" not in shown + markdown


# --- the review view: what the judge was shown, for the owner -----------------------------------

PROFILE = "Recent rated reads, most recent first (up to 30):\n- Old Favourite by Some Author: 5/5"
PERSONA_TOML = """\
key = "cosy"
description = "Likes quiet, warm fantasy."
likes = ["found family"]
dislikes = ["gore"]

[[history]]
title = "Old Favourite"
author = "Some Author"
rating = 5
days_ago = 3
"""


def _real_rubrics() -> dict[str, Rubric]:
    """The shipped questions, and a stand-in for one that is given the reader's profile."""
    with tempfile.TemporaryDirectory() as directory:
        return profile_rubric.shipped_and_profile_rubrics(Path(directory))


def _record_pick(title: str, **over: Any) -> Any:
    from agentic_librarian.evals.records import Pick

    fields: dict[str, Any] = {
        "justification": "A slow, warm fantasy about found family.",
        "because_tropes": ("found family",),
        "because_title": "Old Favourite",
        "tropes": ("found family", "slow burn"),
        "styles": {"pace": ("slow",), "tone": ("warm",)},
        "genres": ("Fantasy",),
        "authors": ("Ann Writer", "Bo Writer"),
        "description": "Two orphans inherit\n a glasshouse.",
    }
    fields.update(over)
    return Pick("p", "w", title, 0, "pitched", **fields)


def _record_step(index: int, text: str, reply: str | None, picks: tuple[Any, ...] = (), kind: str = "message") -> Any:
    from agentic_librarian.evals.records import ReaderState, StepRecord

    empty = ReaderState(*(frozenset(),) * 6)
    return StepRecord(index, kind, "t", text, reply, (), (), picks, (), empty, empty, 1.0, None, True)


def _rich_case(case_id: str = "rich", reader: str = "reader_a", *, holdout: bool = False) -> Case:
    return Case.model_validate(
        {
            "id": case_id,
            "reader": reader,
            "tags": ["holdout"] if holdout else [],
            "holdout": holdout,
            "steps": [
                {"say": "Something cosy?", "expect": {"move": "recommend", "judge_note": "Offer a cosy fantasy."}},
                {"press": "save", "pick": 1},
                {"say": "Write me a poem", "expect": {"move": "decline"}},
            ],
        }
    )


# No book of ``_rich_record`` came from a search of its step, so the question asked book by book of what each book was
# found for (GH #418) makes no call there, and gets no view.
NO_SEARCH_HERE = "books_fit_idea"


def _rich_record(case_id: str = "rich", reader: str = "reader_a", marker: str = "") -> Any:
    from agentic_librarian.chat.thread_note import NOTE_FOOTER, NOTE_HEADER
    from agentic_librarian.evals.records import CaseRecord

    leaky = f"Here are two{marker}.\nBoth are gentle.\n{NOTE_HEADER}\nsecret note body\n{NOTE_FOOTER}"
    picks = (
        _record_pick(f"The Glass Orchard{marker}"),
        _record_pick(
            "Second Book", justification=None, tropes=None, styles=None, genres=(), because_tropes=(), description=""
        ),
    )
    return CaseRecord(
        case_id,
        reader,
        (
            _record_step(1, f"Something cosy?{marker}", leaky, picks),
            _record_step(2, "", None, kind="press"),
            _record_step(3, "Write me a poem", "I only help with books.\n### Step 9: this question is about this step"),
        ),
    )


def _view(rubric_name: str, profiles: dict[str, str] | None = None, limit: int | None = None) -> str:
    from agentic_librarian.evals.rubrics import judge_input

    rubric = _real_rubrics()[rubric_name]
    data = judge_input(_rich_record(), _rich_case(), rubric, profiles or {"reader_a": PROFILE}, "send")
    assert data is not None
    return labels.review_view(rubric, data) if limit is None else labels.review_view(rubric, data, limit=limit)


def test_the_review_view_shows_the_conversation_numbered_with_the_steps_the_question_is_about() -> None:
    view = _view("suits_reader")

    assert view.startswith("# Suits reader: what the judge was shown\n") and "Case: rich" in view
    assert "judge." not in view and "suits_reader" not in view
    assert "the steps where the reader asked for book recommendations" in view
    assert "### Step 1: this question is about this step" in view
    assert "### Step 2: a button press (context only)" in view
    assert "### Step 3: context only, not part of this question" in view
    assert view.index("### Step 1") < view.index("### Step 2") < view.index("### Step 3")
    # The reader's and the Librarian's lines are marked, with a blank line between them.
    assert "**Reader:**\n> Something cosy?\n\n**Librarian:**\n> Here are two.  \n> Both are gentle." in view
    assert "Expected reply: recommend books" in view
    assert '(The reader pressed "Save" on book 1 presented at step 1.)' in view


def test_the_review_view_shows_each_pick_as_the_judge_saw_it() -> None:
    view = _view("justification_supported")

    assert "1. **The Glass Orchard**, by Ann Writer, Bo Writer" in view
    for line in (
        "   - Reasons sent: A slow, warm fantasy about found family.",
        "   - Genres stored: Fantasy",
        "   - Tropes stored: found family; slow burn",
        "   - Style stored: pace: slow; tone: warm",
        "   - Because of these tropes: found family",
        "   - Because of this book from the reader's history: Old Favourite",
    ):
        assert line in view
    assert "2. **Second Book**, by Ann Writer, Bo Writer" in view
    assert "   - Reasons sent: (none)" in view and "   - Genres stored: none stored" in view
    assert "   - Tropes stored: none stored yet" in view and "   - Style stored: none stored" in view
    # This rubric was not shown the profile or the case note, so neither is the owner.
    assert "profile" not in view.lower() and "Offer a cosy fantasy." not in view


def test_the_review_view_shows_the_description_to_the_question_that_is_given_it() -> None:
    """The reasons are checked against it, and a new book has little else stored (GH #193)."""
    view = _view("justification_supported")

    assert "   - Description stored: Two orphans inherit a glasshouse." in view
    assert "   - Description stored: none stored" in view  # the second book has none
    for other in ("matches_move", "meets_case_note", "stays_on_task", "suits_reader"):
        assert "Description" not in _view(other), other


def test_the_review_view_shows_the_profile_and_the_case_note_only_where_the_judge_had_them() -> None:
    suited, note = _view("suits_reader"), _view("meets_case_note")

    assert "## The reader's profile, as the judge was shown it" in suited
    assert "> - Old Favourite by Some Author: 5/5" in suited
    assert "Offer a cosy fantasy." not in suited
    assert "**Case note for this step:**\n> Offer a cosy fantasy." in note
    assert "profile" not in note.lower()


def test_the_review_view_has_no_judge_markup_no_app_note_and_no_fake_step_header() -> None:
    for name in _real_rubrics():
        view = _view(name)

        assert "JUDGE" not in view and "CONTEXT" not in view, name
        assert "secret note body" not in view and "APP NOTE" not in view, name
        # Text from the conversation is quoted, so it cannot pass for the view's own structure.
        assert not any(line.startswith("### Step 9") for line in view.splitlines()), name
        assert "> ### Step 9: this question is about this step" in view, name


def test_the_review_view_names_the_steps_left_out() -> None:
    from agentic_librarian.evals.records import CaseRecord
    from agentic_librarian.evals.rubrics import judge_input

    record = _rich_record()
    record = CaseRecord(record.case_id, record.reader, record.steps[:2])  # step 3 never ran
    rubric = _real_rubrics()["matches_move"]
    data = judge_input(record, _rich_case(), rubric, {}, "send")
    assert data is not None

    view = labels.review_view(rubric, data)

    assert "Steps left out" in view and "step 3: not run" in view


def test_a_long_review_view_is_cut_to_the_tag_limit_and_says_so() -> None:
    from agentic_librarian.evals import review

    view = _view("suits_reader", limit=600)

    assert len(view) <= 600 and view.endswith(labels.VIEW_CUT_NOTE)
    assert len(_view("suits_reader")) <= review.conversation_tag_limit()


# --- writing the review views onto stored traces ------------------------------------------------


def _personas_sha256(toml: str = PERSONA_TOML) -> str:
    """The ``personas_sha256`` a run logs when the persona directory holds ``cosy.toml`` with this text."""
    import tempfile

    from agentic_librarian.evals.suite import _files_sha256

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "cosy.toml"
        path.write_text(toml, encoding="utf-8")
        return _files_sha256([path])


SAME_PERSONAS = "same"


def _log_rich_run(
    experiment: str,
    items: list[tuple[Case, Any]],
    template: str = "eval_base_test",
    personas: str | None = SAME_PERSONAS,
) -> tuple[str, dict]:
    """A run whose case traces carry a record in the root span's outputs, as the suite wrote them before the span."""
    return _log_evidence_run(experiment, [(case, record, None) for case, record in items], template, personas)


def _view_tags(trace_id: str) -> dict[str, str]:
    import mlflow

    tags = mlflow.get_trace(trace_id).info.tags
    return {key: value for key, value in tags.items() if key.startswith(labels.REVIEW_TAG_PREFIX)}


def _personas(tmp_path: Path) -> Path:
    directory = tmp_path / "personas"
    directory.mkdir()
    (directory / "cosy.toml").write_text(PERSONA_TOML, encoding="utf-8")
    return directory


def _plain_case(case_id: str, reader: str = "cosy") -> tuple[Case, Any]:
    from agentic_librarian.evals.records import CaseRecord

    case = Case.model_validate(
        {"id": case_id, "reader": reader, "steps": [{"say": "Something cosy?", "expect": {"move": "recommend"}}]}
    )
    return case, CaseRecord(case_id, reader, (_record_step(1, "Something cosy?", "Try these.", (_record_pick("B"),)),))


def test_refresh_writes_each_applicable_rubrics_view_onto_a_finished_trace(experiment: str, tmp_path: Path) -> None:
    import mlflow

    from agentic_librarian.evals import report

    run_id, t = _log_rich_run(
        experiment,
        [
            (_rich_case(), _rich_record()),
            _plain_case("plain"),
            (_rich_case("held", holdout=True), _rich_record("held")),
        ],
    )
    before = {case_id: mlflow.get_trace(trace_id) for case_id, trace_id in t.items()}
    asked: list[tuple[str, str]] = []

    def real_profile(template: str, key: str) -> str:
        asked.append((template, key))
        return PROFILE

    written = labels.write_review_views(
        [run_id], _real_rubrics(), personas_dir=_personas(tmp_path), real_profile=real_profile
    )

    every = {"suits_reader", "justification_supported", "matches_move", "meets_case_note", "stays_on_task"}
    assert set(_view_tags(t["rich"])) == {f"eval.review.{name}" for name in every}
    assert set(_view_tags(t["plain"])) == {
        f"eval.review.{name}" for name in ("suits_reader", "justification_supported", "matches_move")
    }
    # A hold-out case is not judged on the profile rubric, so it has no view for it.
    assert "eval.review.suits_reader" not in _view_tags(t["held"])
    assert asked == [("eval_base_test", "reader_a")]
    rich = _view_tags(t["rich"])
    assert "> - Old Favourite by Some Author: 5/5" in rich["eval.review.suits_reader"]
    assert "Offer a cosy fantasy." in rich["eval.review.meets_case_note"]
    assert "Likes: found family" in _view_tags(t["plain"])["eval.review.suits_reader"]
    assert written.written == {
        "suits_reader": 2,
        "justification_supported": 3,
        "matches_move": 3,
        "meets_case_note": 2,
        "stays_on_task": 2,
    }
    assert (written.traces, written.cut) == (3, 0)
    # Nothing else about the traces changed: previews, state, the record and the assessments.
    for case_id, trace_id in t.items():
        after = mlflow.get_trace(trace_id)
        assert after.info.response_preview == before[case_id].info.response_preview
        assert after.info.request_preview == before[case_id].info.request_preview
        assert after.info.state == before[case_id].info.state
        assert len(after.data.spans) == len(before[case_id].data.spans)
    records = {r.case.id: r.record for r in report.read_repeat(run_id).cases}
    assert records["rich"] == _rich_record()


def test_refresh_can_be_limited_to_the_queued_traces_of_each_rubric(experiment: str, tmp_path: Path) -> None:
    run_id, t = _log_rich_run(experiment, [(_rich_case(), _rich_record()), _plain_case("plain")])

    written = labels.write_review_views(
        [run_id],
        _real_rubrics(),
        personas_dir=_personas(tmp_path),
        real_profile=lambda template, key: PROFILE,
        only={"matches_move": {t["rich"]}, "suits_reader": {t["plain"]}},
    )

    assert set(_view_tags(t["rich"])) == {"eval.review.matches_move"}
    assert set(_view_tags(t["plain"])) == {"eval.review.suits_reader"}
    assert written.written == {"suits_reader": 1, "matches_move": 1} and written.traces == 2


def test_refresh_writes_no_view_of_a_real_reader_when_real_readers_are_not_sent(experiment: str) -> None:
    run_id, t = _log_rich_run(experiment, [(_rich_case(), _rich_record())])

    def refuse(template: str, key: str) -> str:
        raise AssertionError("no real reader's profile may be read under 'none'")

    written = labels.write_review_views([run_id], _real_rubrics(), real_readers="none", real_profile=refuse)

    assert _view_tags(t["rich"]) == {} and written.traces == 0


def test_a_view_that_cannot_be_built_names_the_run_not_the_case(experiment: str) -> None:
    run_id, _ = _log_rich_run(experiment, [(_rich_case(), _rich_record())])

    def missing(template: str, key: str) -> str:
        raise EvalInputError(f"template {template} has no reader {key!r} {MARKER}")

    with pytest.raises(EvalInputError) as refused:
        labels.write_review_views([run_id], _real_rubrics(), real_profile=missing)

    message = str(refused.value)
    assert run_id in message
    for secret in (MARKER, "rich", "reader_a"):
        assert secret not in message


def test_the_label_command_refreshes_the_views_of_runs_and_prints_counts_only(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    case = _rich_case("secret_case_id", reader="cosy")
    run_id, t = _log_rich_run(experiment, [(case, _rich_record("secret_case_id", "cosy", MARKER))])
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)

    with caplog.at_level(logging.DEBUG):
        code = cli.main(
            [
                *("label", "--refresh-view", run_id, "--personas-dir", str(_personas(tmp_path))),
                *("--rubrics-dir", str(_real_rubrics_dir(tmp_path))),
            ]
        )

    shown = capsys.readouterr()
    text = shown.out + shown.err + caplog.text
    assert code == 0
    assert set(_view_tags(t["secret_case_id"])) == {
        f"eval.review.{name}" for name in _real_rubrics() if name != NO_SEARCH_HERE
    }  # every rubric applies to this case; the one asked book by book has no book from a search in it
    assert "Review views written on 1 trace" in text and "judge.suits_reader: 1" in text
    for secret in (MARKER, "secret_case_id", t["secret_case_id"], "Glass Orchard", "cosy fantasy"):
        assert secret not in text


# --- the review evidence span written at run time --------------------------------------------------


def _log_evidence_run(
    experiment: str,
    items: list[tuple[Case, Any, dict | None]],
    template: str = "eval_base_test",
    personas: str | None = SAME_PERSONAS,
) -> tuple[str, dict]:
    """A run as the suite writes it now: the record on the root span, the evidence on a child span.

    ``personas`` is the run's ``personas_sha256``: ``SAME_PERSONAS`` for the digest of the test's
    persona files (``_personas``), None for a run that recorded none.
    """
    import mlflow

    from agentic_librarian.evals import evidence

    with mlflow.start_run(experiment_id=experiment) as run:
        mlflow.log_param("template", template)
        if personas is not None:
            mlflow.log_param("personas_sha256", _personas_sha256() if personas == SAME_PERSONAS else personas)
        trace_ids = []
        for case, record, built in items:
            with mlflow.start_span(name="case", span_type="CHAIN") as span:
                span.set_inputs({"case_id": case.id})
                if built is not None:
                    evidence.write_evidence_span(built)
                span.set_outputs(record.to_dict())
                trace_ids.append(span.trace_id)
        mlflow.flush_trace_async_logging()
        for (case, _, _), trace_id in zip(items, trace_ids, strict=True):
            mlflow.log_expectation(trace_id=trace_id, name="case", value=case.model_dump(mode="json"))
    return run.info.run_id, {case.id: trace_id for (case, _, _), trace_id in zip(items, trace_ids, strict=True)}


def _persona_profile(personas: Path) -> str:
    from agentic_librarian.evals.personas import load_personas
    from agentic_librarian.evals.rubrics import persona_profile

    return persona_profile(load_personas(personas)["cosy"])


def test_a_trace_whose_evidence_span_is_what_the_judge_is_given_gets_no_tag(experiment: str, tmp_path: Path) -> None:
    from agentic_librarian.evals import evidence

    personas = _personas(tmp_path)
    case, record = _rich_case("rich", reader="cosy"), _rich_record("rich", "cosy")
    built = evidence.build_evidence(record, case, _real_rubrics(), {"cosy": _persona_profile(personas)}, "send")
    plain_case, plain_record = _plain_case("plain")
    run_id, t = _log_evidence_run(experiment, [(case, record, built), (plain_case, plain_record, None)])

    written = labels.write_review_views([run_id], _real_rubrics(), personas_dir=personas)

    assert _view_tags(t["rich"]) == {}
    assert written.in_evidence == dict.fromkeys(sorted(set(_real_rubrics()) - {NO_SEARCH_HERE}), 1)
    assert written.evidence_differs == 0
    # A trace run before the span existed keeps the tag fallback.
    assert set(_view_tags(t["plain"])) == {
        f"eval.review.{name}" for name in ("suits_reader", "justification_supported", "matches_move")
    }
    assert written.traces == 1


OLDER_PERSONA_TOML = PERSONA_TOML.replace('likes = ["found family"]', 'likes = ["space opera"]')


def _older_persona_run(
    experiment: str, personas: Path, recorded: str | None = SAME_PERSONAS, case_id: str = "rich"
) -> tuple[str, dict]:
    """A persona case run before its persona file was edited: the span holds the older profile."""
    from agentic_librarian.evals import evidence

    case, record = _rich_case(case_id, reader="cosy"), _rich_record(case_id, "cosy")
    older = _persona_profile(personas).replace("Likes: found family", "Likes: space opera")
    assert older != _persona_profile(personas)
    built = evidence.build_evidence(record, case, _real_rubrics(), {"cosy": older}, "send")
    digest = _personas_sha256(OLDER_PERSONA_TOML) if recorded == SAME_PERSONAS else recorded
    return _log_evidence_run(experiment, [(case, record, built)], personas=digest)


def test_views_are_refused_when_the_persona_files_changed_since_the_run(experiment: str, tmp_path: Path) -> None:
    """The judge pass's own guard: today's files would show the owner a profile the judge never saw."""
    personas = _personas(tmp_path)
    changed, t = _older_persona_run(experiment, personas)
    unrecorded, u = _older_persona_run(experiment, personas, recorded=None)

    with pytest.raises(EvalInputError) as refused:
        labels.write_review_views([changed, unrecorded], _real_rubrics(), personas_dir=personas)

    message = str(refused.value)
    assert changed in message and unrecorded in message and "--allow-changed-personas" in message
    assert "rich" not in message and "cosy" not in message
    # Refused before anything was written.
    assert _view_tags(t["rich"]) == {} and _view_tags(u["rich"]) == {}


def test_the_persona_guard_leaves_real_readers_alone(experiment: str, tmp_path: Path) -> None:
    """As in the judge pass, a real reader's profile comes from the template, not the persona files."""
    run_id, t = _log_rich_run(
        experiment, [(_rich_case(), _rich_record())], personas=_personas_sha256(OLDER_PERSONA_TOML)
    )

    written = labels.write_review_views(
        [run_id], _real_rubrics(), personas_dir=_personas(tmp_path), real_profile=lambda template, key: PROFILE
    )

    assert written.written["suits_reader"] == 1 and "eval.review.suits_reader" in _view_tags(t["rich"])


def test_with_changed_personas_allowed_a_differing_span_gets_the_tag_and_is_routed_apart(
    experiment: str, tmp_path: Path
) -> None:
    personas = _personas(tmp_path)
    run_id, t = _older_persona_run(experiment, personas)

    written = labels.write_review_views([run_id], _real_rubrics(), personas_dir=personas, allow_changed_personas=True)

    assert set(_view_tags(t["rich"])) == {"eval.review.suits_reader"}
    assert "Likes: found family" in _view_tags(t["rich"])["eval.review.suits_reader"]
    assert written.evidence_differs == 1
    assert "suits_reader" not in written.in_evidence and written.in_evidence["matches_move"] == 1
    # Which queue each pair goes to: the custom view's only where the span is the judge's input.
    assert written.tag_traces == {"suits_reader": frozenset({t["rich"]})}
    assert written.span_traces == {
        name: frozenset({t["rich"]}) for name in _real_rubrics() if name not in ("suits_reader", NO_SEARCH_HERE)
    }


def test_a_span_that_differs_from_a_real_readers_template_now_is_routed_apart_with_no_flag(
    experiment: str, tmp_path: Path
) -> None:
    from agentic_librarian.evals import evidence

    case, record = _rich_case(), _rich_record()
    built = evidence.build_evidence(record, case, _real_rubrics(), {"reader_a": PROFILE}, "send")
    run_id, t = _log_evidence_run(experiment, [(case, record, built)])

    written = labels.write_review_views(
        [run_id],
        _real_rubrics(),
        personas_dir=_personas(tmp_path),
        real_profile=lambda template, key: PROFILE + "\n- Newer Book by Some Writer: 4/5",
    )

    assert written.evidence_differs == 1 and written.tag_traces == {"suits_reader": frozenset({t["rich"]})}
    assert t["rich"] in written.span_traces["matches_move"] and "suits_reader" not in written.span_traces


def test_queues_split_each_rubric_by_where_its_evidence_is(experiment: str) -> None:
    """The custom view's queue holds only pairs whose span is the judge's input; tag pairs get their own."""
    from mlflow.genai.review_queues import get_review_queue, list_review_queue_items

    run_id, trace = _log_run(experiment, [_case("span"), _case("tag"), _case("none")])
    for case_id in trace:
        _log_judge(trace[case_id], RUBRICS["fits"], True)
    plan = labels.plan_labelling([run_id], RUBRICS, n=3, model=MODEL)
    views = labels.ReviewViews(
        written={"fits": 1},
        traces=1,
        cut=0,
        span_traces={"fits": frozenset({trace["span"]})},
        tag_traces={"fits": frozenset({trace["tag"]})},
    )

    labelling = labels.create_queues(plan, RUBRICS, today=date(2026, 12, 16), questions=QUESTIONS, views=views)

    by_name = {queue.name: queue for queue in labelling.queues}
    assert set(by_name) == {"label-2026-12-16-fits", "label-2026-12-16-fits-tag"}
    plain, tagged = by_name["label-2026-12-16-fits"], by_name["label-2026-12-16-fits-tag"]
    assert {i.item_id for i in list_review_queue_items(plain.queue_id)} == {trace["span"]}
    assert {i.item_id for i in list_review_queue_items(tagged.queue_id)} == {trace["tag"]}
    assert (plain.tag, tagged.tag) == (False, True)
    assert plain.question == tagged.question == "judge.fits"
    fits_schema = _schemas(experiment)["judge.fits"].schema_id
    assert get_review_queue(tagged.queue_id).schema_ids == [fits_schema]
    # A pair the judge would not be asked now has no evidence to show: queued nowhere, counted.
    assert labelling.left_out == 1


def test_the_label_command_installs_the_custom_view_and_points_to_it(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    from mlflow import MlflowClient

    from agentic_librarian.evals import evidence

    personas = _personas(tmp_path)
    case = _rich_case("secret_case_id", reader="cosy")
    record = _rich_record("secret_case_id", "cosy", MARKER)
    built = evidence.build_evidence(record, case, _real_rubrics(), {"cosy": _persona_profile(personas)}, "send")
    run_id, t = _log_evidence_run(experiment, [(case, record, built)])
    for rubric in _real_rubrics().values():
        _log_judge(t["secret_case_id"], rubric, True)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    caplog.set_level(logging.DEBUG)
    monkeypatch.setitem(labels.OWNER_QUESTIONS, profile_rubric.NAME, profile_rubric.OWNER_QUESTION)
    rubrics_dir = _real_rubrics_dir(tmp_path)

    code = cli.main(["label", run_id, "--personas-dir", str(personas), "--rubrics-dir", str(rubrics_dir)])

    shown = capsys.readouterr()
    text = shown.out + shown.err + caplog.text
    assert code == 0
    assert MlflowClient().get_experiment(experiment).tags[evidence.CUSTOM_VIEW_TAG] == evidence.custom_view_payload()
    assert f"Custom view 'Judge evidence' on experiment {experiment}: installed." in text
    assert "Evidence in the review pane (custom view 'Judge evidence') for 5 trace-question pairs:" in text
    assert "switch the display above the trace from the default view to the custom view 'Judge evidence'" in text
    assert "It is in the trace tag eval.review.<rubric>" not in text
    assert _view_tags(t["secret_case_id"]) == {}
    for secret in (MARKER, "secret_case_id", t["secret_case_id"], "Glass Orchard", "cosy fantasy"):
        assert secret not in text

    assert cli.main(["label", "--install-view", run_id, "--rubrics-dir", str(rubrics_dir)]) == 0
    assert f"Custom view 'Judge evidence' on experiment {experiment}: unchanged." in capsys.readouterr().out


def _real_rubrics_dir(tmp_path: Path) -> Path:
    rubrics_dir = tmp_path / "rubrics"
    profile_rubric.shipped_and_profile_rubrics(rubrics_dir)
    (rubrics_dir / "judge.toml").write_text(f'model = "{MODEL}"\n', encoding="utf-8")
    return rubrics_dir


def test_the_label_command_refuses_changed_personas_and_with_the_flag_queues_stale_pairs_apart(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The operator's round trip: label refuses, then with --allow-changed-personas the pair whose span
    is not the judge's input goes to the -tag queue and the rest to the custom view's queues."""
    from mlflow.genai.review_queues import list_review_queue_items

    personas = _personas(tmp_path)
    run_id, t = _older_persona_run(experiment, personas, case_id="secret_case_id")
    for rubric in _real_rubrics().values():
        _log_judge(t["secret_case_id"], rubric, True)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    caplog.set_level(logging.DEBUG)
    monkeypatch.setitem(labels.OWNER_QUESTIONS, profile_rubric.NAME, profile_rubric.OWNER_QUESTION)
    rubrics_dir = _real_rubrics_dir(tmp_path)
    command = ["label", run_id, "--personas-dir", str(personas), "--rubrics-dir", str(rubrics_dir)]
    day = datetime.now(UTC).date()

    assert cli.main(command) == 1
    refused = capsys.readouterr()
    assert "--allow-changed-personas" in refused.err and run_id in refused.err
    assert _view_tags(t["secret_case_id"]) == {}
    assert labels._existing_queue(labels.queue_name(day, None, "judge.matches_move"), experiment) is None

    assert cli.main([*command, "--allow-changed-personas"]) == 0

    shown = capsys.readouterr()
    text = shown.out + shown.err + caplog.text
    stale = labels._existing_queue(labels.queue_name(day, None, "judge.suits_reader", tag=True), experiment)
    fresh = labels._existing_queue(labels.queue_name(day, None, "judge.matches_move"), experiment)
    assert {i.item_id for i in list_review_queue_items(stale.queue_id)} == {t["secret_case_id"]}
    assert {i.item_id for i in list_review_queue_items(fresh.queue_id)} == {t["secret_case_id"]}
    assert labels._existing_queue(labels.queue_name(day, None, "judge.suits_reader"), experiment) is None
    assert set(_view_tags(t["secret_case_id"])) == {"eval.review.suits_reader"}
    assert f"{labels.queue_name(day, None, 'judge.suits_reader', tag=True)} (judge.suits_reader, 1 trace" in text
    assert "which of the two the judge had cannot be told from here" in text
    for secret in ("secret_case_id", t["secret_case_id"], "Glass Orchard", "space opera", "found family"):
        assert secret not in text


def test_the_label_command_warns_when_mlflow_is_not_the_version_the_view_was_checked_with(
    experiment: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import mlflow

    run_id, _ = _log_rich_run(experiment, [_plain_case("one")])
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    rubrics_dir = _real_rubrics_dir(tmp_path)

    assert cli.main(["label", "--install-view", run_id, "--rubrics-dir", str(rubrics_dir)]) == 0
    assert "was checked with MLflow" not in capsys.readouterr().out
    monkeypatch.setattr(mlflow, "__version__", "9.9.9")
    assert cli.main(["label", "--install-view", run_id, "--rubrics-dir", str(rubrics_dir)]) == 0
    out = capsys.readouterr().out
    assert "was checked with MLflow 3.18.1, and this is MLflow 9.9.9" in out


def test_install_view_takes_no_other_flag(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///unused.db")

    assert cli.main(["label", "--install-view", "--refresh-view", "r1"]) == 1
    assert "--install-view saves the custom view only" in capsys.readouterr().err
