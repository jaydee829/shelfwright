"""The row-by-row usage check (GH #190): each traced model call against the kept run database's usage rows.

Offline: records and rows are built by hand; the database read is compiled for Postgres and inspected, never executed
(CLAUDE.md rule 4). The CLI test fakes the tracking store and the database.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.evals import usage_rows
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.records import CaseRecord, ModelCall, ReaderState, StepRecord
from agentic_librarian.evals.usage_rows import TracedCall, UsageRow

T0 = datetime(2026, 12, 30, 14, 13, tzinfo=UTC)
READER_TEXT = "MARKER-reader-said-9f1c"


def _call(agent: str = "Librarian", model: str = "claude-haiku-5-5", **counts: Any) -> ModelCall:
    fields = {"input_tokens": 1000, "output_tokens": 50, "search_queries": None} | counts
    return ModelCall(agent=agent, model=model, model_version=fields.pop("model_version", None), **fields)


def _step(index: int, *calls: ModelCall) -> StepRecord:
    state = ReaderState((), (), (), (), (), ())
    return StepRecord(
        index=index,
        kind="message",
        turn_id=f"turn-{index}",
        text=READER_TEXT,
        reply=READER_TEXT,
        tool_calls=(),
        model_calls=calls,
        picks=(),
        refusals=(),
        state_before=state,
        state_after=state,
        seconds=1.0,
        error=None,
        applicable=True,
    )


def _record(case_id: str, *steps: StepRecord) -> CaseRecord:
    return CaseRecord(case_id=case_id, reader="thriller_no_romance", steps=steps)


def _row(n: int, model: str = "claude-haiku-5-5", vendor: str = "anthropic", **counts: Any) -> UsageRow:
    fields = {"input_tokens": 1000, "output_tokens": 50, "cache_read": 0, "cache_write": 0, "searches": 0} | counts
    return UsageRow(vendor=vendor, model=model, created_at=T0 + timedelta(seconds=n), **fields)


# --- which database ------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["eval_run_20261230_ab12cd34_1", "eval_run_x"])
def test_a_run_database_name_is_accepted(name: str) -> None:
    assert usage_rows.check_database_name(name) == name


@pytest.mark.parametrize(
    "name",
    [
        "eval_base_20261215",  # the template: real people's data
        "eval_base_20261215_holdout",
        "librarian",
        "postgres",
        "eval_run_",
        "eval_run_X; DROP TABLE usage",
        "eval_run_" + "a" * 60,  # past Postgres' 63 bytes: would alias another name
        "",
    ],
)
def test_any_other_database_is_refused(name: str) -> None:
    with pytest.raises(NotAnEvalDatabaseError):
        usage_rows.check_database_name(name)


def test_the_name_comes_from_the_runs_param_and_a_run_without_one_is_refused() -> None:
    assert usage_rows.kept_database({"kept_database": "eval_run_a_1"}) == "eval_run_a_1"
    with pytest.raises(usage_rows.UsageRowsError, match="--keep-database"):
        usage_rows.kept_database({"config.name": "claude"})
    with pytest.raises(NotAnEvalDatabaseError):
        usage_rows.kept_database({"kept_database": "eval_base_20261215"})


def test_the_read_selects_only_from_usage_naming_its_columns() -> None:
    """Column-explicit (CLAUDE.md rule 11) and SELECT only: no entity load, nothing that writes."""
    sql = str(usage_rows.rows_query().compile(dialect=postgresql.dialect()))

    assert sql.lstrip().upper().startswith("SELECT")
    for column in (
        "vendor",
        "model",
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "web_search_requests",
        "created_at",
    ):
        assert f"usage.{column}" in sql
    assert "FROM usage" in sql and "ORDER BY usage.created_at" in sql
    assert not {"INSERT", "UPDATE", "DELETE"} & set(sql.upper().split())
    # Nothing that ties a row to a reader is read.
    assert "user_id" not in sql and "conversation_id" not in sql


# --- the calls of the traces ----------------------------------------------------------------------


def test_traced_calls_keep_case_step_agent_and_every_count_and_skip_assumed_ones() -> None:
    records = [
        _record(
            "claude-smoke-explorer",
            _step(
                1,
                _call(cached_input_tokens=800, cache_write_input_tokens=150),
                _call("Explorer", behind="Explorer", search_queries=2, input_tokens=3000, output_tokens=400),
                _call("Analyst", assumed=True),
            ),
        )
    ]

    calls, assumed = usage_rows.traced_calls(records)

    assert assumed == 1
    assert calls == [
        TracedCall("claude-smoke-explorer", 1, "Librarian", "claude-haiku-5-5", 1000, 50, 800, 150, None),
        TracedCall("claude-smoke-explorer", 1, "Explorer", "claude-haiku-5-5", 3000, 400, 0, 0, 2),
    ]


def test_a_traced_call_counts_under_its_answering_model_as_the_metering_writes_it() -> None:
    (call,), _ = usage_rows.traced_calls(
        [_record("c", _step(1, _call(model="claude-haiku-5-5", model_version="claude-haiku-5-5-20261001")))]
    )
    assert call.model == "claude-haiku-5-5-20261001"


# --- pairing --------------------------------------------------------------------------------------


def test_every_call_that_matches_its_row_shows_no_difference() -> None:
    calls = [
        TracedCall("c", 1, "Librarian", "claude-haiku-5-5", 11_422, 300, 0, 11_398, None),
        TracedCall("c", 1, "Librarian", "claude-haiku-5-5", 11_900, 120, 11_398, 480, None),
        TracedCall("c", 1, "Explorer", "claude-haiku-5-5", 3000, 400, 0, 0, 2),
    ]
    rows = [
        _row(0, input_tokens=11_422, output_tokens=300, cache_read=0, cache_write=11_398),
        _row(1, input_tokens=11_900, output_tokens=120, cache_read=11_398, cache_write=480),
        _row(2, input_tokens=3000, output_tokens=400, searches=2),
    ]

    check = usage_rows.compare(calls, rows)

    assert [p.differences for p in check.pairs] == [(), (), ()]
    assert [(p.call, p.row) for p in check.pairs] == list(zip(calls, rows, strict=True))
    assert check.differences == 0 and check.calls_without_row == 0 and check.rows_without_call == 0


def test_each_kind_of_difference_is_named() -> None:
    calls = [
        # Its cache write is missing from the row, and its searches differ.
        TracedCall("c", 1, "Explorer", "claude-haiku-5-5", 3000, 400, 0, 120, 3),
        # No row at all.
        TracedCall("c", 2, "Librarian", "claude-haiku-5-5", 5000, 80, 4000, 0, None),
        # The row reports no cache counts (NULL): not reported is not zero.
        TracedCall("c", 2, "Critic", "claude-haiku-5-5", 2000, 70, 1500, 0, None),
    ]
    rows = [
        _row(0, input_tokens=3000, output_tokens=400, cache_write=0, searches=2),
        _row(1, input_tokens=2000, output_tokens=70, cache_read=None, cache_write=None, searches=None),
        # A row no traced call made: a paid call the traces missed.
        _row(2, input_tokens=777, output_tokens=7),
    ]

    check = usage_rows.compare(calls, rows)

    by_agent = {p.call.agent if p.call else "(row only)": p for p in check.pairs}
    assert by_agent["Explorer"].differences == ("cache write: trace 120, row 0", "searches: trace 3, row 2")
    assert by_agent["Librarian"].row is None and by_agent["Librarian"].differences == ("no usage row",)
    assert by_agent["Critic"].differences == ("cache read: trace 1500, row not reported",)
    assert by_agent["(row only)"].call is None and by_agent["(row only)"].differences == ("no traced call",)
    assert (check.differences, check.calls_without_row, check.rows_without_call) == (4, 1, 1)


def test_calls_with_equal_tokens_pair_with_the_row_matching_every_count_whatever_the_rows_order() -> None:
    """Cases run side by side: rows come in time order, calls in case order, so the two orders need not agree."""
    calls = [
        TracedCall("a", 1, "Librarian", "claude-haiku-5-5", 1000, 50, 900, 0, None),
        TracedCall("b", 1, "Librarian", "claude-haiku-5-5", 1000, 50, 0, 900, None),
    ]
    rows = [_row(0, cache_read=0, cache_write=900), _row(1, cache_read=900, cache_write=0)]

    check = usage_rows.compare(calls, rows)

    assert [(p.call, p.row) for p in check.pairs] == [(calls[0], rows[1]), (calls[1], rows[0])]
    assert check.differences == 0 and check.calls_without_row == 0 and check.rows_without_call == 0


def test_a_real_difference_among_rows_with_equal_tokens_is_named_once_against_the_right_call() -> None:
    calls = [
        TracedCall("a", 1, "Librarian", "claude-haiku-5-5", 1000, 50, 900, 0, None),  # its row says 800
        TracedCall("b", 1, "Critic", "claude-haiku-5-5", 1000, 50, 0, 900, None),
    ]
    rows = [_row(0, cache_read=0, cache_write=900), _row(1, cache_read=800, cache_write=0)]

    check = usage_rows.compare(calls, rows)

    by_agent = {p.call.agent: p for p in check.pairs if p.call}
    assert by_agent["Critic"].row is rows[0] and by_agent["Critic"].differences == ()
    assert by_agent["Librarian"].row is rows[1]
    assert by_agent["Librarian"].differences == ("cache read: trace 900, row 800",)
    assert (check.differences, check.calls_without_row, check.rows_without_call) == (1, 0, 0)


def test_a_call_whose_trace_states_no_searches_does_not_take_the_row_another_call_matches_exactly() -> None:
    """A call that states fewer counts matches more rows: the calls stating more choose first."""
    calls = [
        TracedCall("a", 1, "Librarian", "claude-haiku-5-5", 1000, 50, 0, 0, None),  # any searches will do
        TracedCall("b", 1, "Explorer", "claude-haiku-5-5", 1000, 50, 0, 0, 2),
    ]
    rows = [_row(0, searches=2), _row(1, searches=0)]

    check = usage_rows.compare(calls, rows)

    assert [(p.call, p.row) for p in check.pairs] == [(calls[0], rows[1]), (calls[1], rows[0])]
    assert check.differences == 0


def test_a_model_named_differently_is_still_paired_by_its_counts_and_the_name_is_a_difference() -> None:
    calls = [TracedCall("c", 1, "Librarian", "claude-haiku-5-5", 900, 30, 0, 0, None)]
    rows = [_row(0, model="claude-haiku-5-5-20261001", input_tokens=900, output_tokens=30)]

    (pair,) = usage_rows.compare(calls, rows).pairs

    assert pair.row is rows[0]
    assert pair.differences == ("model: trace claude-haiku-5-5, row claude-haiku-5-5-20261001",)


def test_rows_never_traced_by_design_are_counted_apart_not_as_differences() -> None:
    """Embeddings are never traced (usage_check); on a Claude run the look-up scouts' Gemini rows are not either."""
    rows = [
        _row(0, model="gemini-embedding-001", vendor="gemini", output_tokens=0, cache_read=None, cache_write=None),
        _row(1, model="gemini-3.5-flash-lite", vendor="gemini", cache_read=None, cache_write=None, searches=None),
    ]

    check = usage_rows.compare([], rows)

    assert check.pairs == ()
    assert check.untraced_by_design == {"gemini-embedding-001": 1, "gemini-3.5-flash-lite": 1}
    assert check.differences == 0


