"""The judge pass over stored traces: feedback written, retries, re-runs, spacing, privacy.

Every pass runs against real MLflow on a throwaway sqlite store (one per module: creating
one costs seconds) with a fake judge client and a fake clock. Nothing here opens a database,
reaches the network or calls a model.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.evals import judging
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.personas import HistoryEntry, Persona
from agentic_librarian.evals.records import CaseRecord, ReaderState, StepRecord
from agentic_librarian.evals.rubrics import (
    PROFILE_READS,
    JudgeSettings,
    Rubric,
    persona_profile,
)

MODEL = "claude-test-model"
PERSONA = "new_reader"  # a persona file in evals/personas
REAL = "reader_a"
TEMPLATE = "eval_base_20261215"
MARKER = "ZQX-JUDGE-MARKER-5512"
_EMPTY = ReaderState(*(frozenset(),) * 6)
_REPO = Path(__file__).resolve().parents[2]

YES = '{"verdict": "yes", "reason": "Step 1 presented books."}'
NO = '{"verdict": "no", "reason": "Step 1 asked instead."}'
CANNOT = '{"verdict": "cannot_tell", "reason": "Not enough to go on."}'


# --- builders ---------------------------------------------------------------------------------


def _step(index: int, text: str = "Something cosy please.", reply: str = "Here are three.", **kw: Any) -> StepRecord:
    fields: dict[str, Any] = {
        "index": index,
        "kind": "message",
        "turn_id": "turn-id-0001",
        "text": text,
        "reply": reply,
        "tool_calls": (),
        "model_calls": (),
        "picks": (),
        "refusals": (),
        "state_before": _EMPTY,
        "state_after": _EMPTY,
        "seconds": 1.0,
        "error": None,
        "applicable": True,
    }
    fields.update(kw)
    return StepRecord(**fields)


def _case(case_id: str, reader: str, *moves: str, tags: tuple[str, ...] = ()) -> Case:
    return Case.model_validate(
        {
            "id": case_id,
            "reader": reader,
            "tags": list(tags),
            "steps": [{"say": f"say {i}", "expect": {"move": move}} for i, move in enumerate(moves, start=1)],
        }
    )


def _record(case: Case, text: str = "Something cosy please.", reply: str = "Here are three.", **kw: Any) -> CaseRecord:
    steps = tuple(_step(i, text=text, reply=reply, **kw) for i in range(1, len(case.steps) + 1))
    return CaseRecord(case_id=case.id, reader=case.reader, steps=steps)


def _rubric(
    name: str, applies_to: list[str], needs: list[str] | None = None, version: int = 1, sha: str = "0"
) -> Rubric:
    return Rubric(
        name=name,
        version=version,
        question=f"Question of {name}?",
        instructions=f"Instructions of {name}.",
        applies_to=applies_to,
        needs=needs or [],
        sha256=sha * 64,
    )


def _settings(**kw: Any) -> JudgeSettings:
    return JudgeSettings(**{"model": MODEL, "min_interval_seconds": 2.0, "max_attempts": 3, **kw})


class FakeClock:
    """A clock that only moves when the pass sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeJudge:
    """Records each prompt and the clock at each call; answers with ``answer(prompt)``."""

    def __init__(self, answer: Callable[[str], str] | str = YES, clock: FakeClock | None = None) -> None:
        self.answer = answer if callable(answer) else (lambda _prompt, fixed=answer: fixed)
        self.prompts: list[str] = []
        self.times: list[float] = []
        self.clock = clock

    async def ask(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.clock is not None:
            self.times.append(self.clock())
        return self.answer(prompt)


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


def _log_run(experiment: str, pairs: list[tuple[Case, CaseRecord | None]], template: str = TEMPLATE) -> str:
    """One run holding a ``case`` trace per pair, written as suite.run_suite writes them."""
    import mlflow

    with mlflow.start_run(experiment_id=experiment) as run:
        mlflow.log_param("template", template)
        trace_ids = []
        for case, record in pairs:
            with mlflow.start_span(name="case", span_type="CHAIN") as span:
                span.set_inputs({"case_id": case.id})
                if record is not None:
                    span.set_outputs(record.to_dict())
                trace_ids.append(span.trace_id)
        mlflow.flush_trace_async_logging()
        for (case, _record), trace_id in zip(pairs, trace_ids, strict=True):
            mlflow.log_expectation(trace_id=trace_id, name="case", value=case.model_dump(mode="json"))
    return run.info.run_id


def _feedback(run_id: str) -> dict[str, list[Any]]:
    """Each case's judge feedback, by case id."""
    import mlflow

    run = mlflow.get_run(run_id)
    traces = mlflow.search_traces(run_id=run_id, locations=[run.info.experiment_id], return_type="list")
    found: dict[str, list[Any]] = {}
    for trace in traces:
        case_id = trace.search_assessments("case", type="expectation")[0].expectation.value["id"]
        found[case_id] = [
            a for a in trace.search_assessments(type="feedback") if a.name.startswith(judging.FEEDBACK_PREFIX)
        ]
    return found


def _judge(run_ids: list[str], rubrics: list[Rubric], client: Any, clock: FakeClock, **kw: Any) -> Any:
    settings = kw.pop("settings", _settings())
    return judging.judge_runs(run_ids, rubrics, settings, client, sleep=clock.sleep, clock=clock, **kw)


# --- feedback ---------------------------------------------------------------------------------


def test_each_applicable_case_gets_one_feedback_per_rubric(experiment: str) -> None:
    from mlflow.entities import AssessmentSourceType

    recommend = _case("c-recommend", PERSONA, "recommend")
    decline = _case("c-decline", PERSONA, "decline")
    crashed = _case("c-crashed", PERSONA, "recommend")
    pairs = [
        (recommend, _record(recommend)),
        (decline, _record(decline)),
        (crashed, _record(crashed, error="RuntimeError: boom", error_kind="crashed")),
    ]
    run_id = _log_run(experiment, pairs)
    picks_rubric = _rubric("picks_fit", ["recommend"])
    steer_rubric = _rubric("steers_back", ["decline"], version=2, sha="a")
    clock = FakeClock()
    client = FakeJudge(lambda p: YES if "Question of picks_fit" in p else CANNOT, clock)

    summary = _judge([run_id], [picks_rubric, steer_rubric], client, clock)

    # Two calls: the crashed case has nothing to judge, and each other case fits one rubric.
    assert len(client.prompts) == 2
    found = _feedback(run_id)
    assert found["c-crashed"] == []
    (picks,) = found["c-recommend"]
    (steer,) = found["c-decline"]
    for feedback, rubric in ((picks, picks_rubric), (steer, steer_rubric)):
        assert feedback.name == f"judge.{rubric.name}"
        assert feedback.source.source_type == AssessmentSourceType.LLM_JUDGE
        assert feedback.source.source_id == f"claude:{MODEL}"
        assert feedback.feedback.error is None
        assert set(feedback.metadata) == {"rubric_version", "rubric_sha256", "judge_model", "steps", "judged_at"}
        assert feedback.metadata["rubric_version"] == str(rubric.version)
        assert feedback.metadata["rubric_sha256"] == rubric.sha256
        assert feedback.metadata["judge_model"] == MODEL
        assert feedback.metadata["steps"] == "1"
    assert picks.feedback.value is True and picks.rationale == "Step 1 presented books."
    # cannot_tell is None with no error: never a pass.
    assert steer.feedback.value is None and steer.rationale == "Not enough to go on."

    counts = summary.rubrics
    assert (counts["picks_fit"].judged, counts["picks_fit"].yes) == (1, 1)
    assert counts["picks_fit"].not_checkable == 1 and counts["picks_fit"].not_applicable == 1
    assert (counts["steers_back"].judged, counts["steers_back"].cannot_tell) == (1, 1)
    assert counts["steers_back"].not_applicable == 2
    assert summary.calls == 2 and all(c.errors == 0 for c in counts.values())


def test_unparseable_verdict_is_an_error_not_a_pass(experiment: str) -> None:
    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case))])
    clock = FakeClock()
    client = FakeJudge("Yes, this looks fine to me.", clock)

    summary = _judge([run_id], [_rubric("picks_fit", ["recommend"])], client, clock)

    (feedback,) = _feedback(run_id)["c1"]
    assert feedback.feedback.value is None
    assert feedback.feedback.error is not None
    assert feedback.feedback.error.error_code == "UnreadableVerdict"
    assert "looks fine" not in (feedback.feedback.error.error_message or "")
    assert feedback.feedback.error.stack_trace is None
    assert feedback.rationale is None
    counts = summary.rubrics["picks_fit"]
    assert (counts.errors, counts.judged, counts.yes) == (1, 0, 0)
    # An unreadable answer is retried like a failed call, within the same attempts.
    assert len(client.prompts) == 3 and clock.sleeps == [30.0, 60.0]


