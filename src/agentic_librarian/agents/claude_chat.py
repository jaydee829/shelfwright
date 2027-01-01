"""The Claude chat backend: the same ADK mesh, every agent on Claude (GH #190 slice 3, ADR-139; the web, slice 7).

Two ways in. The eval's opener (`evals.runner.open_eval_conversation`) with the eval-only setting
`CHAT_PROVIDER=claude`, on `CLAUDE_APP_ROUTE`, whose models are the agents' settings. And the web chat: `chat.backend`'s
registry names this backend `claude`, and the API opens it only for a turn whose route `chat.routing.web_route` made
Claude's, which it does only for an account on `CLAUDE_WEB_ALLOWED_USERS` (empty by default). Such a route carries its
models (`Route.models`), never the key; the backend runs exactly those, and `core.claude_models.serving_models` hands
them to the helpers behind `find_books` for the length of the turn.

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
  (`LIBRARIAN_MODEL`, `ANALYST_MODEL`, `CRITIC_MODEL`, `CLAUDE_EXPLORER_MODEL`), else `CLAUDE_DEFAULT_MODEL`, else
  Haiku 5.5; only `ACCEPTED_MODELS` run, any other id (a Gemini one included) is refused by name.
- **Usage**: every model call is a row with vendor `anthropic` and the route's key source, ADK's calls through the
  runner's plugin, the Explorer's through its meter. Input is every input token, cache reads and writes included (as
  ADK counts them, and as the spec asks), with the cache reads and writes and the searches in columns of their own
  (migration d7e8f9a0b1c2).
- **Errors**: a failed Claude request leaves the client as `ClaudeCallError` (no link to the SDK's error); here it
  becomes `ChatBackendError` with the same kind and whether a tool had been called, raised outside the handler so it
  links to nothing. The reader sees what any failed turn shows (`chat.stream`: one fixed sentence); no provider message
  reaches them. Anything else is raised as it came, as the Gemini backend does (the eval's call ceiling reads it).

- **Thinking** (step 5): the reply leaves out thought parts (`runtime.LibrarianConversation.asend`), and nothing else a
  reader sees or we store carries them. By default each ADK agent and each helper call without a tool (the ideas
  Analyst, the cycle's Critic) whose model accepts it is told not to think (`thinking_plan`, `helper_thinking`: one
  list); a helper call with web search (the Explorer's, the web requests) and the other models (Sonnet 5.5, Opus 5.5,
  Fable, Mythos) think, with the text omitted by the API.
  `CLAUDE_THINKING=on` lets every model think. No agent may ask for the text (ADK's negative budget is refused). The
  output limit (`CLAUDE_MAX_OUTPUT_TOKENS`) has a floor: 8,192, doubled where a model may think.
- **Prompt caching** (step 5): on unless `CLAUDE_PROMPT_CACHE=off`. ADK marks each agent's last tool, its system
  instruction and the end of its conversation; the instructions and tools are the same bytes for every reader and
  date (the date, the app note and the brief are in the messages), so the head is cached across turns and readers.

- **The search for books** (`CHAT_IDEAS`, with or without `CHAT_CYCLE_CRITIC`): `find_books`'s helpers (the ideas
  Analyst, one web request for each idea, the cycle's Critic) ask the provider the turn plan names, which on an eval
  run of this route is Claude (`evals.runner.run_case`). They reach this turn's sync client through
  `claude_helper.serving`, set for the length of `asend` and reset before the clients close, with the Explorer's meter;
  their models are the roles' (`core.claude_models.model_of`: the Analyst's, the Critic's, the Explorer's). What stays
  on Gemini: the vectors of the catalog's search, and the grounded scouts that look up the titles the web named.

- **The web route's limits** (`ClaudeWebChatBackend`, the one the registry opens; GH #190 slice 7, S2): 30 model calls
  per ADK invocation (`RunConfig.max_llm_calls`) and 240 s for the whole turn, each ending as `call_ceiling`; a refusal
  by the Librarian's model that leaves no reply ends as `refused`; settings `open` refuses, or a client that refuses to
  build, end as `unavailable` (nothing was sent). The eval's `ClaudeChatBackend` keeps none of these: its own limits
  and its ceiling detection (ADK's error by name) are the eval's.

- **A reader's own key** (GH #192 slice 3, ADR-151): a web route whose key source is `reader` (made by
  `chat.routing.web_route` only while `CLAUDE_OWN_KEYS=enabled`, for a reader whose own key is switched on, working and
  under its cap) is opened here, and only here: the settings and models are checked first, then the reader's row is read
  and the key opened by the key store (`core.claude_keys`), in a worker thread, for the session's reader only (the
  request's reader must be the turn's signed-in one), within `OPEN_KEY_SECONDS`; what that took comes off the turn's
  240 s. The key is held as a `ReaderKey` and revealed only where the turn's two clients are built; it is dropped when
  `asend` ends. A row that is gone or a key that cannot be opened (the store's refusal: `logging_unsafe`,
  `not_configured`, KMS down, a binding or key-name mismatch, a failed integrity check) is `unavailable`, and the key is
  left as it is: that is Shelfwright's side failing, not the key. The app's key is never used for such a route. A turn
  that fails with a kind that is a finding about the key (`KEY_KINDS`), before or after a tool, marks the key not working
  with slice 2's mark, which names the ciphertext the turn opened, so a key replaced or removed meanwhile keeps its own
  state. Rate limits, busy or failing servers and the time limit never mark.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from agentic_librarian.agents import (
    claude_client,
    claude_helper,
    genre_list,
    metering,
    runtime,
    services,
    style_tags,
)
from agentic_librarian.agents.claude_client import ClaudeCallError
from agentic_librarian.agents.claude_explorer import make_explorer_tool
from agentic_librarian.agents.claude_helper import ClaudeHelper, ClaudeUsage
from agentic_librarian.chat.backend import ChatBackendError, Route, TurnRequest
from agentic_librarian.core import claude_models
from agentic_librarian.core.usage import record_llm_call

if TYPE_CHECKING:
    import anthropic
    import httpx2
    from google.adk.runners import Runner

    from agentic_librarian.core.claude_keys import ReaderKey

logger = logging.getLogger(__name__)

PROVIDER = "claude"
CLAUDE_APP_ROUTE: Route = Route(provider=PROVIDER, key_source="app")
# Server configuration: the key Shelfwright's own Claude turns pay with. Not an `ANTHROPIC_*` name, which the SDK
# and other tools read by themselves; read here, when a turn opens, and nowhere else.
KEY_SETTING = claude_models.KEY_SETTING
EXPLORER_MODEL_SETTING = claude_models.EXPLORER_MODEL_SETTING
# The model of every agent whose own setting is unset. Named, so that leaving a setting unset never picks a model
# that thinks on every call: Haiku 5.5, the cheapest, which accepts `disabled` (the API's model pages, 2026-12-30).
# The models and the one rule that picks them live in `core/claude_models.py`, shared with the eval's estimate.
DEFAULT_MODEL_SETTING = claude_models.DEFAULT_MODEL_SETTING
DEFAULT_MODEL = claude_models.DEFAULT_MODEL
ACCEPTED_MODELS = claude_models.ACCEPTED_MODELS
VENDOR = claude_helper.VENDOR

CALL_SECONDS = 60.0
EXPLORER_SECONDS = 45.0
# The web route's ceilings (the design's section 6, applied to the owner's allow-listed turns by the plan of 31 Dec):
# under Cloud Run's request deadline (300 s, its default: deploy.yml sets no --timeout), so a Claude turn ends with a
# typed error before the connection is cut.
WEB_TURN_SECONDS = 240.0
WEB_MAX_LLM_CALLS = 30
# ADK's error when a run passes `RunConfig.max_llm_calls` (`google.adk.agents.invocation_context`), matched by name as
# the eval matches it (`evals.runner.CALL_CEILING_ERROR`), so ADK is not imported for it.
_CALL_CEILING_ERROR = "LlmCallsLimitExceededError"
# The Librarian's agent name (`services.LibrarianAgent`), whose refusal alone ends a turn as `refused`.
_LIBRARIAN = "Librarian"
# Opening a reader's own key at the start of their turn: the row's read and the key store's KMS call (its own deadline
# is 5 s), in a worker thread. Whatever it takes comes off the turn's `WEB_TURN_SECONDS`, so a turn on a reader's key
# ends within the same whole as one on the app's key.
OPEN_KEY_SECONDS = 10.0
# The failures that are findings about the key itself (slice 2's `claude_key_check.KEY_FINDINGS`): they mark it.
KEY_KINDS = frozenset({"key_invalid", "key_no_permission", "no_credit", "spend_limit"})
# The most searches of one Claude Explorer call; a web request of the search for books names its own
# (`ideas.web.CLAUDE_SEARCHES`).
EXPLORER_SEARCHES = 3

# Thinking (the API's thinking pages, 2026-12-30). On the 5.x models a request with no `thinking` field thinks.
# `disabled` is accepted by these models (Haiku 5.5 and Opus 5 only at effort high or lower, which no agent sets
# above); Sonnet 5.5's lowest setting is `between_tools`, which ADK 2.17.1 cannot send; Opus 5.5, Fable and Mythos
# always think. A model not listed is sent no `thinking` field, never a value it may refuse.
THINKING_SETTING = claude_models.THINKING_SETTING
# Prompt caching (the API's prompt-caching pages, 2026-12-30): on unless `off`. ADK marks the last tool, the system
# instruction and the end of the conversation when the app has a cache config; its default lifetime (1,800 s) is
# under an hour, so the cache is the five-minute one, whose writes cost a quarter more than input and reads a tenth.
CACHE_SETTING = claude_models.CACHE_SETTING
_ACCEPTS_DISABLED = claude_models.ACCEPTS_DISABLED_THINKING
# The output limit covers thinking and the answer together (`max_tokens`). Adaptive thinking takes no budget of its
# own, so the floor is all the route can do: the answer's 8,192 (AnthropicLlm's own default), doubled where the
# model may think. A floor, not a split: thinking can still use more of the limit than the answer.
OUTPUT_LIMIT_SETTING = claude_models.OUTPUT_LIMIT_SETTING
ANSWER_FLOOR = claude_models.ANSWER_FLOOR
THINKING_FLOOR = claude_models.THINKING_FLOOR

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
        # The sync one first: closing it cannot be interrupted. A helper request already in flight is not stopped by
        # this: it is paid for, ends at its own deadline (its share plus about a second) and may still write its usage
        # row after the turn ended. Only a NEW send on it (a retry, a `pause_turn` continuation) fails on the closed
        # client.
        helper.close()
        await asyncio.shield(adk.close())


def models() -> dict[str, str]:
    """The Claude model of each agent, by `core.claude_models.resolve` over the process environment.

    Raises:
        ValueError: Naming each role and id the route does not run (a Gemini id included).
    """
    return claude_models.resolve(os.environ)


def accepts_disabled_thinking(model: str) -> bool:
    """Whether the route may send this model `thinking: {"type": "disabled"}`.

    Args:
        model: A Claude model id.

    Returns:
        True for the models the API documents as accepting it; False for the others and any it does not name.
    """
    return model in _ACCEPTS_DISABLED


def thinking_on() -> bool:
    """Whether `CLAUDE_THINKING` lets every model think (`on`); off (the default, or `off`) stops those that can stop.

    Raises:
        ValueError: For any other value.
    """
    value = os.environ.get(THINKING_SETTING, "").strip().lower()
    if value not in ("", "off", "on"):
        raise ValueError(f"{THINKING_SETTING}={value!r}: the Claude route knows off and on")
    return value == "on"


def caching_on() -> bool:
    """Whether the route marks its requests for the prompt cache (`CLAUDE_PROMPT_CACHE`, on unless `off`).

    Raises:
        ValueError: For a value other than empty, `on` or `off`.
    """
    value = os.environ.get(CACHE_SETTING, "").strip().lower()
    if value not in ("", "off", "on"):
        raise ValueError(f"{CACHE_SETTING}={value!r}: the Claude route knows off and on")
    return value != "off"


def output_limit(value: str | None, *, thinking_may_run: bool) -> int:
    """The output limit of every model call (`max_tokens`): `value`, or the floor when it is None or empty.

    Args:
        value: `CLAUDE_MAX_OUTPUT_TOKENS` as set.
        thinking_may_run: Whether some agent's model may think on this turn.

    Returns:
        The limit.

    Raises:
        ValueError: When `value` is no whole number, or is under the floor.
    """
    floor = THINKING_FLOOR if thinking_may_run else ANSWER_FLOOR
    if not value:
        return floor
    if not value.strip().isdigit():
        raise ValueError(f"{OUTPUT_LIMIT_SETTING}={value!r} is not a whole number of tokens")
    limit = int(value)
    if limit < floor:
        raise ValueError(
            f"{OUTPUT_LIMIT_SETTING}={limit} leaves the answer too little room: at least {floor}"
            + (" where a model may think" if thinking_may_run else "")
        )
    return limit


@dataclass(frozen=True)
class Thinking:
    """How the turn's agents think, settled when the turn opens.

    Attributes:
        stopped: The agents whose model is told not to think.
        limit: The output limit of every model call.
        helpers_stop: Whether the helper calls (the Explorer's, and those behind `find_books`) are told not to think
            where their model lets them (`helper_thinking`): `CLAUDE_THINKING` off, the same rule as the agents'.
    """

    stopped: frozenset[str]
    limit: int
    helpers_stop: bool = False


def thinking_plan(chosen: dict[str, str]) -> Thinking:
    """Which ADK agents are told to stop thinking, and the output limit that follows.

    One rule for the whole route: with `CLAUDE_THINKING` off nothing thinks where the model lets it
    (`accepts_disabled_thinking`), the ADK agents here and the helper calls through `helper_thinking`, but for a helper
    call that carries a tool (web search), which always thinks.

    Args:
        chosen: The model id by agent (`models`).

    Returns:
        The plan.

    Raises:
        ValueError: For an unknown `CLAUDE_THINKING` or an output limit under its floor.
    """
    on = thinking_on()
    adk_agents = ("librarian", "analyst", "critic")
    stopped = frozenset(a for a in adk_agents if not on and accepts_disabled_thinking(chosen[a]))
    # The Explorer's helper call has its own limit (`HelperRequest.max_output_tokens`), so only ADK's agents count.
    may_run = len(stopped) < len(adk_agents)
    limit = output_limit(os.environ.get(OUTPUT_LIMIT_SETTING), thinking_may_run=may_run)
    return Thinking(stopped=stopped, limit=limit, helpers_stop=not on)


def helper_thinking(plan: Thinking) -> Callable[[str], bool] | None:
    """The list of models a `ClaudeHelper` stops thinking on (`ClaudeHelper.stops_thinking`): the agents' own
    (`accepts_disabled_thinking`) when the plan stops helpers, else None (adaptive thinking, as with it on). A helper
    call that carries a tool (web search) thinks all the same (`ClaudeHelper._stopped`)."""
    return accepts_disabled_thinking if plan.helpers_stop else None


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
            cache_read_input_tokens=usage.cache_read_input_tokens,
            cache_creation_input_tokens=usage.cache_creation_input_tokens,
            web_search_requests=usage.web_search_requests,
            **extra,
        )

    return meter


def search_helper(clients: TurnClients, *, key_source: str, cache: bool, thinking: Thinking) -> ClaudeHelper:
    """The helper the search for books asks on this turn (the ideas Analyst, the web requests, the cycle's Critic).

    The turn's sync client and the Explorer's meter; each web request names its own search limit
    (`ideas.web.CLAUDE_SEARCHES`), and the Analyst and the Critic search nothing. Thinking by the route's one rule
    (`helper_thinking`).
    """
    return ClaudeHelper(
        clients.helper, _meter(key_source), cache_instructions=cache, stops_thinking=helper_thinking(thinking)
    )


@dataclass(frozen=True)
class WebLimits:
    """The web route's limits on one turn.

    Attributes:
        turn_seconds: The whole turn, every model call, tool and helper included.
        max_llm_calls: Model calls per ADK invocation (the Librarian's run; each specialist call is its own).
    """

    turn_seconds: float = WEB_TURN_SECONDS
    max_llm_calls: int = WEB_MAX_LLM_CALLS


def refusal_watch() -> Any:
    """An ADK plugin for one turn's runner that notes whether the Librarian's model refused: Claude's `refusal` stop,
    which ADK 2.17.1 maps to `FinishReason.SAFETY` (`models/anthropic_llm.py`). Its `librarian_refused` is read once the
    turn has answered. A specialist's refusal is not the Librarian's: the Librarian is told of it and goes on."""
    from google.adk.plugins.base_plugin import BasePlugin  # noqa: PLC0415 - ADK only on this route
    from google.genai import types  # noqa: PLC0415

    class RefusalWatch(BasePlugin):
        def __init__(self) -> None:
            super().__init__(name="claude_refusal_watch")
            self.librarian_refused = False

        async def after_model_callback(self, *, callback_context: Any, llm_response: Any) -> None:
            if (
                getattr(llm_response, "finish_reason", None) == types.FinishReason.SAFETY
                and getattr(callback_context, "agent_name", None) == _LIBRARIAN
            ):
                self.librarian_refused = True
            return None

    return RefusalWatch()


def build_runner(
    clients: TurnClients,
    *,
    chosen: dict[str, str],
    key_source: str,
    thinking: Thinking | None = None,
    cache: bool | None = None,
    extra_plugins: tuple[Any, ...] = (),
) -> Runner:
    """The mesh on Claude around this turn's clients, in a metered runner.

    Args:
        clients: The turn's clients.
        chosen: The model id by agent (`models`).
        key_source: Whose key pays, for the usage rows.
        thinking: Which agents stop thinking, and the output limit; None works it out (`thinking_plan`).
        cache: Whether requests are marked for the prompt cache; None reads `CLAUDE_PROMPT_CACHE`.
        extra_plugins: ADK plugins beside the metering one (the web route's `refusal_watch`).

    Returns:
        A fresh runner; its agents hold this turn's async client and nothing else.

    Raises:
        ValueError: When an agent is set to ask for its thinking text (ADK's negative thinking budget).
    """
    from google.adk.agents.context_cache_config import ContextCacheConfig  # noqa: PLC0415
    from google.adk.models.anthropic_llm import AnthropicLlm  # noqa: PLC0415 - imports the SDK: only on this route
    from google.adk.sessions import InMemorySessionService  # noqa: PLC0415
    from google.adk.tools import FunctionTool  # noqa: PLC0415

    # ADK builds a plain AsyncAnthropic from the environment when its client is None or falsy; anything but the
    # guarded facade would also skip the wrapping, the deadline and the allowlist.
    if not claude_client.is_guarded(clients.adk):
        raise ValueError("the Claude route runs only on the guarded client of claude_client.make_async_client")
    marked = caching_on() if cache is None else cache
    plan = thinking if thinking is not None else thinking_plan(chosen)
    explorer = make_explorer_tool(
        ClaudeHelper(
            clients.helper,
            _meter(key_source),
            cache_instructions=marked,
            max_searches=EXPLORER_SEARCHES,
            stops_thinking=helper_thinking(plan),
        ),
        model=chosen["explorer"],
        seconds=EXPLORER_SECONDS,
    )
    mesh = services.create_agent_mesh(
        model_factory=lambda role: AnthropicLlm(model=chosen[role], client=clients.adk, max_tokens=plan.limit),
        explorer=FunctionTool(services.make_async_tool(explorer)),
    )
    for role in plan.stopped:
        _stop_thinking(mesh[role])
    for role in ("librarian", "analyst", "critic"):
        _refuse_thinking_text(role, mesh[role])
    return metering.metered_runner(
        mesh["librarian"],
        runtime.APP_NAME,
        InMemorySessionService(),
        vendor=VENDOR,
        key_source=key_source,
        context_cache=ContextCacheConfig() if marked else None,
        extra_plugins=extra_plugins,
    )


def _stop_thinking(agent: Any) -> None:
    """Tell the agent's model not to think: ADK sends a thinking budget of 0 as `{"type": "disabled"}`."""
    from google.genai import types  # noqa: PLC0415

    config = agent.generate_content_config or types.GenerateContentConfig()
    agent.generate_content_config = config.model_copy(
        update={"thinking_config": types.ThinkingConfig(thinking_budget=0)}
    )


def _refuse_thinking_text(role: str, agent: Any) -> None:
    """Refuse an agent whose config would make ADK ask for thinking text, or send a manual budget.

    ADK maps a negative budget to adaptive thinking with `display: "summarized"`, which returns the text, and a
    positive one to manual thinking, which the 5.5 models refuse. Only 0 (disabled) or no budget are run.
    """
    config = agent.generate_content_config
    budget = getattr(getattr(config, "thinking_config", None), "thinking_budget", None)
    if budget not in (None, 0):
        raise ValueError(f"the {role} is set to a thinking budget of {budget}: the Claude route runs none but 0")
    # An ADK planner applies its own ThinkingConfig to the request, past the agent's config.
    if getattr(getattr(agent, "planner", None), "thinking_config", None) is not None:
        raise ValueError(f"the {role} has a planner that sets thinking: the Claude route runs none")


@contextlib.asynccontextmanager
async def _serving(helper: ClaudeHelper) -> AsyncIterator[None]:
    """`claude_helper.serving` around the turn: set before the runner is built, so every task and thread it starts
    copies it, and reset before the clients close."""
    with claude_helper.serving(helper):
        yield


@contextlib.asynccontextmanager
async def _serving_models(chosen: dict[str, str] | None) -> AsyncIterator[None]:
    """`claude_models.serving_models` around a turn whose route named its models (the web's), so the helpers behind
    `find_books` take them and not the agents' settings; set before the runner is built, reset before the clients
    close. Nothing for a route without them (the eval's), whose helpers read the same settings the agents do."""
    if chosen is None:
        yield
        return
    with claude_models.serving_models(chosen):
        yield


class ClaudeChatBackend:
    """Opens a Librarian conversation on the mesh with every agent on Claude, for the eval and the allow-listed web
    chat (see the module)."""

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

    # The eval's backend has no web limits; `ClaudeWebChatBackend` sets them.
    limits: WebLimits | None = None

    def __repr__(self) -> str:
        return "ClaudeChatBackend()"

    async def open(self, request: TurnRequest) -> ClaudeConversation:
        """Checks the route, the key and the models; builds nothing that has to be closed.

        Args:
            request: The turn; its route must be `CLAUDE_APP_ROUTE`.

        Returns:
            The conversation, whose one `asend` runs the turn.

        Raises:
            ValueError: For another route, no key, a model that is not Claude's, an unknown `CLAUDE_THINKING` or
                `CLAUDE_PROMPT_CACHE`, or an output limit under its floor.
        """
        route = request.route
        # The key source as well as the provider: this backend pays with the app's key (or the one it was handed), so a
        # route that says a reader's own key pays must never be served by it.
        if (route.provider, route.key_source) != (CLAUDE_APP_ROUTE.provider, CLAUDE_APP_ROUTE.key_source):
            raise ValueError(f"the claude backend cannot serve route {route!r}")
        api_key = self._api_key or os.environ.get(KEY_SETTING)
        if not api_key:
            raise ValueError(
                f"the Claude route reads its API key from the setting {KEY_SETTING}, which is not set (or is blank)"
            )
        # The web's route names its models (the agents' settings hold Gemini ids in production); the eval's does not.
        chosen = claude_models.check_models(dict(route.models)) if route.models else models()
        return ClaudeConversation(
            request,
            api_key=api_key,
            chosen=chosen,
            thinking=thinking_plan(chosen),
            cache=caching_on(),
            http_clients=self._http_clients,
            on_runner=self._on_runner,
            limits=self.limits,
        )


class ClaudeWebChatBackend(ClaudeChatBackend):
    """The backend the web chat's registry opens (`chat.backend`, name `claude`): the eval's, with the web route's
    limits, and with a refusal of its settings as `unavailable` (GH #190 slice 7, S2)."""

    limits = WebLimits()

    def __repr__(self) -> str:
        return "ClaudeWebChatBackend()"

    async def open(self, request: TurnRequest) -> ClaudeConversation:
        """As `ClaudeChatBackend.open`, but a refusal of the route's settings, key or models is
        `ChatBackendError("unavailable")`: nothing was sent, so the web chat may offer the standard model (ADR-148).
        A route of the reader's own key is opened on that reader's key (the module says how), never on the app's.

        Raises:
            ChatBackendError: Kind `unavailable`, with a fixed message, linked to nothing.
        """
        if request.route.key_source == "reader":
            return await self._open_reader(request)
        try:
            return await super().open(request)
        except ValueError:
            pass
        # Raised outside the handler, so that it links to nothing; the refusal's own words stay out of it.
        raise ChatBackendError("unavailable", "the Claude route refused to open the turn", tools_ran=False)

    async def _open_reader(self, request: TurnRequest) -> ClaudeConversation:
        """Open a turn on the reader's own key: everything decidable without the key first, the key last."""
        started = time.monotonic()
        route = request.route
        settled: tuple[dict[str, str], Thinking, bool] | None = None
        try:
            if route.provider == PROVIDER and route.models:
                chosen = claude_models.check_models(dict(route.models))
                settled = (chosen, thinking_plan(chosen), caching_on())
        except ValueError:
            pass
        if settled is None:
            raise ChatBackendError("unavailable", "the Claude route refused to open the turn", tools_ran=False)
        opened = await _open_reader_key(request.user_id)
        if opened is None:
            raise ChatBackendError("unavailable", "the reader's key could not be opened", tools_ran=False)
        key, ciphertext, reader = opened
        chosen, thinking, cache = settled
        limits = replace(self.limits, turn_seconds=max(self.limits.turn_seconds - (time.monotonic() - started), 0.0))
        return ClaudeConversation(
            request,
            api_key=None,
            reader_key=key,
            sealed=(reader, ciphertext),
            chosen=chosen,
            thinking=thinking,
            cache=cache,
            http_clients=self._http_clients,
            on_runner=self._on_runner,
            limits=limits,
        )


def _open_key_now(user_id: UUID) -> tuple[ReaderKey, bytes] | None:
    """In a worker thread: the reader's row, and their key opened by the key store; None when no row is stored."""
    from agentic_librarian.api import claude_key  # noqa: PLC0415 - only on a reader's route
    from agentic_librarian.core import claude_keys  # noqa: PLC0415 - as above (the store's own import pin lists us)

    stored = claude_key.rows.sealed(user_id)
    if stored is None:
        return None
    ciphertext, kms_key_name = stored
    store = claude_keys.default_store()
    key = store.open(ciphertext=ciphertext, kms_key_name=kms_key_name, user_id=user_id, vendor=claude_key.VENDOR)
    return key, ciphertext


async def _open_reader_key(reader: str) -> tuple[ReaderKey, bytes, UUID] | None:
    """The turn's reader's own key, opened at the start of their turn; None when it cannot be, with the reason logged.

    The request's reader must be the signed-in reader of the turn (`as_user`, set by `run_turn` from the session): a key
    is never opened for anyone else. Never raises but a cancellation; nothing it logs names the reader or the key."""
    from agentic_librarian.core.user_context import get_required_user_id  # noqa: PLC0415

    why = ""
    opened = None
    try:
        user_id = UUID(reader)
        if get_required_user_id() != user_id:
            why = "not the turn's reader"
        else:
            async with asyncio.timeout(OPEN_KEY_SECONDS):
                opened = await asyncio.to_thread(_open_key_now, user_id)
            if opened is None:
                why = "no key is stored"
    except TimeoutError:
        why = "opening the key took too long"
    except Exception as error:  # noqa: BLE001 - the store's refusal or the row's read: a reason, never a message
        from agentic_librarian.core import claude_keys  # noqa: PLC0415 - loaded by `_open_key_now` already

        # Only the store's own reason, a fixed word: another error's `.reason` can carry any text.
        why = error.reason if isinstance(error, claude_keys.KeyStoreError) else type(error).__name__
    if opened is None:
        logger.warning("a reader's own key could not be opened for their turn (%s)", why)
        return None
    key, ciphertext = opened
    return key, ciphertext, user_id


def _run_config(limits: WebLimits | None) -> Any:
    """The web route's `RunConfig` (its model-call ceiling), or None on the eval's route, which sends none."""
    if limits is None:
        return None
    from google.adk.agents.run_config import RunConfig  # noqa: PLC0415 - ADK only on this route

    return RunConfig(max_llm_calls=limits.max_llm_calls)


class ClaudeConversation:
    """One turn on Claude. Holds the key (out of `repr`) and no client: they live inside `asend`."""

    def __init__(
        self,
        request: TurnRequest,
        *,
        api_key: str | None,
        chosen: dict[str, str],
        thinking: Thinking,
        cache: bool,
        http_clients: HttpClients | None,
        on_runner: Callable[[Runner], None] | None,
        limits: WebLimits | None = None,
        reader_key: ReaderKey | None = None,
        sealed: tuple[UUID, bytes] | None = None,
    ) -> None:
        """Creates the conversation; see `ClaudeChatBackend.open`. On a reader's own key, `reader_key` is the key
        (revealed only where the clients are built) and `sealed` the reader and the ciphertext it was opened from, which
        a mark names."""
        self._reader_key = reader_key
        self._sealed = sealed
        self._limits = limits
        self._reply = ""
        self._tools_called = False
        self._request = request
        self._api_key = api_key
        self._chosen = chosen
        self._thinking = thinking
        self._cache = cache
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
        self._tools_called = False

        def on_event(kind: str, detail: str) -> None:
            if kind == "tool":
                self._tools_called = True
            if self._request.on_event is not None:
                self._request.on_event(kind, detail)

        # As the Gemini path does before it builds a runner (GH #220, #334).
        await asyncio.gather(style_tags.awarm(), genre_list.awarm())
        limits = self._limits
        failure: ChatBackendError | None = None
        deadline = asyncio.timeout(limits.turn_seconds) if limits is not None else None
        try:
            async with deadline if deadline is not None else contextlib.nullcontext():
                failure = await self._run(message, on_event, limits)
                if failure is None:
                    return self._reply
        except ClaudeCallError as error:
            failure = ChatBackendError(error.kind, str(error), tools_ran=self._tools_called)
        except TimeoutError:
            if deadline is None or not deadline.expired():
                raise
            failure = ChatBackendError("call_ceiling", "the turn passed its time limit", tools_ran=self._tools_called)
        except Exception as error:
            if limits is None or not any(cls.__name__ == _CALL_CEILING_ERROR for cls in type(error).__mro__):
                raise
            failure = ChatBackendError(
                "call_ceiling", "the turn passed its model-call limit", tools_ran=self._tools_called
            )
        finally:
            self._reader_key = None  # one turn: the key is not kept past it
        if failure.kind in KEY_KINDS and self._sealed is not None:
            await self._mark(failure.kind)
        # Raised here, outside the handlers, so that it has no context leading back into the turn.
        raise failure

    async def _mark(self, kind: str) -> None:
        """Mark the reader's key not working with the failure's kind, with slice 2's mark: only the key this turn opened
        (its ciphertext is in the WHERE), so a key replaced or removed during the turn keeps its own state. Failing
        open: a failed write costs only the mark."""
        from agentic_librarian.api import claude_key  # noqa: PLC0415 - only on a reader's route

        assert self._sealed is not None
        reader, ciphertext = self._sealed
        try:
            marked = await asyncio.to_thread(
                claude_key.rows.mark,
                reader,
                ciphertext=ciphertext,
                status=claude_key.NOT_WORKING,
                reason=kind,
                at=datetime.now(UTC),
            )
        except Exception as error:  # noqa: BLE001 - the mark is worth less than the turn's own error
            logger.warning("could not mark a reader's own key not working (%s)", type(error).__name__)
            return
        logger.warning(
            "a reader's own key was refused (%s); %s",
            kind,
            "marked not working" if marked else "it changed during the turn, so it was not marked",
        )

    async def _run(
        self, message: str, on_event: Callable[[str, str], None], limits: WebLimits | None
    ) -> ChatBackendError | None:
        """Build the turn's clients and runner and run the turn; the reply goes to `self._reply`.

        Returns:
            None when the turn answered; on the web route, a failure to raise once the clients are closed: `unavailable`
            when the route could not start (nothing was sent), `refused` when the Librarian's model refused.
        """
        watch = refusal_watch() if limits is not None else None
        async with contextlib.AsyncExitStack() as stack:
            try:
                key = self._reader_key.reveal() if self._reader_key is not None else self._api_key
                try:
                    clients = await stack.enter_async_context(turn_clients(key or "", http_clients=self._http_clients))
                finally:
                    key = None  # not in this frame, whatever is raised
                helper = search_helper(
                    clients, key_source=self._request.route.key_source, cache=self._cache, thinking=self._thinking
                )
                await stack.enter_async_context(_serving(helper))
                await stack.enter_async_context(_serving_models(self._chosen if self._request.route.models else None))
                runner = build_runner(
                    clients,
                    chosen=self._chosen,
                    key_source=self._request.route.key_source,
                    thinking=self._thinking,
                    cache=self._cache,
                    extra_plugins=(watch,) if watch is not None else (),
                )
                if self._on_runner is not None:
                    self._on_runner(runner)
                run_config = _run_config(limits)
                conversation = await runtime.astart_conversation(
                    user_id=self._request.user_id,
                    runner=runner,
                    session_id=self._request.session_id,
                    history=self._request.history,
                    on_event=on_event,
                    **({"run_config": run_config} if run_config is not None else {}),
                )
            except ValueError:
                if limits is None:
                    raise
                started = False
            else:
                started = True
            if not started:
                failure = ChatBackendError("unavailable", "the Claude route could not start the turn", tools_ran=False)
                return failure
            if self._request.on_send is not None:
                self._request.on_send()  # the first request goes now: a turn on a reader's key counts from here
            self._reply = await conversation.asend(message)
        if watch is not None and watch.librarian_refused and self._reply == runtime.NO_RESPONSE:
            return ChatBackendError("refused", "the model declined to answer", tools_ran=self._tools_called)
        return None

    def close(self) -> None:
        """The clients were closed when `asend` ended; a reader's key not yet dropped (no `asend`) is dropped here."""
        self._reader_key = None
