"""Cross-check a repeat's traced tokens against the app's own ``usage`` table.

The cost of a run is measured from its traces, which see only calls made inside an ADK span.
A paid call outside one (the web fallback's direct ``genai`` calls, a scout run inline by a
chat tool) is invisible there, but the app writes a ``usage`` row for most model calls
whatever made them, into the run database the repeat used. So before that database is
dropped its ``usage`` table is summed per model and compared with the traces.

What the ``usage`` table sees: every chat-mesh model call (``agents.metering``, under the
answering model's version), the scouts' grounded and extraction calls
(``scouts.grounded_llm``, under the requested model's name), and embedding calls
(``scouts.utils``, under the embedding model, with a chars/4 token estimate and no output).
What it cannot see: Google Search queries (only the web fallback's searches, counted in
``web_fallback_searches``), and any call whose code writes no row. Embedding models are
reported apart and never warned about: they are never traced, so they would warn on every
run. Model names are compared as the metering writes them: a traced call counts under its
``model_version`` when known, else its requested model.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.evals.records import CaseRecord

# More than this share above the traced tokens, for any model, is reported.
TOLERANCE = 0.05
EMBEDDING_MARKER = "embedding"


@dataclass(frozen=True)
class UsageComparison:
    """The usage table against the traces, for one repeat.

    Attributes:
        metrics: Run metrics: ``usage_table_input_tokens.<model>``,
            ``usage_table_output_tokens.<model>``, ``traced_input_tokens.<model>``,
            ``traced_output_tokens.<model>``, ``usage_table_embedding_rows``,
            ``usage_table_web_fallback_searches`` and ``usage_table_models_over_traced``.
        over_traced: Models whose usage-table tokens exceed the traced ones by more than
            ``TOLERANCE``, each with the larger of its input and output excess (0.25 = 25%;
            ``inf`` when nothing was traced for it).
    """

    metrics: dict[str, float]
    over_traced: dict[str, float]


def _excess(table: int, traced: int) -> float:
    if table <= traced:
        return 0.0
    return float("inf") if traced == 0 else (table - traced) / traced


def compare_usage(
    usage_rows: Iterable[tuple[str, int, int, int]], records: Sequence[CaseRecord], web_fallback_searches: int
) -> UsageComparison:
    """Compare the usage table's totals with the traced model calls.

    Args:
        usage_rows: ``(model, input tokens, output tokens, rows)`` per model, summed.
        records: The repeat's case records.
        web_fallback_searches: Rows in ``web_fallback_searches``.

    Returns:
        The comparison.
    """
    traced: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for record in records:
        for step in record.steps:
            for call in step.model_calls:
                totals = traced[call.model_version or call.model]
                totals[0] += call.input_tokens
                totals[1] += call.output_tokens
    metrics: dict[str, float] = {"usage_table_web_fallback_searches": float(web_fallback_searches)}
    over: dict[str, float] = {}
    embedding_rows = 0
    for model, input_tokens, output_tokens, rows in usage_rows:
        if EMBEDDING_MARKER in model.lower():
            embedding_rows += rows
            continue
        seen_in, seen_out = traced.get(model, [0, 0])
        metrics[f"usage_table_input_tokens.{model}"] = float(input_tokens)
        metrics[f"usage_table_output_tokens.{model}"] = float(output_tokens)
        excess = max(_excess(input_tokens, seen_in), _excess(output_tokens, seen_out))
        if excess > TOLERANCE:
            over[model] = excess
    for model, (seen_in, seen_out) in traced.items():
        metrics[f"traced_input_tokens.{model}"] = float(seen_in)
        metrics[f"traced_output_tokens.{model}"] = float(seen_out)
    metrics["usage_table_embedding_rows"] = float(embedding_rows)
    metrics["usage_table_models_over_traced"] = float(len(over))
    return UsageComparison(metrics=metrics, over_traced=over)


def read_usage(session: Session) -> tuple[list[tuple[str, int, int, int]], int]:
    """The run database's usage totals per model and its web fallback search count.

    Args:
        session: A SQLAlchemy session on the run database.

    Returns:
        ``([(model, input tokens, output tokens, rows), ...], web fallback searches)``.
    """
    from agentic_librarian.db.models import Usage, WebFallbackSearch

    rows = session.execute(
        select(Usage.model, func.sum(Usage.input_tokens), func.sum(Usage.output_tokens), func.count())
        .group_by(Usage.model)
        .order_by(Usage.model)
    ).all()
    searches = session.execute(select(func.count()).select_from(WebFallbackSearch)).scalar_one()
    return [(str(m), int(i or 0), int(o or 0), int(n)) for m, i, o, n in rows], int(searches)