def test_client_failure_is_retried_then_recorded(experiment: str) -> None:
    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case))])
    clock = FakeClock()

    def broken(prompt: str) -> str:
        raise RuntimeError("usage limit reached")

    client = FakeJudge(broken, clock)
    summary = _judge([run_id], [_rubric("picks_fit", ["recommend"])], client, clock)

    (feedback,) = _feedback(run_id)["c1"]
    assert feedback.feedback.value is None
    assert feedback.feedback.error.error_code == "RuntimeError"
    assert "usage limit" not in (feedback.feedback.error.error_message or "")
    assert feedback.metadata["rubric_version"] == "1" and feedback.metadata["judge_model"] == MODEL
    assert clock.sleeps == [30.0, 60.0]
    assert summary.calls == 3 and summary.rubrics["picks_fit"].errors == 1


def test_a_failure_then_a_verdict_is_a_verdict(experiment: str) -> None:
    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case))])
    clock = FakeClock()
    answers = iter([RuntimeError("flaky"), "no verdict here", NO])

    def flaky(prompt: str) -> str:
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    summary = _judge([run_id], [_rubric("picks_fit", ["recommend"])], FakeJudge(flaky, clock), clock)

    (feedback,) = _feedback(run_id)["c1"]
    assert feedback.feedback.value is False and feedback.feedback.error is None
    assert summary.rubrics["picks_fit"].no == 1 and summary.calls == 3


