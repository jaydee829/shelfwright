"""Run one eval case through the Librarian chat path and record what each step did.

``run_case`` plays one case as a fresh copy of its reader: each message goes through
``chat.turn`` (the web chat's own turn driver) and each button press through the app's own
handler. ``suite.run_suite`` runs a case set with it, once per repeat.

Import order matters: ``tracing.configure_tracing`` refuses once ADK has emitted a span, so
this module imports neither ``google.adk`` nor the ``agentic_librarian.agents`` package at
import time; ``suite.run_suite`` configures tracing before anything imports them.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import Awaitable, Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy.orm import Session

from agentic_librarian.chat.backend import Opener, TurnRequest
from agentic_librarian.chat.interactions import InteractionStore
from agentic_librarian.evals import helper_calls, terminal
from agentic_librarian.evals.cases import Case, Step
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.holdout import read_holdout_truth, template_key
from agentic_librarian.evals.readers import clone_reader
from agentic_librarian.evals.records import (
    CALL_CEILING,
    NOT_RUN,
    PRESS_FAILED,
    TIMED_OUT,
    TRACE_UNREADABLE,
    TURN_SPAN,
    CaseRecord,
    HoldoutTruth,
    Pick,
    ReaderState,
    StepRecord,
    agent_runs_from_trace,
    calls_from_trace,
    error_kind_of,
    picks_for_turn,
    reader_state,
    refusals_from_calls,
    with_refused_books,
)
from agentic_librarian.evals.tracing import (
    AFTER_MODEL_CLOCK_PLUGIN,
    after_model_clock,
    record_model_facts,
    record_request_facts,
)

if TYPE_CHECKING:
    from google.adk.runners import Runner

logger = logging.getLogger(__name__)

_EMPTY: frozenset[str] = frozenset()
EMPTY_STATE = ReaderState(_EMPTY, _EMPTY, _EMPTY, _EMPTY, _EMPTY, _EMPTY)


# --- the mesh ---------------------------------------------------------------------------------


def attach_model_facts(root: Any) -> list[Any]:
    """Register ``tracing.record_model_facts`` FIRST on every agent of a mesh, and
    ``tracing.record_request_facts`` first among its before-model callbacks.

    ADK runs an agent's model callbacks in order and stops at the first that returns a
    response. Neither of these ever returns one, so placed first they always run and never
    keep the agent's own callbacks (the Explorer's search logger) from running.
    Agents are found from the root through its ``AgentTool`` tools.

    Args:
        root: The mesh's root agent (the Librarian).

    Returns:
        Every agent reached, root first.
    """
    from google.adk.tools.agent_tool import AgentTool

    reached: list[Any] = []
    pending = [root]
    while pending:
        agent = pending.pop(0)
        if any(agent is seen for seen in reached):
            continue
        reached.append(agent)
        callbacks = list(agent.canonical_after_model_callbacks)
        if record_model_facts not in callbacks:
            agent.after_model_callback = [record_model_facts, *callbacks]
        before = list(agent.canonical_before_model_callbacks)
        if record_request_facts not in before:
            agent.before_model_callback = [record_request_facts, *before]
        pending.extend(tool.agent for tool in getattr(agent, "tools", []) if isinstance(tool, AgentTool))
    return reached


def attach_after_model_clock(runner: Any) -> None:
    """Put ``tracing.after_model_clock`` first among a runner's plugins, once (GH #347).

    The app's plugin list is not changed elsewhere: the eval's plugin only notes a time on the span. A
    runner without a plugin list is left as it is.
    """
    plugins = getattr(getattr(runner, "plugin_manager", None), "plugins", None)
    if not isinstance(plugins, list):
        # A runner without ADK's plugin manager (a test's stand-in): its after-model work stays unknown.
        return
    if not any(getattr(p, "name", None) == AFTER_MODEL_CLOCK_PLUGIN for p in plugins):
        plugins.insert(0, after_model_clock())


def _eval_runner() -> Runner:
    """A fresh metered runner (``runtime.build_runner``) with model facts on every agent and the after-model clock."""
    from agentic_librarian.agents import runtime

    runner = runtime.build_runner()
    instrument(runner)
    return runner


def instrument(runner: Runner) -> None:
    """What the eval adds to every runner it opens a turn on: model facts on every agent and the after-model clock.

    Shared by the Gemini runner and the Claude route's (GH #190), so a configuration's timing diagnostics do not depend
    on its provider (Codex, PR #425).
    """
    attach_model_facts(runner.agent)
    attach_after_model_clock(runner)


# The list ``_load_genre_list`` last loaded. Compared by identity with what the cache serves.
_genres_loaded: tuple[str, ...] | None = None
# Cases open their turns in parallel threads: without it two first turns could each load, leave
# one's list here and the other's in the cache, and so load again later in the run.
_genres_lock = threading.Lock()


def _load_genre_list() -> None:
    """Load the run database's genre list for the Analyst, once per run database, or raise.

    Not on every turn: a case can add a book to its run database, and a genre that reaches its
    fifth work that way would change the Analyst's text in the middle of a run, away from the one
    ``suite.run_suite`` recorded from the template. The cache serves one database's list, so a
    list loaded for the previous repeat's copy is not reused. Blocking.
    """
    global _genres_loaded
    from agentic_librarian.agents import genre_list

    with _genres_lock:
        if _genres_loaded is None or genre_list.current() is not _genres_loaded:
            _genres_loaded = genre_list.load_strict()


# The names of the catalog that ``_pin_catalog_names`` last loaded, and the database they are from.
_names_loaded: tuple[object, Any] | None = None
_names_lock = threading.Lock()


def _pin_catalog_names() -> None:
    """Load the run database's names (``ideas/names.py``) once, and keep them for the whole repeat, or raise.

    The chat takes what is cached, waits two seconds for a first load and goes without names after that,
    which is a search without ideas. A measurement must not. Nor may the list change in the middle of a run,
    as it does every five minutes in the app: it is part of the Analyst's text, and the run has recorded one.
    Blocking.
    """
    global _names_loaded
    from agentic_librarian.ideas import names

    with _names_lock:
        source = names.database_manager()
        if _names_loaded is None or _names_loaded[0] is not source:
            _names_loaded = (source, names.require_tropes(names.load_from_database()))
        names._CACHE.install(_names_loaded[1])  # anew for each turn: what is young is not loaded again


# The eval's one switch to the Claude route (GH #190, ADR-139). Read here and nowhere else: the API process never
# imports this module; a web turn's route is `chat.routing.web_route`'s (Gemini unless the account is allow-listed).
PROVIDER_SETTING = "CHAT_PROVIDER"


def claude_selected() -> bool:
    """Whether this eval run puts every agent on Claude (`CHAT_PROVIDER=claude`).

    Returns:
        True only for the word ``claude``; anything else, or nothing, is Gemini.

    Raises:
        EvalInputError: For a provider this eval does not know, so a typo cannot run Gemini as if it were Claude.
    """
    chosen = os.environ.get(PROVIDER_SETTING, "").strip().lower()
    if chosen not in ("", "gemini", "claude"):
        raise EvalInputError(f"{PROVIDER_SETTING}={chosen!r}: the eval knows gemini and claude")
    return chosen == "claude"


def eval_plan(plan: Any) -> Any:
    """The turn plan as this run sends it: on a Claude run with Claude's route, so that the turn's search for books
    (`chat.turn._search_state`, `TurnState.provider`) asks Claude's helpers and not Gemini's. Else the plan as made.

    Args:
        plan: What `chat.turn.plan_turn` made for the eval, with its default route, Gemini's.
    """
    if not claude_selected():
        return plan
    from agentic_librarian.agents.claude_chat import CLAUDE_APP_ROUTE

    return replace(plan, route=CLAUDE_APP_ROUTE)


async def open_eval_conversation(request: TurnRequest) -> Any:
    """The web chat's opener (``api.main._open_conversation``) plus the model-facts callback.

    Like the endpoint it opens the turn on the Gemini backend with a fresh metered runner for
    every turn; the differences are ``attach_model_facts`` on the built mesh and the style
    tags: passing a runner skips the endpoint's ``style_tags.awarm``, and that falls back to
    the seed list when the load is slow or fails. A measurement must not, so the vocabulary
    of the run's database is loaded first, without that fallback; a failure raises and the
    step is recorded as failed. The run's suite records the same vocabulary
    (``_template_vocabulary``). With genre search on the genre list is loaded the same way
    (``_load_genre_list``; the suite's is ``_template_genres``); off, it is not read. With ideas on
    the names of the catalog are (``_pin_catalog_names``; ``_template_names``).

    With ``CHAT_INTERACTIONS_API`` on (the "Interactions on" configuration), the turn continues
    from the conversation's newest Librarian interaction in this process's store, and the
    turn's own newest one replaces it once the reply is in (``ChainedConversation``). Off, the
    store is never touched and the conversation is returned as the backend opened it.

    Args:
        request: The turn to open.

    Returns:
        The open conversation.
    """
    import asyncio

    from agentic_librarian.agents import style_tags, switches
    from agentic_librarian.agents.gemini_chat import GeminiChatBackend
    from agentic_librarian.agents.services import librarian_uses_interactions_api
    from agentic_librarian.chat import interactions

    # The eval is the one process allowed to honour CHAT_INTERACTIONS_API (it makes Google
    # retain what is sent); elsewhere the mesh ignores the variable.
    interactions.allow_interactions_api()
    await asyncio.to_thread(style_tags.load_strict)
    if switches.genre_search_on():
        await asyncio.to_thread(_load_genre_list)
    if switches.ideas_on():
        await asyncio.to_thread(_pin_catalog_names)
    if claude_selected():
        if librarian_uses_interactions_api():
            raise EvalInputError(f"{PROVIDER_SETTING}=claude and CHAT_INTERACTIONS_API=on cannot run together")
        from agentic_librarian.agents.claude_chat import CLAUDE_APP_ROUTE, ClaudeChatBackend

        backend = ClaudeChatBackend(on_runner=instrument)
        return await backend.open(replace(request, route=CLAUDE_APP_ROUTE))
    if not librarian_uses_interactions_api():
        return await GeminiChatBackend(build_runner=_eval_runner).open(request)

    store = interactions.interaction_store()
    built: list[Runner] = []

    def build() -> Runner:
        built.append(_eval_runner())
        return built[-1]

    backend = GeminiChatBackend(build_runner=build, previous_interaction_id=store.get(request.session_id))
    conversation = await backend.open(request)
    return ChainedConversation(conversation, runner=built[-1], request=request, store=store)


class ChainedConversation:
    """A Librarian conversation that, after each reply, stores the turn's newest Librarian
    interaction id for the conversation's next turn (evaluation only, GH #193).

    The id is read from the turn's ADK session, in this process: the Librarian's model-response
    events carry the response's interaction id, and the one kept is the one ADK itself would
    continue from (``newest_librarian_interaction``). A turn that raises stores nothing.
    """

    def __init__(self, inner: Any, *, runner: Runner, request: TurnRequest, store: InteractionStore) -> None:
        """Wraps an open conversation.

        Args:
            inner: The conversation the Gemini backend opened.
            runner: The runner it runs on.
            request: The turn it was opened for; its ``session_id`` is the conversation id.
            store: Where the conversation's newest interaction id is kept.
        """
        self._inner = inner
        self._runner = runner
        self._request = request
        self._store = store

    async def asend(self, message: str) -> str:
        """Sends the message, then stores the turn's newest Librarian interaction id.

        Args:
            message: The reader's message.

        Returns:
            The reply text.
        """
        from agentic_librarian.agents.runtime import APP_NAME

        reply = await self._inner.asend(message)
        session = await self._runner.session_service.get_session(
            app_name=APP_NAME, user_id=self._request.user_id, session_id=self._request.session_id
        )
        newest = newest_librarian_interaction(session.events if session is not None else [], self._runner.agent.name)
        if newest is not None:
            self._store.put(self._request.session_id, newest)
        return reply

    def close(self) -> None:
        """Closes the wrapped conversation."""
        self._inner.close()


def newest_librarian_interaction(events: list[Any], agent_name: str) -> str | None:
    """The interaction id ADK 2.14.1 would continue the root agent's conversation from.

    The same rule as ADK's ``_find_previous_interaction_state``
    (flows/llm_flows/context/_interactions.py) for the root agent: the newest event outside
    any branch, authored by exactly ``agent_name``, that carries an interaction id. Stricter
    in one way: an event carrying an ``error_code`` is skipped, because a failed interaction
    comes back with an id too and must never be chained from.

    Args:
        events: The session's events, oldest first.
        agent_name: The root agent's name.

    Returns:
        The id, or None when no such event exists.
    """
    for event in reversed(events):
        if not event.branch and event.author == agent_name and event.interaction_id and not event.error_code:
            return event.interaction_id
    return None


# --- one case ---------------------------------------------------------------------------------


@contextmanager
def _session() -> Iterator[Session]:
    # Read at call time: run_database swaps the manager for the run's.
    from agentic_librarian.mcp import server

    with server.db_manager.get_session() as session:
        yield session


def _in_trace() -> bool:
    import mlflow

    return mlflow.get_current_active_span() is not None


@contextmanager
def _turn_span(number: int, text: str) -> Iterator[None]:
    """A ``turn`` span under the case's trace; nothing when no trace is active (a direct call)."""
    if not _in_trace():
        yield
        return
    import mlflow

    with mlflow.start_span(name=TURN_SPAN, span_type="AGENT") as span:
        span.set_inputs({"step": number, "message": text})
        yield


def _tag_trace(tags: Mapping[str, str]) -> None:
    if _in_trace():
        import mlflow

        mlflow.update_current_trace(tags=dict(tags))


class TraceUnreadableError(LookupError):
    """The case's trace is active but MLflow's in-memory trace manager no longer holds it."""


def _calls_by_turn() -> list[tuple[list, list, tuple]] | None:
    """The tool calls, model calls and agent runs of each finished turn span of the active trace; None outside a trace.

    The trace is still open (its root is the running case span), so it is read from MLflow's
    in-memory trace manager, an internal API; ``records.calls_from_trace`` reads the copy. The agent
    runs (``records.agent_runs_from_trace``) only time the turn: when they cannot be read the turn
    has none, and nothing else changes.

    Raises:
        TraceUnreadableError: Inside a trace the manager no longer holds (evicted).
    """
    if not _in_trace():
        return None
    import mlflow
    from mlflow.tracing.trace_manager import InMemoryTraceManager

    with InMemoryTraceManager.get_instance().get_trace(mlflow.get_active_trace_id()) as trace:
        if trace is None:
            raise TraceUnreadableError("MLflow's in-memory trace manager no longer holds the case's trace")
        copy = trace.to_mlflow_trace()
    calls = calls_from_trace(copy)
    try:
        runs = agent_runs_from_trace(copy)
    except Exception:  # noqa: BLE001 - a timing aid; the calls still count
        logger.warning("could not read the agents' runs from the trace", exc_info=True)
        runs = []
    if len(runs) != len(calls):
        runs = [()] * len(calls)
    return [(tools, models, agents) for (tools, models), agents in zip(calls, runs, strict=True)]


def _step_record(case: Case, index: int, **fields: Any) -> StepRecord:
    step = case.steps[index]
    values: dict[str, Any] = {
        "index": index + 1,
        "kind": "message" if step.say is not None else "press",
        "turn_id": None,
        "text": step.say if step.say is not None else _press_text(case, index),
        "reply": None,
        "tool_calls": (),
        "model_calls": (),
        "picks": (),
        "refusals": (),
        "state_before": EMPTY_STATE,
        "state_after": EMPTY_STATE,
        "seconds": 0.0,
        "error": None,
        "applicable": True,
    }
    values.update(fields)
    return StepRecord(**values)


def _errored_step(case: Case, error: str) -> StepRecord:
    """A case that could not start: its first step, carrying the error."""
    return _step_record(case, 0, error=error)


def not_run_steps(case: Case, start: int, reason: str) -> list[StepRecord]:
    """The case's steps from ``start`` (0-based) on, each recorded as not run, with the reason.

    Args:
        case: The case.
        start: The first step not run.
        reason: Why, e.g. "the run was stopped".

    Returns:
        One step record per remaining step, ``error_kind`` ``NOT_RUN``.
    """
    return [
        _step_record(case, index, error=f"not run: {reason}", error_kind=NOT_RUN)
        for index in range(start, len(case.steps))
    ]


def _press_text(case: Case, index: int) -> str:
    step = case.steps[index]
    return f"press {step.press} on pick {step.pick} of step {case.press_target(index)}"


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"


# ADK's error when a run passes RunConfig.max_llm_calls (ADK_MAX_LLM_CALLS), matched by name
# so this module need not import ADK. In ADK 2.14.1 a hit inside a sub-agent (the mesh's
# AgentTool runs it in a nested Runner) raises through the caller's run as well, so the whole
# turn ends with this error, whichever agent hit the ceiling.
CALL_CEILING_ERROR = "LlmCallsLimitExceededError"


class TurnTimeoutError(TimeoutError):
    """A turn ran past the run's ``turn_timeout_seconds``."""


async def _bounded(awaitable: Awaitable[Any], seconds: float | None) -> Any:
    """Await with a timeout; only this timeout becomes ``TurnTimeoutError``.

    A ``TimeoutError`` raised inside the turn (an HTTP read, say) stays what it was.
    """
    if seconds is None:
        return await awaitable
    scope = asyncio.timeout(seconds)
    try:
        async with scope:
            return await awaitable
    except TimeoutError:
        if scope.expired():
            raise TurnTimeoutError(f"the turn ran past its {seconds:g} s timeout") from None
        raise


def _error_kind(step: Step, error: BaseException) -> str | None:
    """The kind of a step's failure when the error itself tells; None when the trace must."""
    if isinstance(error, TurnTimeoutError):
        return TIMED_OUT
    if any(cls.__name__ == CALL_CEILING_ERROR for cls in type(error).__mro__):
        return CALL_CEILING
    if step.say is None:
        return PRESS_FAILED
    return None


def _press(step: Step, pick: Pick, user_id: UUID) -> None:
    """Press a button through the app's own handler, as the signed-in reader."""
    from agentic_librarian.api import pitches as pitches_api
    from agentic_librarian.api import to_read as to_read_api
    from agentic_librarian.api.auth import AuthenticatedUser
    from agentic_librarian.core.user_context import as_user

    user = AuthenticatedUser(id=user_id, email="")
    with as_user(user_id):
        if step.press == "save":
            to_read_api.add_to_read(to_read_api.AddToReadRequest(pitch_id=UUID(pick.pitch_id)), user)
        else:
            pitches_api.dismiss(UUID(pick.pitch_id), user)


def _profile_tropes(user_id: UUID) -> tuple[str, ...] | None:
    """The story elements of the reader's profile, as the chat's tool gives them; None when it cannot be read.

    Read whatever the switches say, so that ``ideas_beyond_profile`` measures both sides by one profile.
    """
    from agentic_librarian.core.user_context import as_user
    from agentic_librarian.mcp import server

    try:
        with as_user(user_id):
            profile = server.get_reader_profile()
        return tuple(str(entry["trope"]) for entry in profile["tropes"])
    except Exception:  # noqa: BLE001 - one measure goes without; the case is run all the same
        logger.warning("could not read a reader's profile for the record", exc_info=True)
        return None


def run_case(
    case: Case,
    *,
    template_users: dict[str, UUID],
    shift_days: int,
    today: date,
    catalog: Collection[str] | None = None,
    open_conversation: Opener | None = None,
    stop: Callable[[], str | None] | None = None,
    turn_timeout: float | None = None,
) -> CaseRecord:
    """Play one case as a fresh copy of its reader and record every step it attempted.

    Records: one ``StepRecord`` per attempted step, in case order, ``index`` counting from 1
    as ``of_step`` and ``pick`` do. A step that fails (a turn, a press, a state read) is
    recorded with ``error`` set and ends the case, so the record is a prefix of the case. A
    press on a pick the target turn did not present is recorded with ``applicable=False``
    and calls nothing. When the reader cannot be copied, the record holds one synthetic
    step, the case's first, with the error and empty states. Nothing here raises for a
    failing case: the suite goes on.

    ``stop`` is asked before the reader is copied and before every step; once it gives a
    reason, that step and every later one are recorded as not run (``error_kind``
    ``NOT_RUN``) and nothing more is called. A step already under way is not interrupted.

    Every errored step carries an ``error_kind``. A turn past ``turn_timeout`` is cancelled
    and recorded as ``TIMED_OUT``; the limit: a tool already running in a worker thread
    cannot be cancelled, so ``asyncio.run`` still waits for it, and the step can take longer
    than the timeout. A turn in which ADK's model-call ceiling (``ADK_MAX_LLM_CALLS``) was
    hit, by the Librarian or by a sub-agent (whose error raises through the whole turn), is
    recorded as ``CALL_CEILING``.

    Tool and model calls come from the active MLflow trace (one ``turn`` span per message
    step); called outside a trace they are empty. The calls that code made behind a tool come from
    the run's recorder (``helper_calls``), after waiting for those still under way.

    A hold-out case (``case.holdout``) copies the reader's hold-out variant
    (``holdout.template_key``) and records the held-out works and their approved tropes, read
    from the run database right after the copy, as ``CaseRecord.holdout``; a failure to read
    them is a failed copy. The record's ``reader`` stays the case's reader.

    Args:
        case: The case.
        template_users: Template user id per template key (a reader's key, or its variant's).
        shift_days: Days to move the copied reader's dates forward.
        today: The day reader state is judged on.
        catalog: The ids of the works the catalog held before the run, for ``Pick.held_before``; None
            leaves that unknown.
        open_conversation: Opens each turn's backend conversation
            (``chat.turn.run_turn``'s seam); called with one ``TurnRequest``. Defaults to
            ``open_eval_conversation``.
        stop: Says why the case must not go on, or None to go on.
        turn_timeout: Seconds one turn may run; None for no limit.

    Returns:
        The case record.
    """
    from agentic_librarian.chat import turn

    opener = open_conversation or open_eval_conversation
    reason = stop() if stop is not None else None
    if reason is not None:
        return CaseRecord(case_id=case.id, reader=case.reader, steps=tuple(not_run_steps(case, 0, reason)))
    key = template_key(case)
    truth: HoldoutTruth | None = None
    try:
        with _session() as session:
            user_id = clone_reader(session, template_users[key], shift_days=shift_days, label=case.id[:100])
            if case.holdout:
                truth = read_holdout_truth(session, case.reader)
    except Exception as error:  # noqa: BLE001 - recorded on the case, the suite goes on
        if isinstance(error, KeyError):
            error = LookupError(f"no template user for reader {key!r}")
        # The message can quote reader data: full text to the module log (the run's log file
        # during `run`), the case id and the error's type to the terminal.
        logger.warning("case %s: could not copy the reader: %s", case.id, error, exc_info=True)
        terminal.case_clone_failed(case.id, error)
        return CaseRecord(case_id=case.id, reader=case.reader, steps=(_errored_step(case, _describe(error)),))

    tropes = _profile_tropes(user_id)
    steps: list[StepRecord] = []
    message_steps: list[int] = []
    for index, step in enumerate(case.steps):
        reason = stop() if stop is not None else None
        if reason is not None:
            steps.extend(not_run_steps(case, index, reason))
            break
        started = time.perf_counter()
        # On the trace's clock, so a run's first turn can be told from the rest (evals.timing).
        fields: dict[str, Any] = {"started_ns": time.time_ns()}
        try:
            with _session() as session:
                fields["state_before"] = reader_state(session, user_id, today=today)
            if step.say is not None:
                message_steps.append(len(steps))
                with _turn_span(index + 1, step.say):
                    plan = eval_plan(turn.plan_turn(user_id))
                    # Set before the send: a turn that fails still ran, and is charged.
                    fields["turn_id"] = str(plan.turn_id)
                    fields["today"] = plan.today.isoformat()
                    _tag_trace({"case_id": case.id, "conversation_id": str(plan.ctx.conversation_id)})
                    result = asyncio.run(
                        _bounded(turn.run_turn(plan, step.say, user_id, open_conversation=opener), turn_timeout)
                    )
                fields["reply"] = result.reply
                with _session() as session:
                    picks = picks_for_turn(session, user_id, result.turn_id)
                if catalog is not None:
                    picks = tuple(replace(pick, held_before=pick.work_id in catalog) for pick in picks)
                fields["picks"] = picks
            else:
                target = steps[case.press_target(index) - 1].picks
                if step.pick > len(target):
                    fields["applicable"] = False
                else:
                    _press(step, target[step.pick - 1], user_id)
            with _session() as session:
                fields["state_after"] = reader_state(session, user_id, today=today)
        except Exception as error:  # noqa: BLE001 - recorded on the step, the case ends here
            logger.warning("case %s step %d failed: %s", case.id, index + 1, error, exc_info=True)
            terminal.case_step_failed(case.id, index + 1, error)
            fields.update(error=_describe(error), error_kind=_error_kind(step, error), reply=None, picks=())
            fields.setdefault("state_after", fields.get("state_before", EMPTY_STATE))
        steps.append(_step_record(case, index, seconds=time.perf_counter() - started, **fields))
        if steps[-1].error is not None:
            break

    steps = _with_refused_books(case.id, _with_helpers(_with_calls(case.id, steps, message_steps)))
    return CaseRecord(
        case_id=case.id, reader=case.reader, steps=tuple(_with_kinds(steps)), holdout=truth, profile_tropes=tropes
    )


def _with_helpers(steps: list[StepRecord]) -> list[StepRecord]:
    """Give every step the questions that code asked behind its tools, those of a turn that failed too: they are billed."""
    noted = helper_calls.recorder()
    if noted is None:
        return steps
    return [helper_calls.with_helper_calls(s, noted.take(s.turn_id)) if s.turn_id is not None else s for s in steps]


def _with_refused_books(case_id: str, steps: list[StepRecord]) -> list[StepRecord]:
    """Give every refusal the catalog's title and authors; without them it is judged by what the model wrote."""
    if not any(step.refusals for step in steps):
        return steps
    try:
        with _session() as session:
            return [replace(s, refusals=with_refused_books(session, s.refusals)) if s.refusals else s for s in steps]
    except Exception:  # noqa: BLE001 - the case was paid for, and its record holds without them
        logger.warning("case %s: could not read the refused books", case_id, exc_info=True)
        return steps


def _with_kinds(steps: list[StepRecord]) -> list[StepRecord]:
    """Give every errored step its kind; the calls the trace held decide what the error could not."""
    return [replace(s, error_kind=error_kind_of(s)) if s.error is not None else s for s in steps]


def _with_calls(case_id: str, steps: list[StepRecord], message_steps: list[int]) -> list[StepRecord]:
    """Fill each message step's tool and model calls from the trace's turn spans, in order."""
    try:
        turns = _calls_by_turn()
    except Exception as error:  # noqa: BLE001 - calls unknown, said on every message step
        turns, reason = None, f"could not read the trace: {_describe(error)}"
    else:
        reason = None
        if turns is not None and len(turns) != len(message_steps):
            reason = f"the trace has {len(turns)} turn spans for {len(message_steps)} message steps"
            turns = None
    if reason is not None:
        logger.warning("case %s: %s", case_id, reason)
        # Unknown calls must not read as "no calls" (tools_none would pass vacuously): every
        # message step gets an error, and the scorers skip errored steps.
        return [
            replace(s, error=s.error or f"trace unreadable: {reason}", error_kind=TRACE_UNREADABLE)
            if i in message_steps
            else s
            for i, s in enumerate(steps)
        ]
    if turns is None:
        return steps
    for position, (tools, models, agents) in zip(message_steps, turns, strict=True):
        steps[position] = replace(
            steps[position],
            tool_calls=tuple(tools),
            model_calls=tuple(models),
            agent_runs=tuple(agents),
            refusals=refusals_from_calls(tools),
        )
    return steps