def test_a_traced_gemini_call_is_held_against_its_gemini_row() -> None:
    calls = [TracedCall("c", 1, "Explorer", "gemini-3.5-flash-lite", 400, 40, 0, 0, 2)]
    rows = [_row(0, model="gemini-3.5-flash-lite", vendor="gemini", input_tokens=400, output_tokens=40)]

    (pair,) = usage_rows.compare(calls, rows).pairs

    assert pair.row is rows[0] and pair.differences == ("searches: trace 2, row 0",)


# --- what is printed ------------------------------------------------------------------------------


def test_the_table_shows_numbers_ids_and_models_and_never_reader_text() -> None:
    records = [_record("claude-smoke-two-turns", _step(1, _call(cache_write_input_tokens=900)), _step(2, _call()))]
    calls, _ = usage_rows.traced_calls(records)
    rows = [_row(0, cache_write=900), _row(1, input_tokens=1001)]

    text = "\n".join(usage_rows.markdown("run-1", "eval_run_a_1", usage_rows.compare(calls, rows), assumed=0))

    assert READER_TEXT not in text
    assert "eval_run_a_1" in text and "run-1" in text
    assert (
        "| claude-smoke-two-turns | 1 | Librarian | claude-haiku-5-5 | 1000 | 50 | 0 / 0 | 900 / 900 | - / 0 | |"
        in text
    )
    assert "no usage row" in text and "no traced call" in text
    assert "Differences: 2" in text
    # Totals, both ways: input, output, cache reads, cache writes, searches.
    assert "| Traces | 2000 | 100 | 0 | 900 | 0 |" in text
    assert "| Usage rows | 2001 | 100 | 0 | 900 | 0 |" in text