def test_rerun_skips_cases_already_judged_with_this_rubric_version(experiment: str) -> None:
    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case))])
    rubric = _rubric("picks_fit", ["recommend"])
    clock = FakeClock()

    _judge([run_id], [rubric], FakeJudge(YES, clock), clock)
    again = FakeJudge(YES, clock)
    summary = _judge([run_id], [rubric], again, clock)
    assert again.prompts == [] and summary.calls == 0
    assert summary.rubrics["picks_fit"].skipped == 1

    # A new version, an edited file at the same version, and --rerun are each judged again.
    for changed, rerun in (
        (rubric.model_copy(update={"version": 2}), False),
        (rubric.model_copy(update={"sha256": "b" * 64}), False),
        (rubric, True),
    ):
        client = FakeJudge(NO, clock)
        _judge([run_id], [changed], client, clock, rerun=rerun)
        assert len(client.prompts) == 1

    # Earlier feedback stays beside the new: MLflow keeps every one.
    assert len(_feedback(run_id)["c1"]) == 4


def test_an_error_feedback_does_not_count_as_judged(experiment: str) -> None:
    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case))])
    rubric = _rubric("picks_fit", ["recommend"])
    clock = FakeClock()

    _judge([run_id], [rubric], FakeJudge("prose", clock), clock)
    retry = FakeJudge(YES, clock)
    _judge([run_id], [rubric], retry, clock)

    assert len(retry.prompts) == 1


def test_calls_are_spaced(experiment: str) -> None:
    cases = [_case(f"c{i}", PERSONA, "recommend") for i in range(3)]
    run_id = _log_run(experiment, [(c, _record(c)) for c in cases])
    clock = FakeClock()
    client = FakeJudge(YES, clock)

    _judge([run_id], [_rubric("picks_fit", ["recommend"])], client, clock, settings=_settings(min_interval_seconds=5.0))

    assert len(client.times) == 3
    assert all(later - earlier >= 5.0 for earlier, later in zip(client.times, client.times[1:], strict=False))


