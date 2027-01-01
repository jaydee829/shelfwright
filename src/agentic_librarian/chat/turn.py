"""One chat turn, driven the same way by the web chat (chat/stream.py) and the eval runner.

`plan_turn` does the synchronous setup the endpoint does before the stream starts; `run_turn`
runs the turn on the event loop: the mesh call, the transcript writes, and the turn's book
rows. Keeping both here means the eval runner cannot drift from what a reader gets (GH #193).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID, uuid4

from agentic_librarian.agents import switches
from agentic_librarian.chat import routing, transcript
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, ChatBackendError, Opener, Route, TurnRequest
from agentic_librarian.chat.brief import Brief
from agentic_librarian.chat.reply_text import without_links
from agentic_librarian.chat.thread_note import build_note, compose_agent_message
from agentic_librarian.core.turn_context import as_turn, get_today
from agentic_librarian.core.user_context import as_user
from agentic_librarian.ideas.turn_state import TurnState

logger = logging.getLogger(__name__)

# The failures before any tool after which the web chat offers the reader the standard model (GH #190, ADR-148): the
# turn stops and asks; no other model answers until the reader presses the button. Nothing was written yet, and
# the standard route shares neither the failed route's key, quota nor provider, so it can answer each of them. A
# refusal by the route's own model is left out: offering it elsewhere would route around the refusal.
OFFER_KINDS = frozenset(
    {
        "key_invalid",
        "key_no_permission",
        "no_credit",
        "spend_limit",
        "rate_limited",
        "provider_busy",
        "provider_error",
        "unavailable",
        "call_ceiling",
        # A reader's own key at its daily cap or Shelfwright's bound of 200 (GH #192, ADR-151): stopped at routing.
        "daily_cap",
        # While the feature is on, the reader's key row could not be read (GH #192): stopped at routing.
        "key_unread",
    }
)
# What a stored reply of a chosen standard turn says for a reason the client sent that is not one of `OFFER_KINDS`:
# the stored column never holds the client's own text.
UNKNOWN_REASON = "unknown"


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
    # GH #190 (ADR-148), web turns of an allow-listed account only; None for every other turn and every eval turn.
    # `unavailable`: why its allow-listed route could not be used (`chat.routing.Unavailable`); the turn stops before anything
    # is opened. `chosen_standard`: the reader pressed "Answer with the standard model" after a turn stopped with this
    # kind (`chosen_reason`); the turn runs on Gemini's route.
    unavailable: str | None = None
    chosen_standard: str | None = None
    # GH #192 (ADR-151): the kind a turn stopped at routing raises (`unavailable` when None), for a reader's own key
    # the marked key's stored kind or `daily_cap`.
    stop_kind: str | None = None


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
    unavailable: str | None = None,
    chosen_standard: str | None = None,
    stop_kind: str | None = None,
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
        unavailable: Why an allow-listed account's route could not be used, or None. Set, the turn stops.
        chosen_standard: The kind an allow-listed reader chose the standard model after (`chosen_reason`), or None.
        stop_kind: The kind a turn stopped at routing raises; None is `unavailable`.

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
        unavailable=unavailable,
        chosen_standard=chosen_standard,
        stop_kind=stop_kind,
    )


def chosen_reason(raw: object) -> str:
    """The reason a chosen standard turn is stored with: the kind the client sent when it is one of `OFFER_KINDS`, else
    `UNKNOWN_REASON`. Only an offered kind can lead to the button; anything else is not a reason the server gave."""
    return raw if isinstance(raw, str) and raw in OFFER_KINDS else UNKNOWN_REASON


def offers_standard_model(error: BaseException) -> bool:
    """Whether the web chat offers the standard model after this failure: a typed failure before any tool ran, of a
    kind in `OFFER_KINDS`. The caller decides whether the turn's route may offer at all (`typed_failures`)."""
    return isinstance(error, ChatBackendError) and not error.tools_ran and error.kind in OFFER_KINDS


