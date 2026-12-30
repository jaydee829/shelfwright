"""What one eval case did, as plain frozen records scorers read.

A ``CaseRecord`` is what ``predict_fn`` returns: per step, the tool and model calls (from
the MLflow trace), the books presented and refused, and the reader's state before and
after (from the eval database). ``to_dict`` / ``from_dict`` make it JSON.

Trace reading follows ADK 2.14's span attributes (design spec, "Spike results"). Token
counts are summed from the model spans: MLflow's trace-level total has missed calls.

This module imports neither MLflow nor ADK, and the app's database rules only inside the
functions that query, so scorers can load records as plain data.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import MISSING, dataclass, fields, replace
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import (
    TROPE_APPROVED,
    Author,
    Edition,
    ReadingHistory,
    Series,
    Suggestions,
    Trope,
    Work,
    WorkContributor,
    WorkSeries,
    WorkTrope,
)

logger = logging.getLogger(__name__)

TURN_SPAN = "turn"
TOOL_OPERATION = "execute_tool"
MODEL_OPERATION = "generate_content"
# ADK's output-schema mechanism (the Analyst's structured answer), not a tool the agent chose.
OUTPUT_SCHEMA_TOOL_TYPE = "SetModelResponseTool"
# ADK's span over parallel tool calls (telemetry.tracing.trace_merged_tool_calls); each call
# also has its own span, so this one is not a call.
MERGED_TOOLS_NAME = "(merged tools)"
CACHED_INPUT_ATTRIBUTE = "gen_ai.usage.cache_read.input_tokens"
PRESENT_TOOL = "present_recommendations"
FIND_BOOKS_TOOL = "find_books"
AUTHOR_ROLE = "Author"
# What one search for books did, in counts and seconds (ideas/record.TRACE_ATTRIBUTE; a test ties them).
FIND_BOOKS_ATTRIBUTE = "shelfwright.find_books"

# Written by tracing.record_model_facts; repeated here so reading needs no tracing import.
_MODEL_VERSION_ATTRIBUTE = "shelfwright.model_version"
_SEARCH_QUERIES_ATTRIBUTE = "shelfwright.search_queries"
_INTERACTION_ID_ATTRIBUTE = "shelfwright.interaction_id"
_PREVIOUS_INTERACTION_ID_ATTRIBUTE = "shelfwright.previous_interaction_id"
_TOTAL_TOKENS_ATTRIBUTE = "shelfwright.total_tokens"
_CACHE_WRITE_ATTRIBUTE = "shelfwright.cache_write_input_tokens"
_AFTER_MODEL_WORK_ATTRIBUTE = "shelfwright.after_model_work_ns"
AGENT_OPERATION = "invoke_agent"


@dataclass(frozen=True)
class HelperCall:
    """One question that code asked a helper behind a tool (``find_books``, ADR-124), and what it answered.

    No span of the agent framework holds it, so the eval notes it where it is made (``helper_calls``). What it
    cost is a ``ModelCall`` of the same step with ``behind`` set.

    Attributes:
        helper: ``Analyst`` (the ideas) or ``Explorer`` (the web, for one idea).
        model: The model that was asked for.
        answer: The structured answer as JSON; None when there was none to use.
        problem: Why there was none (``agents.helpers.Problem``); None when there was one.
        seconds: How long it took. It can be longer than anybody waited for it.
    """

    helper: str
    model: str
    answer: dict | None
    problem: str | None
    seconds: float


@dataclass(frozen=True)
class ToolCall:
    """One tool call: who called it, with what, and what came back."""

    agent: str
    name: str
    tool_type: str
    args: dict
    result: Any
    # The span's start and end, for ordering calls. Defaulted because records stored before
    # 2026-12-16 do not carry them.
    started_ns: int | None = None
    ended_ns: int | None = None
    # The rest is a search for books' (``find_books``); defaulted for every other tool and older records:
    # the record it leaves on its span, in counts and seconds, and the helpers that code asked for it.
    span_id: str | None = None
    did: dict | None = None
    helpers: tuple[HelperCall, ...] = ()


def called_before(first: ToolCall, second: ToolCall) -> bool | None:
    """Whether ``first`` ran entirely before ``second``.

    Returns:
        True when ``first`` ended at or before ``second`` started, False when ``second``
        ended at or before ``first`` started, None when either lacks timing or the calls
        overlap (calls run in parallel have no order).
    """
    times = (first.started_ns, first.ended_ns, second.started_ns, second.ended_ns)
    if any(t is None for t in times):
        return None
    first_start, first_end, second_start, second_end = times
    if first_end <= second_start:  # type: ignore[operator]
        return True
    if second_end <= first_start:  # type: ignore[operator]
        return False
    return None


@dataclass(frozen=True)
class ModelCall:
    """One model call. ``model_version`` and ``search_queries`` are None when unknown;
    ``search_queries`` counts the queries the grounding record shows (it can undercount).
    ``cached_input_tokens`` is the part of ``input_tokens`` served from the provider's cache
    (0 when the span does not say, as in records stored before the field existed)."""

    agent: str
    model: str
    model_version: str | None
    input_tokens: int
    output_tokens: int
    search_queries: int | None
    cached_input_tokens: int = 0
    # The part of ``input_tokens`` written to the provider's prompt cache (Claude, GH #190); 0 when none was, or on
    # records stored before the field existed.
    cache_write_input_tokens: int = 0
    # The Interactions API interaction of this call (None when it has none, or on records
    # stored before the field existed).
    interaction_id: str | None = None
    # The interaction the request continued, as sent (None when it continued none, or on
    # records stored before the field existed).
    previous_interaction_id: str | None = None
    # The response's own total token count (None when it gave none, or on older records).
    total_tokens: int | None = None
    # The tool behind which code made the call; None for a call of the agent framework, which its trace
    # holds. Such a call comes from the app's own usage row (``helper_calls``).
    behind: str | None = None
    # No usage row told its tokens, so they are ``config.HELPER_TOKENS``' and it is charged for those.
    assumed: bool = False
    # The model span's start and end (ADK ends it only after the response was handled, tools included), and
    # how long the app's after-model plugins (usage metering) held the call, in nanoseconds (``tracing``,
    # GH #347). None for a call behind a tool, one the eval's plugin did not see, or older records.
    started_ns: int | None = None
    ended_ns: int | None = None
    after_model_work_ns: int | None = None


@dataclass(frozen=True)
class AgentRun:
    """One run of an agent within a turn (an ``invoke_agent`` span), for the time nothing in the trace covers.

    Attributes:
        agent: The agent's name.
        started_ns: The span's start.
        ended_ns: The span's end.
        last_model_ended_ns: The end of the agent's last model call in this run; None when it made none.
    """

    agent: str
    started_ns: int
    ended_ns: int
    last_model_ended_ns: int | None = None


@dataclass(frozen=True)
class SeriesLink:
    """One series a presented book is in, as the run database stores it (GH #300): facts only, no verdict.

    Attributes:
        series: The series' name.
        order_matters: Whether it is stored as read in order.
        position: The book's place in it; None when only the series is known.
        position_end: The last place of a book that holds several.
        finished: The books of the series the reader had finished once the turn was over, each as
            (work id, place, last place). ``ReaderState.read_work_ids`` says which of them already
            were before the step.
    """

    series: str
    order_matters: bool
    position: float | None
    position_end: float | None
    finished: tuple[tuple[str, float | None, float | None], ...]


@dataclass(frozen=True)
class Pick:
    """A book presented in a turn, as its pitch row and the catalog hold it now.

    ``position`` counts from 0 in the order the reader sees the rows. ``tropes`` and
    ``styles`` are None when nothing is known yet about the book. ``authors`` are the work's
    contributors with role Author; ``formats`` its distinct edition formats, None when no
    edition has one. ``reread_marked`` is whether the row marked the book as a re-read
    (GH #282); None in records stored before the field existed, which are judged by the
    reply's tags instead. ``series`` holds the series the book is in, empty when it is in none;
    None in records stored before the field existed. ``description`` is the catalog's, empty when it
    has none; None in records stored before the field existed. ``year`` is the year of first
    publication, None when the catalog has none. ``held_before`` says whether the catalog held the
    book before the run began; None in records that do not say.
    """

    pitch_id: str
    work_id: str
    title: str
    position: int
    state: str
    justification: str | None
    because_tropes: tuple[str, ...]
    because_title: str | None
    tropes: tuple[str, ...] | None
    styles: dict[str, tuple[str, ...]] | None
    genres: tuple[str, ...]
    # Defaulted because records stored before 2026-12-16 do not carry them.
    authors: tuple[str, ...] = ()
    formats: tuple[str, ...] | None = None
    reread_marked: bool | None = None
    series: tuple[SeriesLink, ...] | None = None
    description: str | None = None
    year: int | None = None
    held_before: bool | None = None


@dataclass(frozen=True)
class Refusal:
    """A book ``present_recommendations`` refused, and why.

    ``title`` is what the model called it, which the tool accepts with a label of the model's own;
    ``catalog_title`` and ``authors`` are the catalog's (``with_refused_books``). The last three are
    defaulted because records stored before they existed do not carry them.
    """

    title: str
    reason: str
    work_id: str | None = None
    catalog_title: str | None = None
    authors: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReaderState:
    """What the app would let the Librarian offer this reader, by work id."""

    read_work_ids: frozenset[str]
    reread_eligible_work_ids: frozenset[str]
    to_read_work_ids: frozenset[str]
    dismissed_work_ids: frozenset[str]
    cooling_work_ids: frozenset[str]
    history_titles: frozenset[str]
    # Titles on the To Read list (saved or being read): a pick may cite one as its reason.
    # Defaulted because records stored before 2026-12-16 do not carry it.
    to_read_titles: frozenset[str] = frozenset()
    # Authors of every work in the history, as the catalog names them (same defaulting reason).
    history_authors: frozenset[str] = frozenset()


# Why a step carries an error (StepRecord.error_kind). Records stored before the field
# existed read as None; error_kind_of works their kind out from what they hold.
FAILED_BEFORE_MODEL_CALL = "failed_before_model_call"
FAILED_DURING_TURN = "failed_during_turn"
TIMED_OUT = "timed_out"
CALL_CEILING = "call_ceiling"
TRACE_UNREADABLE = "trace_unreadable"
PRESS_FAILED = "press_failed"
NOT_RUN = "not_run"
ERROR_KINDS = (
    FAILED_BEFORE_MODEL_CALL,
    FAILED_DURING_TURN,
    TIMED_OUT,
    CALL_CEILING,
    TRACE_UNREADABLE,
    PRESS_FAILED,
    NOT_RUN,
)


# The kinds a message step can have: what the run's errored-step metrics and the report
# count. A failed press is a press step's kind; it shows in a record, not in those counts.
MESSAGE_ERROR_KINDS = tuple(kind for kind in ERROR_KINDS if kind != PRESS_FAILED)


@dataclass(frozen=True)
class StepRecord:
    """One step of a case: a chat message or a button press, and what it did.

    ``error_kind`` is one of ``ERROR_KINDS`` when ``error`` is set, else None.
    """

    index: int
    kind: Literal["message", "press"]
    turn_id: str | None
    text: str
    reply: str | None
    tool_calls: tuple[ToolCall, ...]
    model_calls: tuple[ModelCall, ...]
    picks: tuple[Pick, ...]
    refusals: tuple[Refusal, ...]
    state_before: ReaderState
    state_after: ReaderState
    seconds: float
    error: str | None
    applicable: bool
    error_kind: str | None = None
    # The reader's date in the turn, YYYY-MM-DD; None in records stored before the field existed.
    today: str | None = None
    # When the step began (wall clock, the trace's clock), and the agents' runs in its turn (GH #347).
    # None and empty in records stored before the fields existed.
    started_ns: int | None = None
    agent_runs: tuple[AgentRun, ...] = ()


def error_kind_of(step: StepRecord) -> str | None:
    """Why a step errored (one of ``ERROR_KINDS``), or None when it did not.

    A record stored before ``error_kind`` existed carries only the error text: its kind is
    "failed during the turn" when the step recorded a model call, else "failed before a
    model call" (a press step: "press failed").
    """
    if step.error is None:
        return None
    if step.error_kind is not None:
        return step.error_kind
    if step.kind == "press":
        return PRESS_FAILED
    return FAILED_DURING_TURN if step.model_calls else FAILED_BEFORE_MODEL_CALL


@dataclass(frozen=True)
class HoldoutTruth:
    """The books a hold-out case's reader variant was made without (``evals.holdout``).

    Read from the run database when the case starts. Work ids may be a real reader's: the
    record stays in the local MLflow store, and scorer rationales give their counts only.

    Attributes:
        work_ids: The held-out works, as the template's manifest lists them (most recently
            finished first).
        tropes: Approved trope names per held-out work id; an empty tuple for a work with none.
    """

    work_ids: tuple[str, ...]
    tropes: dict[str, tuple[str, ...]]


@dataclass(frozen=True)
class CaseRecord:
    """Every step of one case for one reader.

    ``holdout`` is set only for a hold-out case that started; defaulted because records
    stored before 2026-12-16 do not carry it. ``profile_tropes`` are the story elements of the
    reader's profile when the case began (``mcp.server.get_reader_profile``), on both sides of a
    comparison alike; None when they could not be read, or in older records.
    """

    case_id: str
    reader: str
    steps: tuple[StepRecord, ...]
    holdout: HoldoutTruth | None = None
    profile_tropes: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe form: tuples and sets become lists (sets sorted)."""
        return _jsonable(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CaseRecord:
        """The record ``to_dict`` produced, rebuilt."""
        return cls(
            case_id=data["case_id"],
            reader=data["reader"],
            steps=tuple(_step(s) for s in data["steps"]),
            holdout=_holdout(data.get("holdout")),
            profile_tropes=None if data.get("profile_tropes") is None else tuple(data["profile_tropes"]),
        )


def _jsonable(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        return {f.name: _jsonable(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonable(v) for v in value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, Mapping):
        return {k: _jsonable(v) for k, v in value.items()}
    return value


def _state(data: Mapping[str, Any]) -> ReaderState:
    # Only a field with a default (to_read_titles and history_authors, added after records were first stored) may
    # be absent; a record missing any other field is damaged and must not read as "nothing".
    return ReaderState(
        **{
            f.name: frozenset(data[f.name] if f.default is MISSING else data.get(f.name, f.default))
            for f in fields(ReaderState)
        }
    )


def _pick(data: Mapping[str, Any]) -> Pick:
    tropes, styles, formats = data["tropes"], data["styles"], data.get("formats")
    series = data.get("series")
    return Pick(
        **{
            **data,
            "authors": tuple(data.get("authors", ())),
            "formats": None if formats is None else tuple(formats),
            "because_tropes": tuple(data["because_tropes"]),
            "tropes": None if tropes is None else tuple(tropes),
            "styles": None if styles is None else {k: tuple(v) for k, v in styles.items()},
            "genres": tuple(data["genres"]),
            "series": None
            if series is None
            else tuple(SeriesLink(**{**s, "finished": tuple(tuple(f) for f in s["finished"])}) for s in series),
        }
    )


def _holdout(data: Mapping[str, Any] | None) -> HoldoutTruth | None:
    if data is None:
        return None
    return HoldoutTruth(
        work_ids=tuple(data["work_ids"]),
        tropes={str(work_id): tuple(names) for work_id, names in data["tropes"].items()},
    )


def _step(data: Mapping[str, Any]) -> StepRecord:
    return StepRecord(
        **{
            "error_kind": None,
            **data,
            "tool_calls": tuple(
                ToolCall(**{**c, "helpers": tuple(HelperCall(**h) for h in c.get("helpers", ()))})
                for c in data["tool_calls"]
            ),
            "model_calls": tuple(ModelCall(**c) for c in data["model_calls"]),
            "agent_runs": tuple(AgentRun(**a) for a in data.get("agent_runs", ())),
            "picks": tuple(_pick(p) for p in data["picks"]),
            "refusals": tuple(Refusal(**{**r, "authors": tuple(r.get("authors", ()))}) for r in data["refusals"]),
            "state_before": _state(data["state_before"]),
            "state_after": _state(data["state_after"]),
        }
    )


# --- from the trace ---------------------------------------------------------------------------


def _attr(span: Any, key: str) -> Any:
    # MLflow hands attributes back JSON-decoded: arguments and results are dicts, sequences lists.
    return (span.attributes or {}).get(key)


def calls_from_trace(trace: Any) -> list[tuple[list[ToolCall], list[ModelCall]]]:
    """The tool and model calls of each ``turn`` span of an MLflow trace, turns in order.

    Within a turn, calls are in start order. The caller of a tool and the agent of a model
    call is ``gen_ai.agent.name`` on the span or its nearest ancestor carrying it.
    ``set_model_response`` (ADK's output-schema mechanism) and ADK's ``(merged tools)``
    span over parallel calls are not tool calls. A model
    call's version, search count, interaction id, previous interaction id and total tokens
    are the matching entries that ``tracing.record_model_facts`` appended to its parent span;
    when the entries do not number one per model call of that parent, none of them is used.
    (A parent without the newer lists, as in traces stored before they were recorded, still
    pairs the version and search count; each missing list reads as none.)

    Args:
        trace: An ``mlflow.entities.Trace`` (anything with ``data.spans`` of spans having
            ``span_id``, ``parent_id``, ``name``, ``start_time_ns`` and ``attributes``).

    Returns:
        One ``(tool_calls, model_calls)`` per turn span.
    """
    spans = sorted(trace.data.spans, key=lambda s: s.start_time_ns)
    by_id = {s.span_id: s for s in spans}
    children: dict[str | None, list[Any]] = {}
    for span in spans:
        children.setdefault(span.parent_id, []).append(span)
    facts = _model_facts_by_span(spans, children)

    def agent_of(span: Any) -> str:
        while span is not None:
            name = _attr(span, "gen_ai.agent.name")
            if name:
                return name
            span = by_id.get(span.parent_id)
        return ""

    def descendants(span: Any) -> list[Any]:
        found: list[Any] = []
        stack = list(children.get(span.span_id, []))
        while stack:
            child = stack.pop()
            found.append(child)
            stack.extend(children.get(child.span_id, []))
        return sorted(found, key=lambda s: s.start_time_ns)

    turns: list[tuple[list[ToolCall], list[ModelCall]]] = []
    for turn in (s for s in spans if s.name == TURN_SPAN):
        tools: list[ToolCall] = []
        models: list[ModelCall] = []
        for span in descendants(turn):
            operation = _attr(span, "gen_ai.operation.name")
            if operation == TOOL_OPERATION:
                tool_type = _attr(span, "gen_ai.tool.type") or ""
                if tool_type == OUTPUT_SCHEMA_TOOL_TYPE or _attr(span, "gen_ai.tool.name") == MERGED_TOOLS_NAME:
                    continue
                tools.append(
                    ToolCall(
                        agent=agent_of(span),
                        name=_attr(span, "gen_ai.tool.name") or "",
                        tool_type=tool_type,
                        args=_args(_attr(span, "gen_ai.tool.call.arguments")),
                        result=_attr(span, "gen_ai.tool.call.result"),
                        started_ns=span.start_time_ns,
                        ended_ns=getattr(span, "end_time_ns", None),
                        span_id=str(span.span_id) if _attr(span, "gen_ai.tool.name") == FIND_BOOKS_TOOL else None,
                        did=_did(span),
                    )
                )
            elif operation == MODEL_OPERATION:
                version, queries, interaction_id, previous_id, total, after_model, written = facts.get(
                    span.span_id, (None, None, None, None, None, None, 0)
                )
                models.append(
                    ModelCall(
                        agent=agent_of(span),
                        model=_attr(span, "gen_ai.request.model") or "",
                        model_version=version,
                        input_tokens=int(_attr(span, "gen_ai.usage.input_tokens") or 0),
                        output_tokens=int(_attr(span, "gen_ai.usage.output_tokens") or 0),
                        search_queries=queries,
                        cached_input_tokens=int(_attr(span, CACHED_INPUT_ATTRIBUTE) or 0),
                        cache_write_input_tokens=written,
                        interaction_id=interaction_id,
                        previous_interaction_id=previous_id,
                        total_tokens=total,
                        started_ns=span.start_time_ns,
                        ended_ns=getattr(span, "end_time_ns", None),
                        after_model_work_ns=after_model,
                    )
                )
        turns.append((tools, models))
    return turns


def agent_runs_from_trace(trace: Any) -> list[tuple[AgentRun, ...]]:
    """The agents' runs (``invoke_agent`` spans) of each ``turn`` span of an MLflow trace, turns in order.

    Each run carries the end of the last model call made directly under it, so that the time
    between that call and the run's end, which no span covers, can be measured (GH #347). A span
    without an end (a trace read while still open) is left out.

    Args:
        trace: As for ``calls_from_trace``.

    Returns:
        One tuple of runs per turn span, in start order.
    """
    spans = sorted(trace.data.spans, key=lambda s: s.start_time_ns)
    children: dict[str | None, list[Any]] = {}
    for span in spans:
        children.setdefault(span.parent_id, []).append(span)

    def descendants(span: Any) -> list[Any]:
        found: list[Any] = []
        stack = list(children.get(span.span_id, []))
        while stack:
            child = stack.pop()
            found.append(child)
            stack.extend(children.get(child.span_id, []))
        return sorted(found, key=lambda s: s.start_time_ns)

    turns: list[tuple[AgentRun, ...]] = []
    for turn in (s for s in spans if s.name == TURN_SPAN):
        runs: list[AgentRun] = []
        for span in descendants(turn):
            ended = getattr(span, "end_time_ns", None)
            if _attr(span, "gen_ai.operation.name") != AGENT_OPERATION or ended is None:
                continue
            model_ends = [
                getattr(c, "end_time_ns", None)
                for c in children.get(span.span_id, [])
                if _attr(c, "gen_ai.operation.name") == MODEL_OPERATION
            ]
            known = [end for end in model_ends if end is not None]
            runs.append(
                AgentRun(
                    agent=_attr(span, "gen_ai.agent.name") or "",
                    started_ns=span.start_time_ns,
                    ended_ns=ended,
                    last_model_ended_ns=max(known) if known else None,
                )
            )
        turns.append(tuple(runs))
    return turns


def _did(span: Any) -> dict | None:
    """What a search for books noted on its span; None for another tool, or when it noted nothing readable."""
    value = _attr(span, FIND_BOOKS_ATTRIBUTE)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _args(value: Any) -> dict:
    """Tool arguments as a dict. Anything else (a string MLflow could not parse as JSON, or
    JSON that is not an object) is kept whole under ``"_raw"``."""
    if value is None:
        return {}
    return value if isinstance(value, dict) else {"_raw": value}


_Facts = tuple[str | None, int | None, str | None, str | None, int | None, int | None, int]


def _model_facts_by_span(spans: Sequence[Any], children: Mapping[str | None, list[Any]]) -> dict[str, _Facts]:
    """Model span id to (model version, search queries, interaction id, previous interaction id,
    total tokens, the after-model work in nanoseconds), from its parent's appended entries."""
    facts: dict[str, _Facts] = {}
    for parent in spans:
        versions = _attr(parent, _MODEL_VERSION_ATTRIBUTE)
        queries = _attr(parent, _SEARCH_QUERIES_ATTRIBUTE)
        # Lists once MLflow has stored the trace; still tuples on a trace read while it is open.
        if not isinstance(versions, (list, tuple)) or not isinstance(queries, (list, tuple)):
            continue
        # Each absent on spans written before it was recorded: none known, the rest kept.
        optional = {
            key: _attr(parent, key)
            for key in (
                _INTERACTION_ID_ATTRIBUTE,
                _PREVIOUS_INTERACTION_ID_ATTRIBUTE,
                _TOTAL_TOKENS_ATTRIBUTE,
                _AFTER_MODEL_WORK_ATTRIBUTE,
                _CACHE_WRITE_ATTRIBUTE,
            )
        }
        if any(v is not None and not isinstance(v, (list, tuple)) for v in optional.values()):
            continue
        calls = [c for c in children.get(parent.span_id, []) if _attr(c, "gen_ai.operation.name") == MODEL_OPERATION]
        present = {key: value for key, value in optional.items() if value is not None}
        counts = [len(calls), len(versions), len(queries)] + [len(v) for v in present.values()]
        if len(set(counts)) != 1:
            # A call failed before the callback ran, or the callback was not on every call:
            # no safe pairing, and silently unknown facts would look like "not reported".
            interaction_ids = optional[_INTERACTION_ID_ATTRIBUTE]
            newer = [
                f", {len(present[key])} {label}"
                for key, label in (
                    (_PREVIOUS_INTERACTION_ID_ATTRIBUTE, "previous interaction ids"),
                    (_TOTAL_TOKENS_ATTRIBUTE, "total token counts"),
                    (_AFTER_MODEL_WORK_ATTRIBUTE, "after-model work times"),
                )
                if key in present
            ]
            logger.warning(
                "model facts dropped for agent %s (span %s): %d versions, %d search counts and %d interaction ids"
                "%s for %d model calls",
                _attr(parent, "gen_ai.agent.name") or "?",
                parent.span_id,
                len(versions),
                len(queries),
                len(interaction_ids) if interaction_ids is not None else 0,
                "".join(newer),
                len(calls),
            )
            continue
        none = [None] * len(calls)
        ids = optional[_INTERACTION_ID_ATTRIBUTE] or none
        previous = optional[_PREVIOUS_INTERACTION_ID_ATTRIBUTE] or none
        totals = optional[_TOTAL_TOKENS_ATTRIBUTE] or none
        after_model = optional[_AFTER_MODEL_WORK_ATTRIBUTE] or none
        written = optional[_CACHE_WRITE_ATTRIBUTE] or none
        for call, version, count, interaction_id, previous_id, total, after, wrote in zip(
            calls, versions, queries, ids, previous, totals, after_model, written, strict=True
        ):
            facts[call.span_id] = (
                version or None,
                count if isinstance(count, int) and count >= 0 else None,
                interaction_id or None,
                previous_id or None,
                total if isinstance(total, int) and total >= 0 else None,
                after if isinstance(after, int) and after >= 0 else None,
                wrote if isinstance(wrote, int) and wrote >= 0 else 0,
            )
    return facts


def refusals_from_calls(tool_calls: Iterable[ToolCall]) -> tuple[Refusal, ...]:
    """The ``refused`` entries of every ``present_recommendations`` result, in order.

    The tool reports a refused book by work id; its title is the one the model sent for
    that id, or the id itself when the model sent none.
    """
    refusals: list[Refusal] = []
    for call in tool_calls:
        if call.name != PRESENT_TOOL or not isinstance(call.result, dict):
            continue
        picks = call.args.get("picks") if isinstance(call.args, dict) else None
        picks = [picks] if isinstance(picks, dict) else picks if isinstance(picks, list) else []
        titles = {str(p.get("work_id")): p.get("title") for p in picks if isinstance(p, dict)}
        for refused in call.result.get("refused") or []:
            if not isinstance(refused, dict):
                continue
            work_id = str(refused.get("work_id"))
            reason = refused.get("reason")
            refusals.append(
                Refusal(
                    title=titles.get(work_id) or work_id, reason="" if reason is None else str(reason), work_id=work_id
                )
            )
    return tuple(refusals)


# --- from the database ------------------------------------------------------------------------


def reader_state(session: Session, user_id: UUID, *, today: date, now: datetime | None = None) -> ReaderState:
    """The reader's state as the app's own rules see it on ``today``.

    Re-read eligibility is ``mcp.server.reread_eligibility`` applied to each work's latest
    read; held-back books are the three parts of ``pitches.service.excluded_work_ids``
    (To Read list, dismissed, cooling down). The cooldown is judged on the app's own clock
    (``pitches.service``'s current UTC time) unless ``now`` is given, exactly as the presenting
    tool judges it, so a pitch just past its window does not read as cooling.

    Args:
        session: An open session on the eval database.
        user_id: The reader.
        today: The day the re-read rule is applied on.
        now: The cooldown's clock; None for the app's own.

    Returns:
        The reader's state.
    """
    # Imported here: they pull in the app's agent and model stack, which scorers reading
    # records do not need.
    from agentic_librarian.mcp.server import reread_eligibility
    from agentic_librarian.pitches import service as pitches
    from agentic_librarian.toread import service as toread

    reads = session.execute(
        select(Work.id, Work.title, func.max(ReadingHistory.date_completed))
        .join(Edition, Edition.work_id == Work.id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
        .group_by(Work.id, Work.title)
    ).all()
    on_list = toread.active_work_ids(session, user_id=user_id)
    list_titles = session.execute(select(Work.title).where(Work.id.in_(on_list))).scalars().all() if on_list else []
    history_authors = (
        session.execute(
            select(Author.name)
            .join(WorkContributor, WorkContributor.author_id == Author.id)
            .where(WorkContributor.role == AUTHOR_ROLE, WorkContributor.work_id.in_([w for w, _t, _l in reads]))
        )
        .scalars()
        .all()
        if reads
        else []
    )
    return ReaderState(
        read_work_ids=frozenset(str(work_id) for work_id, _title, _last in reads),
        reread_eligible_work_ids=frozenset(
            str(work_id) for work_id, _title, last in reads if reread_eligibility(last, today=today)[0]
        ),
        to_read_work_ids=_ids(on_list),
        dismissed_work_ids=_ids(pitches.dismissed_work_ids(session, user_id=user_id)),
        cooling_work_ids=_ids(pitches.cooling_work_ids(session, user_id=user_id, now=now)),
        history_titles=frozenset(title for _work_id, title, _last in reads),
        to_read_titles=frozenset(list_titles),
        history_authors=frozenset(history_authors),
    )


def _ids(work_ids: Iterable[UUID]) -> frozenset[str]:
    return frozenset(str(w) for w in work_ids)


def approved_tropes(session: Session, work_ids: Iterable[UUID]) -> dict[UUID, list[str]]:
    """The approved trope names of each work, by name; a work with none is absent.

    The one query the scorers' trope data comes from: a pick's ``tropes`` and a hold-out
    case's ``HoldoutTruth.tropes``.

    Args:
        session: An open session on the eval database.
        work_ids: The works.

    Returns:
        Names per work id, sorted.
    """
    ids = list(work_ids)
    tropes: dict[UUID, list[str]] = {}
    if not ids:
        return tropes
    for work_id, name in session.execute(
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(ids), Trope.status == TROPE_APPROVED)
        .order_by(WorkTrope.work_id, Trope.name)
    ):
        tropes.setdefault(work_id, []).append(name)
    return tropes


def series_links(session: Session, user_id: UUID, work_ids: Iterable[UUID]) -> dict[UUID, tuple[SeriesLink, ...]]:
    """The series of each of these works, with what this reader has finished of each; a work in none is absent.

    Not ``series/place.py``'s statement, on purpose: the scorers that read this judge a tool that enforces
    that module's answer. A row the owner ruled "not a series" is left out, as there.

    Args:
        session: An open session on the eval database, at the tree's Alembic head.
        user_id: The reader.
        work_ids: The works.
    """

    def place(value: Any) -> float | None:
        return None if value is None else float(value)

    links = session.execute(
        select(
            WorkSeries.work_id,
            WorkSeries.series_id,
            Series.name,
            Series.order_matters,
            WorkSeries.position,
            WorkSeries.position_end,
        )
        .join(Series, Series.id == WorkSeries.series_id)
        .where(WorkSeries.work_id.in_(list(work_ids)), Series.not_a_series_at.is_(None))
        .order_by(WorkSeries.work_id, Series.name, WorkSeries.series_id)
    ).all()
    finished: dict[UUID, list[tuple[str, float | None, float | None]]] = {}
    for series_id, work_id, first, last in session.execute(
        select(WorkSeries.series_id, WorkSeries.work_id, WorkSeries.position, WorkSeries.position_end)
        .join(Edition, Edition.work_id == WorkSeries.work_id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id, WorkSeries.series_id.in_({row.series_id for row in links}))
        .distinct()
        .order_by(WorkSeries.series_id, WorkSeries.position, WorkSeries.work_id)
    ):
        finished.setdefault(series_id, []).append((str(work_id), place(first), place(last)))
    found: dict[UUID, tuple[SeriesLink, ...]] = {}
    for row in links:
        one = SeriesLink(
            series=row.name,
            order_matters=row.order_matters,
            position=place(row.position),
            position_end=place(row.position_end),
            finished=tuple(finished.get(row.series_id, ())),
        )
        found[row.work_id] = (*found.get(row.work_id, ()), one)
    return found


def with_refused_books(session: Session, refusals: Sequence[Refusal]) -> tuple[Refusal, ...]:
    """The refusals with the catalog's title and authors of each book; one the catalog lacks is left as it was.

    Args:
        session: An open session on the eval database.
        refusals: The refusals of a step (``refusals_from_calls``).
    """
    ids: dict[str, UUID] = {}
    for refusal in refusals:
        try:
            ids[refusal.work_id or ""] = UUID(refusal.work_id or "")
        except ValueError:
            continue  # refused for its id
    if not ids:
        return tuple(refusals)
    titles = dict(session.execute(select(Work.id, Work.title).where(Work.id.in_(ids.values()))).all())
    authors: dict[UUID, list[str]] = {}
    for work_id, name in session.execute(
        select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(ids.values()), WorkContributor.role == AUTHOR_ROLE)
        .order_by(WorkContributor.work_id, Author.name)
    ):
        authors.setdefault(work_id, []).append(name)
    return tuple(
        replace(r, catalog_title=titles[key], authors=tuple(authors.get(key, ())))
        if (key := ids.get(r.work_id or "")) in titles
        else r
        for r in refusals
    )


def picks_for_turn(session: Session, user_id: UUID, turn_id: UUID) -> tuple[Pick, ...]:
    """The books presented in one turn, in the order the reader sees them, with live state.

    Rows and states are ``pitches.service.recommendations_for_turns``, the source of the
    chat's own rows. ``tropes`` are the work's approved tropes (None when it has none);
    ``styles`` its visible style tags by field (None when it is not style-tagged).

    Args:
        session: An open session on the eval database.
        user_id: The reader.
        turn_id: The turn.

    Returns:
        The picks, ``position`` counting from 0.
    """
    from agentic_librarian.pitches import service as pitches
    from agentic_librarian.style_vocab import reads as style_reads

    rows = pitches.recommendations_for_turns(session, user_id=user_id, turn_ids=[turn_id]).get(turn_id, [])
    if not rows:
        return ()
    pitch_ids = [UUID(r["pitch_id"]) for r in rows]
    work_ids = {UUID(r["work_id"]) for r in rows}
    pitch_rows = {
        p.id: p for p in session.execute(select(Suggestions).where(Suggestions.id.in_(pitch_ids))).scalars().all()
    }
    works = {
        row.id: row
        for row in session.execute(
            select(Work.id, Work.genres, Work.description, Work.original_publication_year).where(Work.id.in_(work_ids))
        )
    }
    tropes = approved_tropes(session, work_ids)
    styles = style_reads.work_style_tags(session, work_ids)
    series = series_links(session, user_id, work_ids)
    authors: dict[UUID, list[str]] = {}
    for work_id, name in session.execute(
        select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(work_ids), WorkContributor.role == AUTHOR_ROLE)
        .order_by(WorkContributor.work_id, Author.name)
    ):
        authors.setdefault(work_id, []).append(name)
    formats: dict[UUID, set[str]] = {}
    for work_id, edition_format in session.execute(
        select(Edition.work_id, Edition.format).where(Edition.work_id.in_(work_ids), Edition.format.is_not(None))
    ):
        formats.setdefault(work_id, set()).add(edition_format)

    picks: list[Pick] = []
    for position, row in enumerate(rows):
        work_id, pitch = UUID(row["work_id"]), pitch_rows[UUID(row["pitch_id"])]
        work_styles = styles.get(work_id)
        picks.append(
            Pick(
                pitch_id=row["pitch_id"],
                work_id=row["work_id"],
                title=row["title"],
                position=position,
                state=row["state"],
                justification=pitch.justification,
                because_tropes=tuple(pitch.because_tropes or ()),
                because_title=pitch.because_title,
                tropes=tuple(tropes[work_id]) if work_id in tropes else None,
                styles=None
                if work_styles is None
                else {field: tuple(tag.name for tag in tags) for field, tags in work_styles.items()},
                genres=tuple(works[work_id].genres or ()),
                authors=tuple(dict.fromkeys(authors.get(work_id, ()))),
                formats=tuple(sorted(formats[work_id])) if work_id in formats else None,
                reread_marked=row["finished_on"] is not None,
                series=series.get(work_id, ()),
                description=works[work_id].description or "",
                year=works[work_id].original_publication_year,
            )
        )
    return tuple(picks)