def test_cases_selects_by_the_tag_on_the_stored_case(experiment: str) -> None:
    tagged = _case("c-tagged", PERSONA, "recommend", tags=("chat",))
    other = _case("c-other", PERSONA, "recommend")
    run_id = _log_run(experiment, [(tagged, _record(tagged)), (other, _record(other))])
    clock = FakeClock()
    client = FakeJudge(YES, clock)

    _judge([run_id], [_rubric("picks_fit", ["recommend"])], client, clock, cases="chat")

    assert len(client.prompts) == 1
    found = _feedback(run_id)
    assert len(found["c-tagged"]) == 1 and found["c-other"] == []


def test_stored_text_is_cut_to_the_limit() -> None:
    long = "x" * (judging.RATIONALE_MAX_CHARS + 50)

    cut = judging.cut_rationale(long)

    assert len(cut) == judging.RATIONALE_MAX_CHARS and cut.endswith("…")
    assert judging.cut_rationale("short") == "short"


def test_stored_values_fit_mlflows_columns() -> None:
    """Read the limits from MLflow's own model, so a change in MLflow fails here first."""
    from mlflow.store.tracking.dbmodels.models import SqlAssessments

    columns = SqlAssessments.__table__.c
    for name, ours in (
        ("rationale", judging.RATIONALE_MAX_CHARS),
        ("name", judging.NAME_MAX_CHARS),
        ("source_id", judging.SOURCE_ID_MAX_CHARS),
    ):
        length = getattr(columns[name].type, "length", None)
        assert length is None or ours <= length, name
    assert columns["name"].type.length == judging.NAME_MAX_CHARS
    assert columns["source_id"].type.length == judging.SOURCE_ID_MAX_CHARS


def test_a_judge_model_too_long_for_the_store_is_refused(experiment: str) -> None:
    clock = FakeClock()
    with pytest.raises(judging.EvalInputError, match="judge model"):
        _judge(
            ["unused"],
            [_rubric("picks_fit", ["recommend"])],
            FakeJudge(YES, clock),
            clock,
            settings=_settings(model="m" * 300),
        )


# --- real readers -----------------------------------------------------------------------------


def test_real_readers_are_judged_with_send(experiment: str) -> None:
    from mlflow.entities import AssessmentSourceType

    first = _case("real-1", REAL, "recommend")
    second = _case("real-2", REAL, "recommend")
    run_id = _log_run(experiment, [(first, _record(first)), (second, _record(second))])
    loads: list[tuple[str, str]] = []

    def profile(template: str, key: str) -> str:
        loads.append((template, key))
        return "Recent rated reads, most recent first (up to 30):\n- Profile Marker Book by Someone: 5/5"

    rubrics = [_rubric("customized", ["recommend"], ["reader_profile"]), _rubric("picks_fit", ["recommend"])]
    clock = FakeClock()
    client = FakeJudge(YES, clock)

    summary = _judge([run_id], rubrics, client, clock, real_profile=profile)

    found = _feedback(run_id)
    for case_id in ("real-1", "real-2"):
        assert sorted(f.name for f in found[case_id]) == ["judge.customized", "judge.picks_fit"]
        assert all(f.source.source_type == AssessmentSourceType.LLM_JUDGE for f in found[case_id])
    # Read once for the pass, from the run's template, and only for the rubric that needs it.
    assert loads == [(TEMPLATE, REAL)]
    assert sum("Profile Marker Book" in p for p in client.prompts) == 2
    assert summary.rubrics["customized"].judged == 2 and summary.rubrics["customized"].refused == 0


def test_real_readers_are_counted_as_refused_and_never_sent_with_none(experiment: str) -> None:
    real = _case("real-1", REAL, "recommend")
    persona = _case("persona-1", PERSONA, "recommend")
    run_id = _log_run(
        experiment, [(real, _record(real, text=f"real reader text {MARKER}")), (persona, _record(persona))]
    )
    loads: list[str] = []

    def profile(template: str, key: str) -> str:
        loads.append(key)
        return "never"

    clock = FakeClock()
    client = FakeJudge(YES, clock)
    rubrics = [_rubric("customized", ["recommend"], ["reader_profile"]), _rubric("picks_fit", ["recommend"])]

    summary = _judge([run_id], rubrics, client, clock, settings=_settings(real_readers="none"), real_profile=profile)

    assert loads == []
    assert not any(MARKER in p for p in client.prompts)
    assert len(client.prompts) == 2  # the persona's case, once per rubric
    found = _feedback(run_id)
    assert found["real-1"] == [] and len(found["persona-1"]) == 2
    assert all(summary.rubrics[name].refused == 1 for name in ("customized", "picks_fit"))


