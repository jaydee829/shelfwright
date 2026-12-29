"""The usage-table cross-check: paid calls the traces did not see become visible."""

from __future__ import annotations

from dataclasses import replace

from agentic_librarian.evals import runner
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord, ModelCall
from agentic_librarian.evals.usage_check import compare_usage


def _record(*calls: ModelCall) -> CaseRecord:
    case = Case.model_validate({"id": "c", "reader": "r", "steps": [{"say": "hi", "expect": {"move": "answer"}}]})
    step = replace(runner._errored_step(case, "unused"), error=None, model_calls=calls)
    return CaseRecord(case_id="c", reader="r", steps=(step,))


def test_matching_totals_raise_nothing_and_are_logged_per_model() -> None:
    record = _record(
        ModelCall("Librarian", "gemini-x", "gemini-x-001", 1000, 100, None),
        ModelCall("Critic", "gemini-x", None, 500, 50, None),
    )
    usage = [("gemini-x", 500, 50, 1), ("gemini-x-001", 1040, 100, 1)]

    result = compare_usage(usage, [record], web_fallback_searches=0)

    assert result.over_traced == {}
    # Traced calls count under the answering version when known, as the metering writes them.
    assert result.metrics["traced_input_tokens.gemini-x-001"] == 1000
    assert result.metrics["traced_input_tokens.gemini-x"] == 500
    assert result.metrics["usage_table_input_tokens.gemini-x-001"] == 1040
    assert result.metrics["usage_table_models_over_traced"] == 0


def test_untraced_paid_calls_show_as_a_model_over_its_traced_tokens() -> None:
    record = _record(ModelCall("Librarian", "gemini-x", None, 1000, 100, None))
    # The web fallback's grounded call wrote usage rows no trace saw.
    usage = [("gemini-x", 1000, 100, 1), ("gemini-grounding", 800, 40, 2), ("gemini-embedding-001", 30, 0, 3)]

    result = compare_usage(usage, [record], web_fallback_searches=2)

    assert result.over_traced == {"gemini-grounding": float("inf")}
    assert result.metrics["usage_table_models_over_traced"] == 1
    assert result.metrics["usage_table_web_fallback_searches"] == 2
    # Embeddings are never traced: counted apart, never warned about.
    assert result.metrics["usage_table_embedding_rows"] == 3
    assert "usage_table_input_tokens.gemini-embedding-001" not in result.metrics


def test_a_call_charged_twice_shows_as_a_model_below_its_records() -> None:
    """GH #347: calls behind a tool are charged from the usage rows. Counted twice, they show here. One that is charged at
    an assumed size, because no row told it, has no row to be held against, and the report counts it."""
    call = ModelCall("Explorer", "m", "m", 1000, 100, None, behind="find_books")
    honest, twice = _record(call), _record(call, call)

    assert compare_usage([("m", 1000, 100, 1)], [honest], 0).under_traced == {}
    doubled = compare_usage([("m", 1000, 100, 1)], [twice], 0)
    assert doubled.under_traced == {"m": 1.0} and doubled.over_traced == {}
    assert doubled.metrics["usage_table_models_under_traced"] == 1
    assert compare_usage([], [honest], 0).under_traced == {"m": float("inf")}
    assert compare_usage([], [_record(replace(call, assumed=True))], 0).under_traced == {}
    assert compare_usage([("m", 960, 100, 1)], [honest], 0).under_traced == {}  # inside the margin


def test_a_gap_within_five_percent_is_tolerated_and_above_it_is_not() -> None:
    record = _record(ModelCall("Librarian", "m", None, 1000, 100, None))
    assert compare_usage([("m", 1050, 100, 1)], [record], 0).over_traced == {}
    assert compare_usage([("m", 1000, 120, 1)], [record], 0).over_traced == {"m": 0.2}