# --- the command ----------------------------------------------------------------------------------

ADMIN = "postgresql://evaluser:pw-local-321@localhost:5432/postgres"


class _Faked:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, params: dict[str, str], rows: list[UsageRow]) -> None:
        from agentic_librarian.evals import report
        from agentic_librarian.evals.report import CaseResult, RepeatResult

        self.opened: list[tuple[str, str]] = []
        record = _record("claude-smoke-two-turns", _step(1, _call(cache_write_input_tokens=900)))
        case = SimpleNamespace(id=record.case_id)
        repeat = RepeatResult(
            run_id="run-1",
            params=params,
            metrics={},
            cases=(CaseResult(case=case, record=record, scores={}),),  # type: ignore[arg-type]
        )
        monkeypatch.setenv("MLFLOW_TRACKING_URI", "sqlite:///never-opened.db")
        monkeypatch.setenv("EVAL_ADMIN_URL", ADMIN)
        monkeypatch.setattr(report, "read_repeat", lambda run_id, judge: repeat)

        @contextmanager
        def kept_session(admin: str, database: str) -> Iterator[object]:
            usage_rows.check_database_name(database)  # the real check, before anything opens
            self.opened.append((admin, database))
            yield object()

        monkeypatch.setattr(usage_rows, "kept_session", kept_session)
        monkeypatch.setattr(usage_rows, "read_rows", lambda session: rows)