def typed_failures(plan: TurnPlan) -> bool:
    """Whether a failure of this turn tells the client its kind: a turn that did not start on Gemini's route, or whose
    allow-listed route was not available. A Gemini turn's failure is what it has always been."""
    return plan.route != GEMINI_APP_ROUTE or plan.unavailable is not None


def reader_key(plan: TurnPlan) -> bool:
    """Whether the turn is on the reader's own key (GH #192), running or stopped at routing."""
    return plan.route.key_source == "reader"


def route_why(plan: TurnPlan) -> str | None:
    """Why the turn has its route, for the `chat_route` line; None for a turn that writes none (a plain Gemini turn)."""
    if reader_key(plan):
        return "own_key" if plan.unavailable is None else f"own_key:{plan.unavailable}"
    if plan.unavailable is not None:
        return f"unavailable:{plan.unavailable}"
    if plan.chosen_standard is not None:
        return "chosen_standard"
    if plan.route != GEMINI_APP_ROUTE:
        return "allow_listed"
    return None


def answered_by(plan: TurnPlan) -> transcript.AnsweredBy | None:
    """Who answered the turn, when it was not a plain Gemini turn (GH #190; ADR-146, ADR-148); None when it was.

    Args:
        plan: The turn's plan.

    Returns:
        For a turn the reader chose the standard model for: Gemini, its Librarian model, whose key paid, and the kind
        that led to it. On a non-Gemini route: its vendor, its Librarian's model (`routing.librarian_model_of`) and whose
        key paid. Otherwise None.
    """
    if plan.chosen_standard is not None:
        return transcript.AnsweredBy(
            "gemini", routing.librarian_model_of(GEMINI_APP_ROUTE), plan.route.key_source, plan.chosen_standard
        )
    if plan.route != GEMINI_APP_ROUTE:
        route = plan.route
        return transcript.AnsweredBy(
            routing.vendor_of(route.provider), routing.librarian_model_of(route), route.key_source
        )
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
    on_send: Callable[[], None] | None = None,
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
        on_send: Handed to the backend (`TurnRequest.on_send`): told right before the first request to the vendor.

    Returns:
        The reply and the book rows the turn presented, and its brief if it kept one. A failure
        collecting the rows runs after the reply is stored and costs only the rows (a reload shows
        them).

    Raises:
        Exception: Whatever opening, sending or storing raised. Nothing is stored when the
            send fails. `ChatBackendError("unavailable")` before anything is opened when the plan's allow-listed route
            was not available (`plan.unavailable`).
    """
    if plan.unavailable is not None:
        # ADR-148: an allow-listed account is never answered by another model without asking; the stream offers it.
        raise ChatBackendError(
            plan.stop_kind or "unavailable",  # type: ignore[arg-type] - routing sets only kinds of ERROR_KINDS
            "the turn's route is not available for this turn",
            tools_ran=False,
        )
    conv = None
    brief = Brief(offered=plan.offered) if switches.agent_brief_on() else None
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
                on_event=on_event,
                route=plan.route,
                **({} if on_send is None else {"on_send": on_send}),
            )
            agent_message = compose_agent_message(plan.note, message)
            conv = await open_conversation(request)
            sent = await conv.asend(agent_message)
            reply = without_links(sent)
            # INF-030: persist off the event loop (sync INSERT). to_thread copies the
            # context, so append_message's get_required_user_id still resolves this user.
            # GH #192: the reader message of a turn on the reader's own key says so, so the free daily limit can leave
            # it out; every other turn's call is what it was.
            reader_labels = {"key_source": "reader"} if reader_key(plan) else {}
            await asyncio.to_thread(
                transcript.append_message, plan.ctx.conversation_id, "user", message, **reader_labels
            )
            who = answered_by(plan)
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
            answered_by=who,
        )
    finally:
        if conv is not None:
            conv.close()
