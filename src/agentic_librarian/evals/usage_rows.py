"""Row by row: each model call of a run's traces against the usage rows of the run's kept database (GH #190).

``usage_check`` compares totals per model at the end of every repeat. This compares call by call, after the run, for a
run started with ``--keep-database`` (its run parameter ``kept_database`` names the database): input, output, cache
reads, cache writes and searches, so that a call missing from one side, or a count the two sides disagree on, shows
by itself and not only as a gap in a total.

A traced call and a usage row are paired in three passes. First, only where they agree on everything: model (as the
metering writes it: the answering model when the trace knows it), input and output tokens, and no difference in cache
reads, cache writes or searches (a count the trace does not state matches anything). Calls run side by side, so rows
(in time order) and calls (in case order) need not come in the same order, and on the Claude route many calls share
their token counts; this pass keeps such calls from being paired crosswise into differences that are not there. Then
what is left is paired by model with input and output tokens, and failing that by the tokens alone, the model's name
then being a difference; so a real disagreement is still paired and named. In every pass the calls whose trace states
their searches choose before those whose trace does not: the latter match a superset of the rows the former match
(the only count a trace can leave unstated is searches, and a row's unreported count matches what a zero matches), so
with that order the first pass pairs as many calls exactly as any pairing could. Residual: among what is left after
it, the first free row in time order is taken, so where several leftover calls share model and tokens, which of them
a difference is named against can be a matter of order. What is left over on either side is a difference too, except rows that nothing traces by design: embedding
rows, and rows of another vendor than Anthropic (on a Claude run, the look-up scouts' Gemini calls). Those are counted
apart.

Safety: only a database named ``eval_run_<id>`` is opened (never the template ``eval_base_...``, which holds the two
consenting real readers' data), through the local-eval guard, in sessions that are read-only at the server, with a
query that names its columns and selects nothing that ties a row to a reader. What is printed is case ids, step
numbers, agent and model names, and counts: never a message or a reply.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from agentic_librarian.evals import guard
from agentic_librarian.evals.constants import READ_ONLY_SESSION
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.records import CaseRecord
from agentic_librarian.evals.snapshot import _RUN_ID, RUN_PREFIX, _check_identifier
from agentic_librarian.evals.usage_check import EMBEDDING_MARKER

KEPT_DATABASE_PARAM = "kept_database"
TRACED_VENDOR = "anthropic"


class UsageRowsError(EvalInputError):
    """The run cannot be checked row by row (it kept no database, say)."""


@dataclass(frozen=True)
class TracedCall:
    """One model call as the run's trace holds it.

    Attributes:
        case_id: The case.
        step: The step's index, from 1.
        agent: The agent that made it.
        model: The answering model when known, else the requested one (as the metering writes it).
        input_tokens: Every input token.
        output_tokens: Output tokens.
        cache_read: Of the input, read from the cache.
        cache_write: Of the input, written to the cache.
        searches: Searches it ran; None when the trace does not say.
    """

    case_id: str
    step: int
    agent: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read: int
    cache_write: int
    searches: int | None


@dataclass(frozen=True)
class UsageRow:
    """One usage row; a count is None where the row reports none (NULL), which is not zero."""

    vendor: str
    model: str
    created_at: datetime
    input_tokens: int
    output_tokens: int
    cache_read: int | None
    cache_write: int | None
    searches: int | None


@dataclass(frozen=True)
class Pair:
    """A traced call and its row; either is None when the other side has nothing for it."""

    call: TracedCall | None
    row: UsageRow | None
    differences: tuple[str, ...]


@dataclass(frozen=True)
class RowCheck:
    """The run's calls against its rows.

    Attributes:
        pairs: The traced calls in order, each with its row or none, then the rows no call matched.
        differences: Pairs with any difference.
        calls_without_row: Traced calls no row matched.
        rows_without_call: Anthropic rows no traced call matched.
        untraced_by_design: Rows nothing traces (embeddings, other vendors' rows no call matched), by model.
    """

    pairs: tuple[Pair, ...]
    differences: int
    calls_without_row: int
    rows_without_call: int
    untraced_by_design: Mapping[str, int] = field(default_factory=dict)


def check_database_name(name: str) -> str:
    """The name, when it is a run database's (``eval_run_<id>``, at most 63 bytes).

    Raises:
        NotAnEvalDatabaseError: For any other name, the template ``eval_base_...`` included.
    """
    _check_identifier(name, _RUN_ID, RUN_PREFIX)
    return name


def kept_database(params: Mapping[str, str]) -> str:
    """The database a run kept, from its run parameter, checked by ``check_database_name``.

    Raises:
        UsageRowsError: The run kept none (it was not started with ``--keep-database``).
        NotAnEvalDatabaseError: The parameter names something other than a run database.
    """
    name = params.get(KEPT_DATABASE_PARAM)
    if not name:
        raise UsageRowsError(
            "the run records no kept database: only a run started with --keep-database can be checked row by row"
        )
    return check_database_name(str(name))


def traced_calls(records: Iterable[CaseRecord]) -> tuple[list[TracedCall], int]:
    """Every model call of the records, in order, and how many were left out as assumed (no row told their tokens)."""
    calls: list[TracedCall] = []
    assumed = 0
    for record in records:
        for step in record.steps:
            for call in step.model_calls:
                if call.assumed:
                    assumed += 1
                    continue
                calls.append(
                    TracedCall(
                        record.case_id,
                        step.index,
                        call.agent,
                        call.model_version or call.model,
                        call.input_tokens,
                        call.output_tokens,
                        call.cached_input_tokens,
                        call.cache_write_input_tokens,
                        call.search_queries,
                    )
                )
    return calls, assumed


def _by_design(row: UsageRow) -> bool:
    return EMBEDDING_MARKER in row.model.lower() or row.vendor != TRACED_VENDOR


def _count_difference(name: str, traced: int | None, row: int | None) -> str | None:
    if traced is None:
        return None  # the trace does not say: nothing to hold the row against
    if row is None:
        return f"{name}: trace {traced}, row not reported" if traced else None
    return f"{name}: trace {traced}, row {row}" if traced != row else None


def _differences(call: TracedCall, row: UsageRow) -> tuple[str, ...]:
    found = [f"model: trace {call.model}, row {row.model}"] if call.model != row.model else []
    for name, traced, held in (
        ("cache read", call.cache_read, row.cache_read),
        ("cache write", call.cache_write, row.cache_write),
        ("searches", call.searches, row.searches),
    ):
        said = _count_difference(name, traced, held)
        if said:
            found.append(said)
    return tuple(found)


def compare(calls: Sequence[TracedCall], rows: Sequence[UsageRow]) -> RowCheck:
    """Pair each traced call with a usage row and name every difference.

    Exact matches are paired first, then the rest by model and tokens, then by tokens alone; the calls whose trace
    states their searches choose first. The module's docstring says why, and what residual is left.

    Args:
        calls: The traced calls, in order.
        rows: The usage rows, oldest first.

    Returns:
        The check.
    """
    free = list(range(len(rows)))
    matched: dict[int, int] = {}
    # A call whose trace does not state its searches matches a superset of the rows another call with the same
    # model, tokens and cache counts matches, so it chooses last (see the module's docstring).
    stating_first = sorted(range(len(calls)), key=lambda n: calls[n].searches is None)
    for keyed in (
        lambda c, r: (
            (c.model, c.input_tokens, c.output_tokens) == (r.model, r.input_tokens, r.output_tokens)
            and not _differences(c, r)
        ),
        lambda c, r: (c.model, c.input_tokens, c.output_tokens) == (r.model, r.input_tokens, r.output_tokens),
        lambda c, r: (c.input_tokens, c.output_tokens) == (r.input_tokens, r.output_tokens),
    ):
        for n in stating_first:
            call = calls[n]
            if n in matched:
                continue
            found = next((i for i in free if keyed(call, rows[i])), None)
            if found is not None:
                matched[n] = found
                free.remove(found)
    pairs = [
        Pair(call, rows[matched[n]], _differences(call, rows[matched[n]]))
        if n in matched
        else Pair(call, None, ("no usage row",))
        for n, call in enumerate(calls)
    ]
    by_design: Counter[str] = Counter()
    for i in free:
        if _by_design(rows[i]):
            by_design[rows[i].model] += 1
        else:
            pairs.append(Pair(None, rows[i], ("no traced call",)))
    return RowCheck(
        pairs=tuple(pairs),
        differences=sum(1 for p in pairs if p.differences),
        calls_without_row=sum(1 for p in pairs if p.row is None),
        rows_without_call=sum(1 for p in pairs if p.call is None),
        untraced_by_design=dict(sorted(by_design.items())),
    )


def _shown(value: int | None) -> str:
    return "-" if value is None else str(value)


def _line(cells: Sequence[str], last: str) -> str:
    return "| " + " | ".join(cells) + (f" | {last} |" if last else " | |")


def markdown(run_id: str, database: str, check: RowCheck, *, assumed: int) -> list[str]:
    """The check as markdown: one row per call, the totals both ways, and what was counted apart.

    Args:
        run_id: The MLflow run.
        database: Its kept database.
        check: ``compare``'s result.
        assumed: Calls left out as assumed (``traced_calls``).

    Returns:
        The lines.
    """
    lines = [
        f"## Usage rows of run {run_id}, database {database}",
        "",
        f"Differences: {check.differences} (traced calls with no row: {check.calls_without_row}; Anthropic rows with no"
        f" traced call: {check.rows_without_call})",
        "",
        "| Case | Step | Agent | Model | Input | Output | Cache read (trace / row) | Cache write (trace / row)"
        " | Searches (trace / row) | Differences |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for pair in check.pairs:
        call, row = pair.call, pair.row
        source = call if call is not None else row
        assert source is not None
        lines.append(
            _line(
                [
                    call.case_id if call else "-",
                    str(call.step) if call else "-",
                    call.agent if call else "-",
                    source.model,
                    str(source.input_tokens),
                    str(source.output_tokens),
                    f"{_shown(call.cache_read if call else None)} / {_shown(row.cache_read if row else None)}",
                    f"{_shown(call.cache_write if call else None)} / {_shown(row.cache_write if row else None)}",
                    f"{_shown(call.searches if call else None)} / {_shown(row.searches if row else None)}",
                ],
                "; ".join(pair.differences),
            )
        )
    traced = [p.call for p in check.pairs if p.call is not None]
    held = [p.row for p in check.pairs if p.row is not None]
    lines += [
        "",
        "| Totals | Input | Output | Cache reads | Cache writes | Searches |",
        "|---|---|---|---|---|---|",
        "| Traces | {} | {} | {} | {} | {} |".format(
            *(
                sum(v)
                for v in _columns(
                    (c.input_tokens, c.output_tokens, c.cache_read, c.cache_write, c.searches) for c in traced
                )
            )
        ),
        "| Usage rows | {} | {} | {} | {} | {} |".format(
            *(
                sum(v)
                for v in _columns(
                    (r.input_tokens, r.output_tokens, r.cache_read, r.cache_write, r.searches) for r in held
                )
            )
        ),
    ]
    if check.untraced_by_design:
        apart = ", ".join(f"{model} {count}" for model, count in check.untraced_by_design.items())
        lines += ["", f"Rows nothing traces by design (embeddings; other vendors' rows no call matched): {apart}"]
    if assumed:
        lines += ["", f"Calls left out as assumed (no usage row told their tokens when the run read them): {assumed}"]
    return lines


def _columns(rows: Iterable[tuple[int | None, ...]]) -> list[list[int]]:
    """Columns of counts, a missing count as 0."""
    columns: list[list[int]] = [[], [], [], [], []]
    for row in rows:
        for column, value in zip(columns, row, strict=True):
            column.append(value or 0)
    return columns


def rows_query() -> Select[Any]:
    """Every usage row's counts, oldest first: column-explicit, and nothing that ties a row to a reader."""
    from agentic_librarian.db.models import Usage

    return select(
        Usage.vendor,
        Usage.model,
        Usage.created_at,
        Usage.input_tokens,
        Usage.output_tokens,
        Usage.cache_read_input_tokens,
        Usage.cache_creation_input_tokens,
        Usage.web_search_requests,
    ).order_by(Usage.created_at, Usage.id)


def read_rows(session: Session) -> list[UsageRow]:
    """The usage rows of the database the session is on (``rows_query``)."""
    return [
        UsageRow(str(v), str(m), at, int(i or 0), int(o or 0), r, w, s)
        for v, m, at, i, o, r, w, s in session.execute(rows_query()).all()
    ]


@contextmanager
def kept_session(admin_url: str, database: str) -> Iterator[Session]:
    """A read-only session on a kept run database, after the name check and the local-eval guard.

    Args:
        admin_url: The local maintenance URL (``cli_db.admin_url``); only its host, port and credentials are used.
        database: The run database's name.

    Yields:
        The session; every transaction on it is read-only at the server.

    Raises:
        NotAnEvalDatabaseError: Not a run database's name, not local, or the server is Cloud SQL.
    """
    from agentic_librarian.evals import cli_db

    check_database_name(database)
    url = make_url(admin_url).set(database=database).render_as_string(hide_password=False)
    guard.assert_eval_database(url, connect=True)
    engine = cli_db.make_engine(url, connect_args={"options": READ_ONLY_SESSION})
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()