def test_the_command_prints_the_table_of_the_runs_kept_database_and_exits_0_when_all_agree(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    faked = _Faked(monkeypatch, {"kept_database": "eval_run_20261230_ab12cd34_1"}, [_row(0, cache_write=900)])

    assert cli.main(["usage-rows", "run-1"]) == 0

    out = capsys.readouterr().out
    assert faked.opened == [(ADMIN, "eval_run_20261230_ab12cd34_1")]
    assert "Differences: 0" in out and "| claude-smoke-two-turns | 1 | Librarian |" in out
    assert READER_TEXT not in out and "pw-local-321" not in out


def test_the_command_exits_1_on_a_difference(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from agentic_librarian.evals import cli

    _Faked(monkeypatch, {"kept_database": "eval_run_a_1"}, [_row(0, cache_write=0)])

    assert cli.main(["usage-rows", "run-1"]) == 1
    assert "cache write: trace 900, row 0" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("params", "said"),
    [({}, "--keep-database"), ({"kept_database": "eval_base_20261215"}, "eval_base_20261215")],
    ids=["kept none", "the template"],
)
def test_the_command_refuses_a_run_that_kept_no_run_database_before_opening_anything(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], params: dict[str, str], said: str
) -> None:
    from agentic_librarian.evals import cli

    faked = _Faked(monkeypatch, params, [])

    assert cli.main(["usage-rows", "run-1"]) == 1

    assert faked.opened == []
    assert said in capsys.readouterr().err


# --- the real session ------------------------------------------------------------------------------


class _Opened:
    """Records what `kept_session` hands the guard and the engine, in order, on a throwaway sqlite engine."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from sqlalchemy import create_engine

        from agentic_librarian.evals import cli_db, guard

        self.order: list[tuple[str, Any]] = []

        def assert_eval_database(url: str, *, connect: bool = True) -> None:
            self.order.append(("guard", (url, connect)))

        def make_engine(url: str, **kwargs: Any) -> Any:
            self.order.append(("engine", (url, kwargs)))
            return create_engine("sqlite://")

        monkeypatch.setattr(guard, "assert_eval_database", assert_eval_database)
        monkeypatch.setattr(cli_db, "make_engine", make_engine)


def test_kept_session_checks_the_name_guards_the_url_and_opens_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.evals.constants import READ_ONLY_SESSION

    opened = _Opened(monkeypatch)
    url = "postgresql://evaluser:pw-local-321@localhost:5432/eval_run_20261230_ab12cd34_1"

    with usage_rows.kept_session(ADMIN, "eval_run_20261230_ab12cd34_1") as session:
        assert session is not None

    (guarded, engine) = opened.order
    assert guarded == ("guard", (url, True))
    assert engine[0] == "engine" and engine[1][0] == url
    assert engine[1][1] == {"connect_args": {"options": READ_ONLY_SESSION}}


@pytest.mark.parametrize("name", ["eval_base_20261215", "postgres", "eval_run_X"])
def test_kept_session_refuses_any_other_name_before_the_guard_or_an_engine(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    opened = _Opened(monkeypatch)

    with pytest.raises(NotAnEvalDatabaseError), usage_rows.kept_session(ADMIN, name):
        pass

    assert opened.order == []
