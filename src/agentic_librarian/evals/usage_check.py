"""Cross-check a repeat's traced tokens against the app's own ``usage`` table.

The cost of a run is measured from its records: the calls its traces hold, which see only calls made
inside an ADK span, and those that code made behind ``find_books`` (``helper_calls``).
A paid call outside both (the web fallback's direct ``genai`` calls, a scout run inline by a
chat tool) is invisible there, but the app writes a ``usage`` row for most model calls
whatever made them, into the run database the repeat used. So before that database is
dropped its ``usage`` table is summed per model and compared with the records, both ways: a call the
records miss leaves the table above them, and one they count twice leaves it below.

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
from typing import TYPE_CHECKING

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.evals.records import CaseRecord

if TYPE_CHECKING:
    from agentic_librarian.evals.config import Prices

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
            ``usage_table_web_fallback_searches``, ``usage_table_models_over_traced`` and
            ``usage_table_models_under_traced``.
        over_traced: Models whose usage-table tokens exceed the traced ones by more than
            ``TOLERANCE``, each with the larger of its input and output excess (0.25 = 25%;
            ``inf`` when nothing was traced for it).
        under_traced: The reverse, as a share of the table's: models with more tokens in the records than
            rows for them.
    """

    metrics: dict[str, float]
    over_traced: dict[str, float]
    under_traced: dict[str, float]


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
                if call.assumed:
                    continue  # no row told its tokens, so there is none to hold it against
                totals = traced[call.model_version or call.model]
                totals[0] += call.input_tokens
                totals[1] += call.output_tokens
    metrics: dict[str, float] = {"usage_table_web_fallback_searches": float(web_fallback_searches)}
    over: dict[str, float] = {}
    under: dict[str, float] = {}
    unseen = dict(traced)
    embedding_rows = 0
    for model, input_tokens, output_tokens, rows in usage_rows:
        if EMBEDDING_MARKER in model.lower():
            embedding_rows += rows
            continue
        seen_in, seen_out = unseen.pop(model, [0, 0])
        metrics[f"usage_table_input_tokens.{model}"] = float(input_tokens)
        metrics[f"usage_table_output_tokens.{model}"] = float(output_tokens)
        excess = max(_excess(input_tokens, seen_in), _excess(output_tokens, seen_out))
        if excess > TOLERANCE:
            over[model] = excess
        missing = max(_excess(seen_in, input_tokens), _excess(seen_out, output_tokens))
        if missing > TOLERANCE:
            under[model] = missing
    under |= {model: float("inf") for model, (seen_in, _seen_out) in unseen.items() if seen_in}
    for model, (seen_in, seen_out) in traced.items():
        metrics[f"traced_input_tokens.{model}"] = float(seen_in)
        metrics[f"traced_output_tokens.{model}"] = float(seen_out)
    metrics["usage_table_embedding_rows"] = float(embedding_rows)
    metrics["usage_table_models_over_traced"] = float(len(over))
    metrics["usage_table_models_under_traced"] = float(len(under))
    return UsageComparison(metrics=metrics, over_traced=over, under_traced=under)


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


@dataclass(frozen=True)
class ClaudeRow:
    """One Claude call as its usage row has it (GH #190): every count the call is billed for."""

    model: str
    input_tokens: int
    output_tokens: int
    # None: the row reports no such count (NULL), which is not zero.
    cache_read_input_tokens: int | None
    cache_creation_input_tokens: int | None
    web_search_requests: int


def read_claude_rows(session: Session) -> list[ClaudeRow]:
    """Every ``anthropic`` usage row of the run database, with its cache counts (None where NULL) and searches.

    Args:
        session: A SQLAlchemy session on the run database.

    Returns:
        The rows, in no particular order.
    """
    from agentic_librarian.db.models import Usage

    found = session.execute(
        select(
            Usage.model,
            Usage.input_tokens,
            Usage.output_tokens,
            Usage.cache_read_input_tokens,
            Usage.cache_creation_input_tokens,
            Usage.web_search_requests,
        ).where(Usage.vendor == "anthropic")
    ).all()
    return [
        ClaudeRow(
            str(m), int(i or 0), int(o or 0), None if r is None else int(r), None if w is None else int(w), int(s or 0)
        )
        for m, i, o, r, w, s in found
    ]


@dataclass(frozen=True)
class ClaudeRowsCost:
    """What the Claude rows cost, and how many reported no cache counts.

    Attributes:
        usd: Dollars.
        unreported: Rows with a NULL cache read or write: their input priced at the write rate, the dearest an input
            token can be, and counted here so the charge can say so.
    """

    usd: float
    unreported: int


def claude_rows_cost(rows: Iterable[ClaudeRow], prices: Prices) -> ClaudeRowsCost:
    """``claude_rows_usd``, also for rows whose cache counts were not reported, which it counts and prices high."""
    total, unreported = 0.0, 0
    for row in rows:
        if row.cache_read_input_tokens is None or row.cache_creation_input_tokens is None:
            unreported += 1
            # Not reported is not zero: every input token priced as written, the highest input rate.
            row = ClaudeRow(
                row.model, row.input_tokens, row.output_tokens, 0, row.input_tokens, row.web_search_requests
            )
        total += claude_rows_usd([row], prices)
    return ClaudeRowsCost(usd=total, unreported=unreported)


def claude_rows_usd(rows: Iterable[ClaudeRow], prices: Prices) -> float:
    """What the Claude rows cost, each priced alone (a tier depends on the call's own size).

    Per row: (input - reads - writes) at the input rate, reads at the cached rate, writes at the 5-minute write rate,
    output at the output rate, searches at the model's search price. A model the file does not price, or a row whose
    counts cannot be priced, raises: never a low figure.

    Raises:
        MissingPriceError: A model, a write price, a search price or a size the file does not price.
        ImpossibleUsageError: Cache reads and writes above the row's input.
    """
    from agentic_librarian.evals.config import ImpossibleUsageError, MissingPriceError, _tokens_usd

    total = 0.0
    for row in rows:
        price = prices.price_of(row.model)
        if row.cache_read_input_tokens is None or row.cache_creation_input_tokens is None:
            raise ImpossibleUsageError(f"a {row.model} row reports no cache counts: price it with claude_rows_cost")
        total += _tokens_usd(
            row.input_tokens,
            row.output_tokens,
            price,
            row.cache_read_input_tokens,
            row.cache_creation_input_tokens,
            model=row.model,
        )
        if row.web_search_requests:
            if price.search_per_1000_usd is None:
                raise MissingPriceError(f"no search price for {row.model} in the prices file")
            total += row.web_search_requests * price.search_per_1000_usd / 1000
    return total
