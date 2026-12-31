"""The model calls that code makes behind a tool, noted for the record of a run (GH #347, ADR-127).

``find_books`` asks its helpers without Google's agent framework (``agents/helpers.py``): one call to the
Analyst and one to the web for each idea. No span of the framework holds them, so a run that read its
traces alone would leave out most of what the ideas cost, name the wrong models and count too few calls. The
scorers would not see what the Analyst thought up either.

**Where they are noted.** ``recording_helper_calls`` stands between ``helpers.ask`` and the provider's
function, for every provider alike. That gives the question's helper and model, the answer and the time.

**Where their cost comes from.** From the app's own usage row: a provider writes one for every answer it is
billed for (rule 3 of ``agents/helpers.py``), in the thread that asked. A row that is written while a helper
is being asked belongs to that question, and no other row does. So a call of the agent framework, whose row
its own plugin writes, is never noted here, and nothing is counted twice. At the end of a repeat the whole
usage table is held against the record once more (``usage_check``).

**How many searches a web request ran** comes from the line the app logs for each grounded answer
(``core/search_log.py``). Google's record leaves uncited searches out, so it is a lower bound, and a request is billed
two at least (``config.billed_searches``).

**What nothing says:** how much of the input came from the cache (all of it is priced in full: about 0.2 cents a
search for books too much, when the Analyst's instruction was cached); and what a request cost that broke off or
ran out of time after it was sent. Nothing is charged for it here, and Google may bill it. The report counts such
answers ("Answers of helpers that could not be used").

**Late answers.** Nobody waits for a helper past its time, and its answer is billed all the same. ``take`` waits
for those that are under way when a case ends, and charges one that still has not come at
``config.HELPER_TOKENS``, like an answer that came without a row.
"""

from __future__ import annotations

import importlib
import logging
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from itertools import zip_longest
from typing import Any

from agentic_librarian.evals.config import HELPER_TOKENS
from agentic_librarian.evals.records import FIND_BOOKS_TOOL, HelperCall, ModelCall, StepRecord

logger = logging.getLogger(__name__)

# Counted from the end of a case, which comes after every helper's own limit (15 s at most, the web's longest share in
# ideas/cycle.Limits). A request left behind ends by its own limit: on Claude the time its call had left; on Gemini a
# read limit of that call's limit or 10 s, whichever is longer. A Gemini second try after a first that failed by 11.5 s
# is sent after a 0.5 s pause, so up to 12.0 s into a 15 s call, and ends by about 27.0 s after the call began. A case
# that left such a call behind ended 15 s after it began at the soonest, so the try ends at most 12 s after the case:
# within these 20. An answer that trickles in past its read limit is charged at HELPER_TOKENS.
WAIT_SECONDS = 20.0


@dataclass
class _Asked:
    """One question on its way, filled in by the thread that asked it."""

    turn_id: str
    span_id: str | None
    helper: str
    model: str
    started: float = field(default_factory=time.monotonic)
    seconds: float | None = None
    answer: dict | None = None
    problem: str | None = None
    # (model that answered, input tokens, output tokens, cache reads, cache writes) of each usage row written meanwhile;
    # the cache counts are 0 on a row without them (every Gemini row).
    rows: list[tuple[str, int, int, int, int]] = field(default_factory=list)
    # The searches of each web answer, as the app logs them after its row.
    searches: list[int] = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)


_asking: ContextVar[_Asked | None] = ContextVar("asking_a_helper", default=None)


class HelperCallRecorder:
    """The questions asked of helpers, by the turn they were asked in. Cases run in several threads at once."""

    def __init__(self) -> None:
        self._asked: dict[str, list[_Asked]] = {}
        self._lock = threading.Lock()

    def noting(self, run: Callable[[Any], Any]) -> Callable[[Any], Any]:
        """A provider's function that notes each question it is asked, and is otherwise the same."""

        def noted(request: Any) -> Any:
            asked = self._begin(request)
            token = _asking.set(asked)
            try:
                answer = run(request)
                asked.answer = None if answer.data is None else answer.data.model_dump(mode="json")
                asked.problem = answer.problem
                return answer
            except BaseException as error:
                asked.problem = type(error).__name__
                raise
            finally:
                _asking.reset(token)
                asked.seconds = round(time.monotonic() - asked.started, 2)
                asked.done.set()

        return noted

    def _begin(self, request: Any) -> _Asked:
        from agentic_librarian.core import turn_context

        _conversation_id, turn_id = turn_context.get_turn()
        asked = _Asked(str(turn_id), _current_span_id(), request.helper, request.model)
        with self._lock:
            self._asked.setdefault(asked.turn_id, []).append(asked)
        return asked

    def take(self, turn_id: str | None, wait: float = WAIT_SECONDS) -> list[_Asked]:
        """The questions of a turn, each once, after waiting for those that are still under way.

        Args:
            turn_id: The turn (``StepRecord.turn_id``).
            wait: How long to wait for all of them together, in seconds.
        """
        with self._lock:
            asked = self._asked.pop(str(turn_id), [])
        until = time.monotonic() + wait
        for one in asked:
            one.done.wait(max(0.0, until - time.monotonic()))
        return asked


def _note_usage(_mapper: Any, _connection: Any, row: Any) -> None:
    asked = _asking.get()
    if asked is not None:
        # Read from the instance's own state: the columns are deferred, and loading one inside a flush would query.
        given = row.__dict__
        asked.rows.append(
            (
                str(row.model),
                int(row.input_tokens or 0),
                int(row.output_tokens or 0),
                int(given.get("cache_read_input_tokens") or 0),
                int(given.get("cache_creation_input_tokens") or 0),
            )
        )


