"""The Claude chat backend: the same ADK mesh, every agent on Claude, for the eval only (GH #190 slice 3, ADR-139).

Nothing in the web app can select it. It is not in `chat.backend`'s registry, which is how the API opens a turn
(`api.main._open_conversation` calls `chat.backend.open_backend`, and `chat.turn.plan_turn` gives every turn
`GEMINI_APP_ROUTE`). The one way in is the eval's opener (`evals.runner.open_eval_conversation`) with the eval-only
setting `CHAT_PROVIDER=claude`, which only that module reads; the API process never imports it.

What a turn on it is:

- **One client per turn, of each kind.** At the start of `asend` an async client for ADK's `AnthropicLlm`
  (`claude_client.make_async_client`) and a sync one for the Explorer's helper call (`claude_helper.make_client`) are
  built with the key; when `asend` ends, by an answer, an error or a cancellation, both are closed. Nothing holds them
  between turns, and the backend object holds only the key and its settings, so two readers' turns never share a
  client. Within a turn every agent's model and every Explorer call use those two (an `httpx2` client may be used by
  concurrent requests).
- **The mesh as on Gemini**, built by `services.create_agent_mesh` with a model factory that wraps each agent's model
  id in `AnthropicLlm(client=...)`, and the Explorer as the function tool of `agents/claude_explorer.py`: ADK's Explorer
  agent searches with Google's built-in tool, which only Gemini runs. The models are the agents' own settings
  (`LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`) and `CLAUDE_EXPLORER_MODEL`; each must name a Claude model.
- **Usage**: every model call is a row with vendor `anthropic` and the route's key source, ADK's calls through the
  runner's plugin, the Explorer's through its meter. Input is every input token, cache reads and writes included (as
  ADK counts them, and as the spec asks); the cache counts on their own need columns the table does not have yet.
- **Errors**: a failed Claude request leaves the client as `ClaudeCallError` (no link to the SDK's error); here it
  becomes `ChatBackendError` with the same kind and whether a tool had been called, raised outside the handler so it
  links to nothing. The reader sees what any failed turn shows (`chat.stream`: one fixed sentence); no provider message
  reaches them. Anything else is raised as it came, as the Gemini backend does (the eval's call ceiling reads it).

Not yet: thinking (the reply would carry thinking text, `runtime.LibrarianConversation.asend`), prompt caching, the
ideas search (`CHAT_IDEAS`, refused here: its helpers ask Gemini) and the reader's own key (#192).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentic_librarian.agents import (
    claude_client,
    claude_helper,
    genre_list,
    metering,
    runtime,
    services,
    style_tags,
    switches,
)
from agentic_librarian.agents.claude_client import ClaudeCallError
from agentic_librarian.agents.claude_explorer import make_explorer_tool
from agentic_librarian.agents.claude_helper import ClaudeHelper, ClaudeUsage
from agentic_librarian.chat.backend import ChatBackendError, Route, TurnRequest
from agentic_librarian.core.usage import record_llm_call

if TYPE_CHECKING:
    import anthropic
    import httpx2
    from google.adk.runners import Runner

PROVIDER = "claude"
CLAUDE_APP_ROUTE: Route = Route(provider=PROVIDER, key_source="app")
# Server configuration: the key Shelfwright's own Claude turns pay with. Not an `ANTHROPIC_*` name, which the SDK
# and other tools read by themselves; read here, when a turn opens, and nowhere else.
KEY_SETTING = "CLAUDE_CHAT_API_KEY"
EXPLORER_MODEL_SETTING = "CLAUDE_EXPLORER_MODEL"
VENDOR = claude_helper.VENDOR

CALL_SECONDS = 60.0
EXPLORER_SECONDS = 45.0

# Two HTTP clients on the transports tests choose: the async one for ADK, the sync one for the helper.
HttpClients = Callable[[], tuple["httpx2.AsyncClient", "httpx2.Client"]]


@dataclass(frozen=True)
class TurnClients:
    """The two clients of one turn. Never kept past it.

    Attributes:
        adk: The async client every agent's `AnthropicLlm` holds.
        helper: The sync client the Explorer's helper calls use.
    """

    adk: anthropic.AsyncAnthropic
    helper: anthropic.Anthropic


@contextlib.asynccontextmanager
async def turn_clients(
    api_key: str, *, call_seconds: float = CALL_SECONDS, http_clients: HttpClients | None = None
) -> AsyncIterator[TurnClients]:
    """Build the turn's two pinned clients, and close both when the block ends, however it ends.

    Args:
        api_key: The key that pays.
        call_seconds: The deadline of one ADK model call.
        http_clients: Builds the two HTTP clients, for tests; None is the SDK's defaults (`trust_env=False`).

    Yields:
        The two clients.
    """
    async_http, sync_http = http_clients() if http_clients is not None else (None, None)
    adk = await claude_client.make_async_client(api_key, call_seconds=call_seconds, http_client=async_http)
    try:
        helper = claude_helper.make_client(api_key, http_client=sync_http)
    except BaseException:
        await adk.close()
        raise
    try:
        yield TurnClients(adk=adk, helper=helper)
    finally:
        # The sync one first: closing it cannot be interrupted, and a helper thread still running past its time limit
        # then fails at once instead of paying for an answer nobody reads.
        helper.close()
        await asyncio.shield(adk.close())


def models() -> dict[str, str]:
    """The Claude model of each agent, from the agents' settings.

    Returns:
        The model id by agent.

    Raises:
        ValueError: When a model is not a Claude model (unset, the Gemini default would be sent to Claude).
    """
    chosen = {
        "librarian": services.model_for("librarian"),
        "analyst": services.model_for("analyst"),
        "critic": services.model_for("critic"),
        "explorer": os.environ.get(EXPLORER_MODEL_SETTING, ""),
    }
    wrong = sorted(agent for agent, model in chosen.items() if not model.startswith("claude-"))
    if wrong:
        raise ValueError(f"the Claude route needs a Claude model for: {', '.join(wrong)}")
    return chosen


def _meter(key_source: str) -> claude_helper.Meter:
    """The Explorer's meter: one usage row per helper response, as the runner's plugin writes ADK's."""

    def meter(model: str, usage: ClaudeUsage) -> None:
        extra = {} if key_source == "app" else {"key_source": key_source}
        record_llm_call(
            vendor=VENDOR,
            model=model,
            input_tokens=usage.all_input_tokens,
            output_tokens=usage.output_tokens,
            conversation_id=metering.current_conversation_id(),
            **extra,
        )

    return meter


