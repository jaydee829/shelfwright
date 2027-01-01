"""The provider-neutral contract for one chat turn.

A chat backend turns a :class:`TurnRequest` into a :class:`ChatConversation` that answers
the reader's message. Every backend follows the same six rules, so the caller never needs
to know which provider is behind a turn:

1. Events: the backend reports progress through ``request.on_event`` in one vocabulary for
   every provider: ``("agent", "Librarian")`` first, then ``("tool", name)`` for each tool
   the Librarian calls, specialists included. A specialist's own tool calls are not
   reported, and there are no thinking events. The steps of ``find_books`` (``CHAT_IDEAS``, GH #347) are
   reported by the app itself, under the names of the helpers and tools they stand for.
2. Tools from one source: the tools a model may call come from one shared definition, not a
   per-provider copy, so a provider cannot drift from the others.
3. Usage: every model call is metered into the same usage rows, whichever provider made it.
4. Turn context: ``run_turn`` sets the reader, conversation, turn and date ContextVars before it
   opens the backend (the request carries no turn id, and the history tools take the turn's
   date for today), and the backend runs every tool,
   sub-agents' tools and parallel calls included, in a context that inherits them. Three of
   them are mutable: the turn's note of the cards it will move when its reply is stored
   (``core.turn_context.pending_moves``, GH #293) is a dict the tools write to and
   ``run_turn`` reads, and the books its searches found (``found_books``, GH #182) and the
   turn's brief (``current_brief``, rule 6) are what one agent's tools write to and another's
   read. With ``CHAT_IDEAS`` on, ``find_books`` keeps its limits for the turn there too (``search_state``, GH #347),
   and learns from ``turn_over`` that the reader has gone. So the tools must be handed those very
   objects (a context copied from the turn's, as ``asyncio.to_thread`` makes, shares them); a
   backend whose tools run in another process, or in a context built from scratch, must carry
   the writes back: a found book and a note in the brief before the next tool call, a move
   before the reply is stored. A backend holds no state shared between turns, so two
   readers' turns can run at once on one instance.
5. Errors: a provider failure surfaces as a :class:`ChatBackendError` with a kind from
   :data:`ERROR_KINDS` and a message that is safe to log.
6. The brief: a specialist gets ``brief.with_facts(name, request)`` in place of the text the
   Librarian wrote for it, inside the turn's context, and ``brief.note_answer(name, answer)`` is
   called with the Analyst's structured answer, as a mapping, before the Librarian gets it. The
   Librarian's own history keeps the text it wrote. With ``CHAT_AGENT_BRIEF`` off the first adds
   only today's date, for the Explorer, and the second does nothing; the rest of the brief comes
   with the tools (rule 2). The Librarian's own date is in the message ``asend`` is given (the
   app note): a backend puts no date into the fixed instructions, which are cached.

``run_turn`` can only close what ``open`` returned, so an adapter releases whatever it
acquired itself when ``open`` raises or is cancelled.

Stage 1 puts only the existing Gemini turn behind this contract. ADK is not wrapped: it
raises what it raises today, and nothing here changes that.

Only the standard library is imported, so the evaluation harness can refer to this module
without loading ADK or the agents.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

KeySource = Literal["app", "reader"]


@dataclass(frozen=True)
class Route:
    """Which provider answers a turn, whose API key pays for it, and, where the provider needs it, its models.

    A route never carries a key: whose key pays is named here, and the backend that is handed the route fetches it.

    Attributes:
        provider: Registered provider name, for example ``"gemini"``.
        key_source: ``"app"`` for the app's own key, ``"reader"`` for the reader's.
        models: ``(role, model id)`` pairs for a provider whose models the turn chooses (the web chat's Claude route,
            GH #190); empty where the provider reads its models from the environment (Gemini, the eval's Claude route).
    """

    provider: str
    key_source: KeySource
    models: tuple[tuple[str, str], ...] = ()

    def __repr__(self) -> str:
        # As before for a route without models, which every log line and test of the Gemini route reads.
        models = f", models={self.models!r}" if self.models else ""
        return f"Route(provider={self.provider!r}, key_source={self.key_source!r}{models})"


GEMINI_APP_ROUTE: Route = Route(provider="gemini", key_source="app")


@dataclass(frozen=True)
class TurnRequest:
    """Everything a backend needs to open one turn, and nothing it may keep afterwards.

    Attributes:
        user_id: The reader the turn belongs to.
        session_id: The conversation the turn belongs to.
        history: Prior messages of that conversation, oldest first; empty on a first turn.
            Reader text, so it is left out of ``repr`` and must stay out of logs.
        on_event: Progress callback taking an event name and its detail, or None.
        route: The provider and key source chosen for this turn.
        on_send: Called by a backend right before its first request to the vendor, or None. A turn on a reader's own
            key counts against the reader's cap from that moment (GH #192); a backend that never sends never calls it.
    """

    user_id: str
    session_id: str
    history: list[dict] = field(repr=False)
    on_event: Callable[[str, str], None] | None
    route: Route
    on_send: Callable[[], None] | None = field(default=None, repr=False)


@runtime_checkable
class ChatConversation(Protocol):
    """An open conversation that answers messages until it is closed."""

    async def asend(self, message: str) -> str:
        """Sends the reader's message and returns the reply text; one call per turn."""
        ...

    def close(self) -> None:
        """Releases whatever the conversation holds; calling it again is harmless."""
        ...


@runtime_checkable
class ChatBackend(Protocol):
    """A provider's way of opening a conversation for a turn."""

    name: str

    async def open(self, request: TurnRequest) -> ChatConversation:
        """Opens a conversation for the request."""
        ...


Opener = Callable[[TurnRequest], Awaitable[ChatConversation]]

ErrorKind = Literal[
    "key_invalid",
    "key_no_permission",
    "no_credit",
    "spend_limit",
    "rate_limited",
    "provider_busy",
    "provider_error",
    "refused",
    "call_ceiling",
    "unavailable",
    "daily_cap",
    "key_unread",
]

ERROR_KINDS: frozenset[str] = frozenset(
    {
        "key_invalid",
        "key_no_permission",
        "no_credit",
        "spend_limit",
        "rate_limited",
        "provider_busy",
        "provider_error",
        "refused",
        "call_ceiling",
        # The route could not start and sent nothing: its client refused to build, or `open` refused its settings
        # (GH #190 slice 7, S2).
        "unavailable",
        # A reader's own key at its daily cap or Shelfwright's bound (GH #192): the turn stopped at routing, nothing sent.
        "daily_cap",
        # While the feature is on, the reader's key row could not be read: nobody can tell whether a key is on (GH #192).
        "key_unread",
    }
)


class ChatBackendError(Exception):
    """A provider failure, classified, with a message that is safe to log.

    Adapters must raise this ``from None`` and never chain a provider exception: the
    request or client behind it can hold the reader's API key, and a chained traceback
    would carry it into logs.

    Attributes:
        kind: One of :data:`ERROR_KINDS`.
        tools_ran: Whether any tool had already run, so the caller knows if a retry could
            repeat a side effect.
        message: Text safe to log.
    """

    def __init__(self, kind: ErrorKind, message: str, *, tools_ran: bool) -> None:
        """Creates the error.

        Args:
            kind: One of :data:`ERROR_KINDS`.
            message: Text safe to log.
            tools_ran: Whether any tool had already run in the turn.

        Raises:
            ValueError: If ``kind`` is not in :data:`ERROR_KINDS`.
        """
        if kind not in ERROR_KINDS:
            raise ValueError(f"unknown error kind: {kind!r}")
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.tools_ran = tools_ran
        self.message = message

    def __repr__(self) -> str:
        return f"ChatBackendError(kind={self.kind!r}, tools_ran={self.tools_ran!r}, message={self.message!r})"


# Module and class are named, not imported, so loading this module never loads ADK or the
# agents; the evaluation harness relies on that.
# `claude` is opened only for a route `chat.routing.web_route` made (an allow-listed account, or a reader's own key
# switched on, GH #192) or the eval's opener.
_BACKENDS: dict[str, tuple[str, str]] = {
    "gemini": ("agentic_librarian.agents.gemini_chat", "GeminiChatBackend"),
    "claude": ("agentic_librarian.agents.claude_chat", "ClaudeWebChatBackend"),
}


def chat_backend_names() -> tuple[str, ...]:
    """Returns the names of the registered chat backends."""
    return tuple(_BACKENDS)


def get_chat_backend(provider: str) -> ChatBackend:
    """Creates a new backend for a provider, importing its module only now.

    A new instance per call keeps turns from sharing state.

    Args:
        provider: A registered provider name, for example ``"gemini"``.

    Returns:
        A fresh backend instance.

    Raises:
        ValueError: If no backend is registered under ``provider``.
    """
    try:
        module_name, class_name = _BACKENDS[provider]
    except KeyError:
        registered = ", ".join(_BACKENDS)
        raise ValueError(f"unknown chat provider {provider!r} (registered: {registered})") from None
    return getattr(importlib.import_module(module_name), class_name)()


async def open_backend(request: TurnRequest) -> ChatConversation:
    """Opens a conversation on the backend the request's route names.

    Args:
        request: The turn to open.

    Returns:
        The open conversation.

    Raises:
        ValueError: If the route's provider is not registered.
    """
    return await get_chat_backend(request.route.provider).open(request)
