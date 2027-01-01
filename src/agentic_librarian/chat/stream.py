"""SSE turn loop (Lift 2). Bridges a backend conversation's on_event callback and its
single final reply into an ordered text/event-stream. The turn itself (the mesh call and the
transcript writes) is chat/turn.py's `run_turn`, shared with the eval runner (GH #193).

Every stream opens with a `conversation` event naming the conversation that took the message
(GH #264). Beta scope: agent-activity streams live; on success the reply is one `text` event, then
a `recommendations` event when the Librarian presented books (GH #163), then `done`; on
failure a single `error` event ends the stream (never a false `done`). On a turn of an account on the Claude
allow-list the error carries its kind, and before any tool ran the offer of the standard model (ADR-148); such a turn
also writes one `chat_route` line (core/search_log.py).
Token-level streaming is future work (the mesh runs in ADK's default non-streaming mode)."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from uuid import UUID

from agentic_librarian.chat import routing, turn
from agentic_librarian.chat.backend import ChatBackendError
from agentic_librarian.chat.turn import TurnPlan, TurnResult
from agentic_librarian.core import search_log

logger = logging.getLogger(__name__)

_DONE = object()  # sentinel marking the end of the live activity stream
_FAILED = "The Librarian hit a problem. Please try again."
# The one value of an error event's `offer`: the client may offer to answer this message with the standard model.
OFFER_STANDARD_MODEL = "standard_model"


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


async def sse_turn(
    plan: TurnPlan,
    message: str,
    user_id: UUID,
    *,
    open_conversation: Callable[..., Awaitable],
    prior_messages: list[dict] | None = None,
    hold: routing.TurnHold | None = None,
) -> AsyncGenerator[str, None]:
    """Run one turn (`turn.run_turn`) as an SSE stream.

    First a `conversation` event; activity events stream live as the mesh works; then on success a `text` event, a
    `recommendations` event when the turn presented books, and `done`, or on failure a
    single `error` event (never a false `done`).

    Args:
        plan: The turn's conversation, app note and turn id, from `turn.plan_turn`.
        message: The reader's own text.
        user_id: The reader whose turn this is; `run_turn` re-establishes it inside the turn.
        open_conversation: Opens the mesh conversation (see `turn.run_turn`).
        prior_messages: For a turn moved into the reader's newest conversation
            (`plan.ctx.moved`), that thread as the client shows it, before this turn. Sent in the
            opening event so the client can show it without a second request, which could race
            the turn's own writes and show this exchange twice.
        hold: For a turn on a reader's own key (GH #192), its count under the reader's cap: the place is taken here,
            once the stream runs (a response whose body never starts takes none), before the turn starts; at the cap
            the turn stops as `daily_cap`. When the stream ends, however it ends, a turn that sent no request gives
            its place back (`routing.give_back`).

    Yields:
        SSE frames.
    """
    queue: asyncio.Queue = asyncio.Queue()  # carries live activity events only

    def on_event(kind: str, detail: str) -> None:
        queue.put_nowait(_sse("activity", {"kind": kind, "detail": detail}))

    async def drive() -> TurnResult:
        """Run the turn; return its result (or raise)."""
        extra = {} if hold is None else {"on_send": hold.note_sent}
        try:
            return await turn.run_turn(
                plan, message, user_id, open_conversation=open_conversation, on_event=on_event, **extra
            )
        finally:
            queue.put_nowait(_DONE)

    why = turn.route_why(plan)
    # What the turn's `chat_route` line says happened: set once the turn's end is known; None means the reader left.
    outcome: tuple[str, str | None, bool | None] | None = None
    # Every other turn starts at once, as always; a turn on a reader's own key once its place is taken.
    task = asyncio.create_task(drive()) if hold is None else None
    placing: asyncio.Future | None = None
    try:
        # GH #264: first, which conversation took the message. The client needs it to keep
        # continuing the thread it shows, to show the new thread when a Continue arrived too
        # late and the server started one (`started_new`), and to show the thread the turn was
        # moved into (`moved`, with its `messages`).
        opening = {"id": str(plan.ctx.conversation_id), "started_new": plan.ctx.started_new, "moved": plan.ctx.moved}
        if prior_messages is not None:
            opening["messages"] = prior_messages
        yield _sse("conversation", opening)
        if hold is not None:
            placing = asyncio.ensure_future(asyncio.to_thread(routing.take_place, hold))
            stopped = await asyncio.shield(placing)
            if stopped is not None:
                reason, kind = stopped
                plan = dataclasses.replace(plan, route=routing.READER_STOP_ROUTE, unavailable=reason, stop_kind=kind)
                why = turn.route_why(plan)
            task = asyncio.create_task(drive())
        # Stream live activity until the driver signals it has finished.
        while True:
            item = await queue.get()
            if item is _DONE:
                break
            yield item
        # The turn is finished: surface the reply, or a single error event — never a false done.
        try:
            result = await task
        except Exception as error:  # noqa: BLE001 - one bad turn ends the stream cleanly, not crash it
            logger.warning("chat turn failed", exc_info=True)
            failed = {"detail": _FAILED}
            # GH #190: on a turn of an allow-listed account a typed failure says its kind, and before any tool ran it
            # offers the standard model (ADR-148); a Gemini turn's event is what it has always been.
            if turn.typed_failures(plan) and isinstance(error, ChatBackendError):
                failed["kind"] = error.kind
                if turn.offers_standard_model(error):
                    failed["offer"] = OFFER_STANDARD_MODEL
                # GH #192: whose key it was, when it was the reader's own (slice 5 words the block by it).
                if turn.reader_key(plan):
                    failed["key_source"] = "reader"
            outcome = _stopped(plan, error)
            yield _sse("error", failed)
            return
        outcome = ("answered", None, None)
        yield _sse("text", {"text": result.reply})
        if result.answered_by is not None:
            # GH #190 slice 7 (S4): who answered, in the one shape a stored reply gives (transcript.AnsweredBy); only
            # for a turn that was not a plain Gemini turn, so every other stream is as it was.
            yield _sse("answered_by", result.answered_by.as_dict())
        if result.items:
            yield _sse("recommendations", {"items": result.items})
        yield _sse("done", {})
    finally:
        # If the consumer went away (client disconnect -> GeneratorExit) while the turn
        # was still in flight, cancel the mesh instead of leaking a running task that
        # keeps burning tokens. No-op on the normal/error paths (task already done).
        left = task is None or not task.done()
        if task is not None and left:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if hold is not None:
            # GH #192: the clean-up runs on a task of its own, which a cancellation of this stream (however often it is
            # repeated) cannot stop: a place still being taken is waited for, then a turn that sent nothing gives it
            # back, and one that sent a request keeps it (it counts once).
            cleanup = asyncio.ensure_future(_give_back(placing, hold))
            _CLEANUPS.add(cleanup)
            cleanup.add_done_callback(_CLEANUPS.discard)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(cleanup)
        if why is not None:
            # A turn that finished while the stream was paused at a frame, before the reader went away, is logged as it
            # ended: `left` means only that the turn itself did not end.
            if outcome is None and not left and task is not None and not task.cancelled():
                error = task.exception()
                outcome = ("answered", None, None) if error is None else _stopped(plan, error)
            _log_route(plan, why, outcome)


# The give-back tasks still running: kept here so the event loop does not drop one before it ends.
_CLEANUPS: set[asyncio.Future] = set()


async def _give_back(placing: asyncio.Future | None, hold: routing.TurnHold) -> None:
    """Wait for a place still being taken, then give it back if the turn sent nothing (`routing.give_back`)."""
    if placing is not None:
        with contextlib.suppress(BaseException):  # its outcome is on `hold.placed`; a failure placed nothing
            await placing
    with contextlib.suppress(Exception):
        await asyncio.to_thread(routing.give_back, hold)


def _stopped(plan: TurnPlan, error: BaseException) -> tuple[str, str | None, bool | None]:
    """The `chat_route` outcome of a turn that raised: its kind (`untyped` without one) and whether the stream offers
    the standard model for it."""
    typed = isinstance(error, ChatBackendError)
    offered = typed and turn.typed_failures(plan) and turn.offers_standard_model(error)
    return ("stopped", error.kind if typed else "untyped", offered)


def _log_route(plan: TurnPlan, why: str, outcome: tuple[str, str | None, bool | None] | None) -> None:
    """The turn's one `chat_route` line: which vendor was asked, why, and how the turn ended."""
    provider = "none" if plan.unavailable is not None else routing.vendor_of(plan.route.provider)
    if outcome is None:
        search_log.log_chat_route(provider=provider, why=why, outcome="left")
        return
    name, kind, offered = outcome
    search_log.log_chat_route(provider=provider, why=why, outcome=name, kind=kind, offered=offered)