def _noting_searches(emit: Callable[..., None]) -> Callable[..., None]:
    """The function that writes the app's log lines, which also tells the question being asked of its searches."""
    from agentic_librarian.core import search_log

    def noted(severity: str, message: str, fields: dict[str, object]) -> None:
        asked, count = _asking.get(), fields.get("search_queries")
        if asked is not None and message == search_log.GROUNDED_SEARCH and isinstance(count, int):
            asked.searches.append(count)
        emit(severity, message, fields)

    return noted


def _current_span_id() -> str | None:
    """The id of the tool's span, as MLflow writes it (``records.ToolCall.span_id``)."""
    from opentelemetry import trace

    context = trace.get_current_span().get_span_context()
    return trace.format_span_id(context.span_id) if context.is_valid else None


_recorder: HelperCallRecorder | None = None


def recorder() -> HelperCallRecorder | None:
    """The recorder of the run under way; None outside one."""
    return _recorder


@contextmanager
def recording_helper_calls(held: Callable[[], bool] = lambda: False) -> Iterator[HelperCallRecorder]:
    """Note every question asked of a helper, for the duration of a run.

    Installed once a run, as the enrichment stand-in is (``suite.recording_enrichment``). It fails before
    anything is spent when the app no longer has the places it looks at. Restored on exit unless ``held()``
    says that a case is still under way.
    """
    from sqlalchemy import event

    from agentic_librarian.core import search_log
    from agentic_librarian.db.models import Usage

    global _recorder
    helpers = importlib.import_module("agentic_librarian.agents.helpers")
    original, explicit, emit = helpers._registered, helpers.observe_explicit, search_log._emit
    noted = HelperCallRecorder()
    helpers._registered = lambda provider: noted.noting(original(provider))
    # A run handed to `ask` itself (the Claude Explorer's, GH #190) is noted the same way.
    helpers.observe_explicit = noted.noting
    search_log._emit = _noting_searches(emit)
    event.listen(Usage, "after_insert", _note_usage)
    _recorder = noted
    try:
        yield noted
    finally:
        if not held():
            helpers._registered, helpers.observe_explicit, search_log._emit = original, explicit, emit
            event.remove(Usage, "after_insert", _note_usage)
            _recorder = None


def with_helper_calls(step: StepRecord, asked: Sequence[_Asked]) -> StepRecord:
    """A step with the questions behind its tools: each on the call it was made in, and its cost among the
    model calls.

    Args:
        step: The step, with the calls its trace holds.
        asked: What ``HelperCallRecorder.take`` gave for its turn.
    """
    if not asked:
        return step
    tools = [call for call in step.tool_calls if call.name == FIND_BOOKS_TOOL]
    made_in: dict[str | None, list[HelperCall]] = {}
    for one in asked:
        made_in.setdefault(one.span_id, []).append(
            HelperCall(
                helper=one.helper,
                model=one.model,
                answer=one.answer,
                problem=one.problem if one.seconds is not None else "still under way when the case ended",
                seconds=one.seconds if one.seconds is not None else round(time.monotonic() - one.started, 2),
            )
        )
    astray = sorted(str(span) for span in set(made_in) - {call.span_id for call in tools})
    if astray:
        # Their cost counts all the same. Only what they answered has no search to stand under.
        logger.warning("%d questions to helpers were asked under a span that no search has", len(astray))
    return replace(
        step,
        tool_calls=tuple(
            replace(call, helpers=tuple(made_in.get(call.span_id, ()))) if call.name == FIND_BOOKS_TOOL else call
            for call in step.tool_calls
        ),
        model_calls=(*step.model_calls, *(call for one in asked for call in _model_calls(one))),
    )


# The problems of an answer that came and could not be used (``agents.helpers.Problem``): billed like a good one.
_ANSWERED_BADLY = frozenset({"refused", "cut_off", "wrong_format"})


def _model_calls(asked: _Asked) -> list[ModelCall]:
    """What a question cost: one call for each usage row; an assumed one when it was answered and no row says so."""

    def call(
        answered: str | None, tokens: tuple[int, int], *, assumed: bool, searches: int | None, cache: tuple[int, int]
    ) -> ModelCall:
        return ModelCall(
            agent=asked.helper,
            model=asked.model,
            model_version=answered,
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            search_queries=searches,
            cached_input_tokens=cache[0],
            cache_write_input_tokens=cache[1],
            behind=FIND_BOOKS_TOOL,
            assumed=assumed,
        )

    if asked.rows:
        return [
            call(model, (given, written), assumed=False, searches=searches, cache=(read, wrote))
            for (model, given, written, read, wrote), searches in zip_longest(
                asked.rows, asked.searches[: len(asked.rows)]
            )
        ]
    if asked.done.is_set() and asked.answer is None and asked.problem not in _ANSWERED_BADLY:
        return []  # no answer came, so there is nothing to bill
    return [
        call(
            None,
            HELPER_TOKENS.get(asked.helper, max(HELPER_TOKENS.values())),
            assumed=True,
            # No row, but the app may still have logged the searches the API counted (the row's insert failed):
            # those are billed; None (unknown) is charged its ceiling by `config.price_call`, never zero.
            searches=sum(asked.searches) if asked.searches else None,
            cache=(0, 0),
        )
    ]


__all__ = ["HelperCallRecorder", "recorder", "recording_helper_calls", "with_helper_calls"]