def build_runner(clients: TurnClients, *, chosen: dict[str, str], key_source: str) -> Runner:
    """The mesh on Claude around this turn's clients, in a metered runner.

    Args:
        clients: The turn's clients.
        chosen: The model id by agent (`models`).
        key_source: Whose key pays, for the usage rows.

    Returns:
        A fresh runner; its agents hold this turn's async client and nothing else.
    """
    from google.adk.models.anthropic_llm import AnthropicLlm  # noqa: PLC0415 - imports the SDK: only on this route
    from google.adk.sessions import InMemorySessionService  # noqa: PLC0415
    from google.adk.tools import FunctionTool  # noqa: PLC0415

    # ADK builds a plain AsyncAnthropic from the environment when its client is None or falsy; anything but the
    # guarded facade would also skip the wrapping, the deadline and the allowlist.
    if not claude_client.is_guarded(clients.adk):
        raise ValueError("the Claude route runs only on the guarded client of claude_client.make_async_client")
    explorer = make_explorer_tool(
        ClaudeHelper(clients.helper, _meter(key_source)), model=chosen["explorer"], seconds=EXPLORER_SECONDS
    )
    mesh = services.create_agent_mesh(
        model_factory=lambda name: AnthropicLlm(model=name, client=clients.adk),
        explorer=FunctionTool(services.make_async_tool(explorer)),
    )
    return metering.metered_runner(
        mesh["librarian"], runtime.APP_NAME, InMemorySessionService(), vendor=VENDOR, key_source=key_source
    )