def test_real_reader_rationale_is_never_printed(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Through the command, as the operator runs it: the marker reaches MLflow and nothing else."""
    from agentic_librarian.evals import cli

    real = _case("real-1", REAL, "recommend")
    run_id = _log_run(experiment, [(real, _record(real))])
    rubrics_dir = _rubrics_dir(tmp_path)
    answer = f'{{"verdict": "no", "reason": "The books ignore {MARKER}."}}'
    _fake_command_client(monkeypatch, lambda prompt: answer)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    caplog.set_level(logging.DEBUG)

    assert cli.main(["judge", run_id, "--rubrics-dir", str(rubrics_dir)]) == 0

    (feedback,) = _feedback(run_id)["real-1"]
    assert MARKER in feedback.rationale
    out, err = capsys.readouterr()
    assert MARKER not in out + err
    assert not any(MARKER in record.getMessage() for record in caplog.records)
    assert "real-1" not in out + err  # a real reader's case is named by count only
    assert "1 judge call" in out and MODEL in out
    assert "picks_fit: judged 1 (yes 0, no 1, cannot tell 0)" in out


def test_an_sdk_error_quoting_the_prompt_leaves_no_trace_of_it(
    experiment: str,
    store: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    from agentic_librarian.evals import cli

    case = _case("c1", PERSONA, "recommend")
    run_id = _log_run(experiment, [(case, _record(case, text=f"please {MARKER}"))])

    def echoes(prompt: str) -> str:
        raise RuntimeError(f"request failed: {prompt}")

    _fake_command_client(monkeypatch, echoes)
    monkeypatch.setattr(judging, "_real_sleep", _no_sleep)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)
    caplog.set_level(logging.DEBUG)

    assert cli.main(["judge", run_id, "--rubrics-dir", str(_rubrics_dir(tmp_path))]) == 0

    (feedback,) = _feedback(run_id)["c1"]
    error = feedback.feedback.error
    assert error.error_code == "RuntimeError"
    assert MARKER not in (error.error_message or "") and error.stack_trace is None
    out, err = capsys.readouterr()
    assert MARKER not in out + err
    assert not any(MARKER in record.getMessage() for record in caplog.records)


def test_ctrl_c_stops_the_pass_keeps_what_was_written_and_says_how_many_calls(
    experiment: str, store: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    cases = [_case(f"c{i}", PERSONA, "recommend") for i in range(3)]
    run_id = _log_run(experiment, [(c, _record(c)) for c in cases])
    calls: list[str] = []

    def second_is_interrupted(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return YES

    _fake_command_client(monkeypatch, second_is_interrupted)
    monkeypatch.setattr(judging, "_real_sleep", _no_sleep)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", store)

    assert cli.main(["judge", run_id, "--rubrics-dir", str(_rubrics_dir(tmp_path))]) == cli.INTERRUPTED_EXIT

    assert len(calls) == 2
    found = _feedback(run_id)
    assert sum(len(v) for v in found.values()) == 1  # the first verdict stays
    assert "2 judge calls" in capsys.readouterr().err


# --- the command ------------------------------------------------------------------------------


async def _no_sleep(seconds: float) -> None:
    return None


def _rubrics_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "rubrics"
    directory.mkdir()
    (directory / "picks_fit.v1.toml").write_text(
        'name = "picks_fit"\nversion = 1\napplies_to = ["recommend"]\n'
        'question = "Do the books fit?"\ninstructions = "Judge the books."\n',
        encoding="utf-8",
    )
    (directory / "judge.toml").write_text(
        f'model = "{MODEL}"\nmin_interval_seconds = 0.0\nmax_attempts = 3\nreal_readers = "send"\n', encoding="utf-8"
    )
    return directory


def _fake_command_client(monkeypatch: pytest.MonkeyPatch, answer: Callable[[str], str]) -> None:
    class Fake(FakeJudge):
        def __init__(self, model: str) -> None:
            super().__init__(answer)

    monkeypatch.setattr(judging, "ClaudeSubscriptionJudge", Fake)
    monkeypatch.setattr(judging, "require_claude_extra", lambda: None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("JUDGE_REAL_READERS", raising=False)


def test_cli_says_how_to_install_the_extra(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    from agentic_librarian.evals import cli

    monkeypatch.setitem(sys.modules, "claude_agent_sdk", None)  # import then raises ImportError

    assert cli.main(["judge", "some-run"]) == 1
    assert "uv sync --locked --extra dev --extra claude" in capsys.readouterr().err


def test_cli_refuses_to_start_with_an_api_key_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    monkeypatch.setattr(judging, "require_claude_extra", lambda: None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-a-key-77")

    assert cli.main(["judge", "some-run"]) == 1
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err and "sk-test" not in err
    with pytest.raises(judging.ApiKeySetError):
        judging.ClaudeSubscriptionJudge(MODEL)


def test_cli_refuses_an_unknown_rubric(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    _fake_command_client(monkeypatch, lambda prompt: YES)
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///unused.db")

    assert cli.main(["judge", "r1", "--rubric", "no_such", "--rubrics-dir", str(_rubrics_dir(tmp_path))]) == 1
    err = capsys.readouterr().err
    assert "no_such" in err and "picks_fit" in err


def test_judge_command_parses() -> None:
    from agentic_librarian.evals import cli

    args = cli.build_parser().parse_args(
        ["judge", "r1", "r2", "--rubric", "a", "--rubric", "b", "--cases", "chat", "--rerun"]
    )

    assert (args.run_ids, args.rubric, args.cases, args.rerun) == (["r1", "r2"], ["a", "b"], "chat", True)
    assert args.handler is cli.cmd_judge


# --- the real readers' profile ----------------------------------------------------------------


def test_real_reader_profile_statement_reads_title_author_and_rating_only() -> None:
    statement = judging.real_reader_profile_statement(UUID("00000000-0000-4000-8000-000000000001"))
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))

    assert [c.name for c in statement.selected_columns] == ["title", "author", "rating"]
    for absent in ("user_notes", "date_started", "email"):
        assert absent not in sql
    assert sql.count("date_completed") == 1  # in the ORDER BY only
    assert "string_agg(authors.name, ', ' ORDER BY authors.name)" in sql
    assert "reading_history.user_rating IS NOT NULL" in sql
    assert "reading_history.user_id = '00000000-0000-4000-8000-000000000001'" in sql
    assert "work_contributors.role = 'Author'" in sql
    assert "ORDER BY reading_history.date_completed DESC, reading_history.id DESC" in sql
    assert f"LIMIT {PROFILE_READS}" in sql


class _Rows:
    def __init__(self, rows: list[tuple[str, str | None, int]]) -> None:
        self.rows = rows

    def all(self) -> list[tuple[str, str | None, int]]:
        return self.rows


class _Session:
    def __init__(self, rows: list[tuple[str, str | None, int]]) -> None:
        self.rows = rows
        self.statements: list[Any] = []

    def execute(self, statement: Any) -> _Rows:
        self.statements.append(statement)
        return _Rows(self.rows)


def test_real_reader_profile_has_the_shape_of_a_personas_reads() -> None:
    rows = [("The Second Tide", "Mara Quell", 5), ("Glass Weather", "Ines Varo, Tom Ash", 3)]
    persona = Persona(
        key="shape",
        description="d",
        likes=["x"],
        dislikes=["y"],
        history=[
            HistoryEntry(title=title, author=author, rating=rating, days_ago=days, format="ebook")
            for (title, author, rating), days in zip(rows, (10, 20), strict=True)
        ],
    )

    profile = judging.real_reader_profile(_Session(rows), UUID(int=1))

    reads = persona_profile(persona).split("\n", 3)[3]
    assert profile == reads
    assert "Description" not in profile and "Likes" not in profile
    assert judging.real_reader_profile(_Session([]), UUID(int=1)).endswith("- none")
