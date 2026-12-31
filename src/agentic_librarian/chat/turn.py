"""One chat turn, driven the same way by the web chat (chat/stream.py) and the eval runner.

`plan_turn` does the synchronous setup the endpoint does before the stream starts; `run_turn`
runs the turn on the event loop: the mesh call, the transcript writes, and the turn's book
rows. Keeping both here means the eval runner cannot drift from what a reader gets (GH #193).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from uuid import UUID, uuid4

from agentic_librarian.agents import switches
from agentic_librarian.chat import transcript
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError, Opener, Route, TurnRequest
from agentic_librarian.chat.brief import Brief
from agentic_librarian.chat.reply_text import without_links
from agentic_librarian.chat.thread_note import build_note, compose_agent_message
from agentic_librarian.core.turn_context import as_turn, get_today
from agentic_librarian.core.user_context import as_user
from agentic_librarian.ideas.turn_state import TurnState

logger = logging.getLogger(__name__)

# The failures, as the turn starts, that a turn with a fallback route is answered on that route for (GH #190 slice 7,
# S2): the key itself failed (the owner's decision 1 of 2026-12-16 and appendix J), a rate limit the client's one retry
# did not clear (appendix C), or the route could not start and sent nothing. A busy or failing provider is not among
# them (appendix C: stop with a message).
FALLBACK_KINDS = frozenset(
    {"key_invalid", "key_no_permission", "no_credit", "spend_limit", "rate_limited", "unavailable"}
)
# What the notice event says: only that the standard model is answering this turn.
NOTICE = "notice"
NOTICE_STANDARD_MODEL = "standard_model"


@dataclass(frozen=True)
class TurnPlan:
    """What a turn needs before it runs: its conversation, the app note, its id, its route and its date.

    With CHAT_AGENT_BRIEF (GH #182) or CHAT_IDEAS (GH #347) on, also the books the app note is made of:
    the brief and the search for books tell the helpers of them."""

    ctx: transcript.TurnContext
    note: str
    turn_id: UUID
    route: Route = GEMINI_APP_ROUTE
    offered: tuple[dict, ...] = ()
    today: date = field(default_factory=get_today)
    # GH #190 slice 7: what a web turn may fall back to, and why an allow-listed account got the default route
    # (`chat.routing.RouteChoice`). Both None for every other turn, and for every eval turn.
    fallback: Route | None = None
    unavailable: str | None = None


@dataclass(frozen=True)
class TurnResult:
    """A finished turn: the reply, the book rows it presented, and the ids it ran under.

    `brief` is what code told the helpers from and added to the Critic's searches (chat/brief.py),
    for the eval: a trace holds each request as the helper got it, but a search only as the model
    typed it. None with CHAT_AGENT_BRIEF off."""

    reply: str
    items: list[dict]
    conversation_id: UUID
    turn_id: UUID
    brief: Brief | None = None
    # GH #190 slice 7: the kind of the failure the reply fell back for, when it was answered on the plan's fallback.
    fallback_reason: str | None = None
    # GH #190 slice 7 (S4): who answered, when it was not a plain Gemini turn; stored with the reply and streamed.
    answered_by: transcript.AnsweredBy | None = None


def _thread_note(conversation_id: UUID, today: date) -> tuple[str, tuple[dict, ...]]:
    """The app note for this turn and, with CHAT_AGENT_BRIEF or CHAT_IDEAS on, the books it is made of. Failing
    open: the note then gives the date and says that the books are missing. Losing sight of taps and
    earlier work ids for one turn is better than refusing the turn."""
    try:
        if switches.agent_brief_on() or switches.ideas_on():
            items = transcript.thread_items(conversation_id)
            return build_note(items, today), tuple(items)
        return transcript.thread_note(conversation_id, today), ()
    except Exception:  # noqa: BLE001 - the budgets.chat_turn_allowed precedent
        logger.warning("could not read the app note's books; sending the turn without them", exc_info=True)
        return build_note(None, today), ()


def plan_turn(
    user_id: UUID,
    *,
    continue_conversation: UUID | None = None,
    today: date | None = None,
    route: Route = GEMINI_APP_ROUTE,
    fallback: Route | None = None,
    unavailable: str | None = None,
) -> TurnPlan:
    """Pick the conversation this turn goes into and build this turn's app note.

    Args:
        user_id: The reader whose turn this is.
        continue_conversation: The conversation the client is showing, when it is showing one
            (GH #264: after Continue, or an active thread). Omitted, the turn goes into the
            reader's active conversation, or a new one when the most recent is dormant or
            expired; that is what the eval runner, which passes only `user_id`, relies on.
            The transcript decides whether the named conversation may still take the turn
            (`transcript.continue_conversation`); when it may not, the plan's
            `ctx.started_new` is True.
        today: The reader's own date, when the client told enough to know it; the server's when
            None. The agents are told it, and the history tools take it for today.
        route: The route the turn runs on. The web endpoint passes what its routing chose
            (`chat.routing.web_route`); everyone else, the eval included, gets the default.
        fallback: The route a turn that fails as it starts may be answered on, or None.
        unavailable: Why an allow-listed account got the default route, or None.

    Returns:
        The plan for one turn, with a fresh turn id.
    """
    today = today or get_today()
    with as_user(user_id):
        if continue_conversation is None:
            ctx = transcript.get_or_create_active_conversation()
        else:
            ctx = transcript.continue_conversation(continue_conversation)
        note, offered = _thread_note(ctx.conversation_id, today)
    # One id per turn (GH #163): the pitches the Librarian makes in this turn and the stored
    # assistant message both carry it, which is what ties book rows to a reply.
    return TurnPlan(
        ctx=ctx,
        note=note,
        turn_id=uuid4(),
        route=route,
        offered=offered,
        today=today,
        fallback=fallback,
        unavailable=unavailable,
    )


def _may_fall_back(plan: TurnPlan, error: ChatBackendError) -> bool:
    """Whether the failed open or send may be answered on the plan's fallback route: only before any tool ran (the line
    the design draws: a tool may already have written), only for `FALLBACK_KINDS`, and only when the plan has one."""
    return plan.fallback is not None and not error.tools_ran and error.kind in FALLBACK_KINDS


class _OnceLibrarian:
    """Passes events through and drops a repeated agent event: after a fallback the second backend names the Librarian
    again, which the reader's screen has already been told."""

    def __init__(self, on_event: Callable[[str, str], None]) -> None:
        self._on_event = on_event
        self._agents: set[str] = set()

    def __call__(self, kind: str, detail: str) -> None:
        if kind == "agent":
            if detail in self._agents:
                return
            self._agents.add(detail)
        self._on_event(kind, detail)


# The vendor a route's provider bills as (the usage rows' word): the chat provider `claude` is Anthropic's.
_VENDORS = {"claude": "anthropic", "gemini": "gemini"}


def _gemini_librarian_model() -> str:
    """The model Gemini's Librarian is built on (`services.model_for`), imported only for a turn that needs saying."""
    from agentic_librarian.agents.services import model_for  # noqa: PLC0415 - not on a plain turn's path

    return model_for("librarian")


def answered_by(plan: TurnPlan, fallback_reason: str | None) -> transcript.AnsweredBy | None:
    """Who answered the turn, when it was not a plain Gemini turn (GH #190 slice 7, S4; ADR-146); None when it was.

    Args:
        plan: The turn's plan.
        fallback_reason: The kind the turn fell back to its fallback route for, or None.

    Returns:
        On a fallback: the fallback route's provider and model, and the kind. On a non-Gemini route: its provider (as
        the vendor it bills as), its Librarian's model and whose key paid. For an allow-listed account answered on
        Gemini because Claude was not set up: Gemini, and the reason. Otherwise None.
    """
    if fallback_reason is not None and plan.fallback is not None:
        route = plan.fallback
        return transcript.AnsweredBy(
            _VENDORS.get(route.provider, route.provider), _gemini_librarian_model(), route.key_source, fallback_reason
        )
    if plan.route != GEMINI_APP_ROUTE:
        model = dict(plan.route.models).get("librarian", "")
        return transcript.AnsweredBy(
            _VENDORS.get(plan.route.provider, plan.route.provider), model, plan.route.key_source
        )
    if plan.unavailable is not None:
        return transcript.AnsweredBy("gemini", _gemini_librarian_model(), plan.route.key_source, plan.unavailable)
    return None


def _search_state(plan: TurnPlan, on_event: Callable[[str, str], None] | None) -> TurnState | None:
    """What `find_books` keeps in this turn; None with CHAT_IDEAS off.

    The search runs in worker threads, and `on_event` belongs to the event loop (it fills an asyncio queue), so
    the steps are handed over to the loop."""
    if not switches.ideas_on():
        return None
    state = TurnState(offered=plan.offered, provider=plan.route.provider)
    if on_event is not None:
        loop = asyncio.get_running_loop()
        state.tell = lambda step: loop.call_soon_threadsafe(on_event, "tool", step)
    return state


async def run_turn(
    plan: TurnPlan,
    message: str,
    user_id: UUID,
    *,
    open_conversation: Opener,
    on_event: Callable[[str, str], None] | None = None,
) -> TurnResult:
    """Run one turn: send it to the mesh, store both messages, collect the turn's book rows.

    `user_id` re-establishes identity inside the turn: on the web this runs on the event loop
    after the endpoint returns, where the auth dependency's ContextVar is no longer active, so
    the mesh tools, usage metering and transcript writes would otherwise see no user (the
    Lift 1 _with_user lesson). The conversation and turn ids are set in the same frame for the
    same reason: this is the only frame whose context the mesh run, and so every tool, inherits.

    Args:
        plan: The turn's conversation, app note and turn id, from `plan_turn`.
        message: The reader's own text. It is what gets stored; the app note is prefixed
            only to what the agent receives (GH #163), so the stored message, the length
            check and the chat-turn count never see the note. (Seeding the note as a history
            event instead would put two user events in a row.)
        user_id: The reader whose turn this is.
        open_conversation: Opens the backend conversation for this turn; called with one
            `TurnRequest` and returns a `ChatConversation`. A backend's `open` is one.
        on_event: Receives the mesh's live activity as `(kind, detail)`.

    Returns:
        The reply and the book rows the turn presented, and its brief if it kept one. A failure
        collecting the rows runs after the reply is stored and costs only the rows (a reload shows
        them).

    Raises:
        Exception: Whatever opening, sending or storing raised. Nothing is stored when the
            send fails.
    """
    conv = None
    brief = Brief(offered=plan.offered) if switches.agent_brief_on() else None
    # Only a turn that may fall back has its events filtered; every other turn's go through as they always have.
    events = _OnceLibrarian(on_event) if on_event is not None and plan.fallback is not None else on_event
    fallback_reason: str | None = None
    try:
        search_state = _search_state(plan, on_event)
        with (
            as_user(user_id),
            as_turn(
                plan.ctx.conversation_id,
                plan.turn_id,
                reader_message=message,
                brief=brief,
                today=plan.today,
                search_state=search_state,
            ),
        ):
            # Opened here, not by the caller, so the open runs inside the event loop, not the
            # sync endpoint frame.
            # session_id = conversation_id.hex so usage rows (keyed off the ADK session uuid)
            # FK to the transcript row.
            request = TurnRequest(
                user_id=str(user_id),
                session_id=plan.ctx.conversation_id.hex,
                history=plan.ctx.history,
                on_event=events,
                route=plan.route,
            )
            agent_message = compose_agent_message(plan.note, message)
            try:
                conv = await open_conversation(request)
                sent = await conv.asend(agent_message)
            except ChatBackendError as error:
                if not _may_fall_back(plan, error):
                    raise
                fallback_reason = error.kind
            if fallback_reason is not None:
                # GH #190 slice 7, S2: no tool ran, so nothing was written; the turn is answered on the fallback route,
                # and the reader is told, before the reply, that the standard model is answering.
                if conv is not None:
                    conv.close()
                    conv = None
                logger.warning("chat turn answered on its fallback route (%s)", fallback_reason)
                if events is not None:
                    events(NOTICE, NOTICE_STANDARD_MODEL)
                if search_state is not None:
                    search_state.provider = plan.fallback.provider
                conv = await open_conversation(replace(request, route=plan.fallback))
                sent = await conv.asend(agent_message)
            reply = without_links(sent)
            # INF-030: persist off the event loop (sync INSERT). to_thread copies the
            # context, so append_message's get_required_user_id still resolves this user.
            await asyncio.to_thread(transcript.append_message, plan.ctx.conversation_id, "user", message)
            who = answered_by(plan, fallback_reason)
            # Passed only for a turn that says who answered, so a plain turn's call is what it was.
            stored_who = {} if who is None else {"answered_by": who}
            await asyncio.to_thread(
                transcript.append_message,
                plan.ctx.conversation_id,
                "assistant",
                reply,
                turn_id=plan.turn_id,
                **stored_who,
            )
            items: list[dict] = []
            try:
                items = await asyncio.to_thread(transcript.turn_recommendations, plan.turn_id)
            except Exception:  # noqa: BLE001 - the reply is stored; rows reappear on reload
                logger.warning("could not collect the turn's recommendations", exc_info=True)
        return TurnResult(
            reply=reply,
            items=items,
            conversation_id=plan.ctx.conversation_id,
            turn_id=plan.turn_id,
            brief=brief,
            fallback_reason=fallback_reason,
            answered_by=who,
        )
    finally:
        if conv is not None:
            conv.close()