class ClaudeChatBackend:
    """Opens a Librarian conversation on the mesh with every agent on Claude, for the eval (see the module)."""

    name = PROVIDER

    def __init__(
        self,
        *,
        api_key: str | None = None,
        http_clients: HttpClients | None = None,
        on_runner: Callable[[Runner], None] | None = None,
    ) -> None:
        """Creates the backend.

        Args:
            api_key: The key; None reads `CLAUDE_CHAT_API_KEY` when a turn opens.
            http_clients: Builds the turn's two HTTP clients, for tests.
            on_runner: Called with each turn's runner once built (the eval attaches its model facts).
        """
        self._api_key = api_key
        self._http_clients = http_clients
        self._on_runner = on_runner

    def __repr__(self) -> str:
        return "ClaudeChatBackend()"

    async def open(self, request: TurnRequest) -> ClaudeConversation:
        """Checks the route, the key and the models; builds nothing that has to be closed.

        Args:
            request: The turn; its route must be `CLAUDE_APP_ROUTE`.

        Returns:
            The conversation, whose one `asend` runs the turn.

        Raises:
            ValueError: For another route, no key, a model that is not Claude's, or `CHAT_IDEAS` on.
        """
        if request.route != CLAUDE_APP_ROUTE:
            raise ValueError(f"the claude backend cannot serve route {request.route!r}")
        if switches.ideas_on():
            raise ValueError("the Claude route does not run the ideas search (CHAT_IDEAS) yet: its helpers ask Gemini")
        api_key = self._api_key or os.environ.get(KEY_SETTING)
        if not api_key:
            raise ValueError(f"the Claude route needs a key ({KEY_SETTING})")
        return ClaudeConversation(
            request,
            api_key=api_key,
            chosen=models(),
            http_clients=self._http_clients,
            on_runner=self._on_runner,
        )


class ClaudeConversation:
    """One turn on Claude. Holds the key (out of `repr`) and no client: they live inside `asend`."""

    def __init__(
        self,
        request: TurnRequest,
        *,
        api_key: str,
        chosen: dict[str, str],
        http_clients: HttpClients | None,
        on_runner: Callable[[Runner], None] | None,
    ) -> None:
        """Creates the conversation; see `ClaudeChatBackend.open`."""
        self._request = request
        self._api_key = api_key
        self._chosen = chosen
        self._http_clients = http_clients
        self._on_runner = on_runner

    def __repr__(self) -> str:
        return f"ClaudeConversation(session_id={self._request.session_id!r})"

    async def asend(self, message: str) -> str:
        """Runs the turn on clients of its own and closes them before returning or raising.

        Args:
            message: What the Librarian is sent.

        Returns:
            The reply text.

        Raises:
            ChatBackendError: When a Claude request failed, with its kind; it links to no other error.
        """
        tools_called = False

        def on_event(kind: str, detail: str) -> None:
            nonlocal tools_called
            if kind == "tool":
                tools_called = True
            if self._request.on_event is not None:
                self._request.on_event(kind, detail)

        # As the Gemini path does before it builds a runner (GH #220, #334).
        await asyncio.gather(style_tags.awarm(), genre_list.awarm())
        failure: ChatBackendError | None = None
        try:
            async with turn_clients(self._api_key, http_clients=self._http_clients) as clients:
                runner = build_runner(clients, chosen=self._chosen, key_source=self._request.route.key_source)
                if self._on_runner is not None:
                    self._on_runner(runner)
                conversation = await runtime.astart_conversation(
                    user_id=self._request.user_id,
                    runner=runner,
                    session_id=self._request.session_id,
                    history=self._request.history,
                    on_event=on_event,
                )
                return await conversation.asend(message)
        except ClaudeCallError as error:
            failure = ChatBackendError(error.kind, str(error), tools_ran=tools_called)
        # Raised here, outside the handler, so that it has no context leading back into the turn.
        raise failure

    def close(self) -> None:
        """Nothing to release: the clients were closed when `asend` ended."""
