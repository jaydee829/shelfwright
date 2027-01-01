"""A helper's one call on Claude (`agents/helpers.py`, ADR-122; GH #190 slice 4): the Messages API with the answer's
JSON schema enforced, and Claude's own web search when the request asks for it.

Where it runs, for the eval only (the web app has no Claude route): the Claude Explorer tool hands its `ClaudeHelper`
to `helpers.ask(..., run=helper)`, and the helpers of the search for books (the ideas Analyst, the web requests, the
cycle's Critic) reach the turn's own through `helpers._PROVIDERS["claude"]`, which is `run` below: the Claude chat
backend puts the turn's helper in the turn's context (`serving`) while its clients are open, and with none there `run`
answers `failed` without sending anything. It never builds a client, so it never reads a key from the environment.

Why a helper call and not ADK: web search is a server tool of the Messages API. ADK's `AnthropicLlm` passes only
function tools and raises on the search's result blocks, so on Claude everything that searches is this call.

What the request is (anthropic 2.25.0, read in its source and the API's documentation of 2026-12-29):

- `output_config.format` of type `json_schema`, the answer's schema made strict by the SDK's `transform_schema`.
  With web search the request is accepted and the JSON carries no citations. The answer is the text after the last
  block of another kind (a search, its results): an earlier text block can hold what the model wrote around a
  search, so `messages.parse` (which reads the first) is not used. The API may split that trailing text into
  several blocks, so the last block alone is read first and, when it is not the answer, the whole trailing run
  joined: a draft written just before the answer in the same run is not glued to it (GH #190, the review of #396).
- Thinking `adaptive`, the only mode every current model accepts (Opus 5.5 refuses `disabled`), unless the helper is
  told which models to stop (`ClaudeHelper.stops_thinking`): then `disabled` for those, on a call that carries no
  tool; a web search call always thinks. The Claude route tells it with the list its ADK agents follow
  (`claude_chat.accepts_disabled_thinking`, with `CLAUDE_THINKING` off).
- The instructions as one system block with a cache mark, the same bytes for every reader (rule 1 of `helpers`);
  a prefix under the model's minimum is simply not cached.
- With `web_search`: the `web_search_20260209` tool with `max_uses`, called directly (`allowed_callers: ["direct"]`)
  unless dynamic filtering is asked for. The pages are read from the `web_search_tool_result` blocks; their URLs
  are the only links that a search proves. Nothing in the answer's own text is taken for a source.

The stop reasons, mapped onto `helpers.Problem`: `refusal` is `refused` (with its category), `max_tokens` and
`model_context_window_exceeded` are `cut_off`, `schema_enforcement_failed` and an unasked-for `tool_use` are
`wrong_format`. `pause_turn` (the server paused its own search loop) is sent back unchanged for the server to go on, each paused
response kept in order (as the API's documentation of server tools asks: a continuation holds only new content),
at most `max_continuations` times, only while there is time and while the call has searches left; after that the call
has `failed`. The search limit is the call's, not each request's: searches called directly count across a paused turn
on the API's side, so the tool goes back unchanged; searches run from code (dynamic filtering) do not, so a
continuation is offered only what is left.

Errors: a 429, a 5xx (529 is Anthropic's overload) or a broken connection is
tried once more if enough time is left and the turn is not over, as on Gemini; a 401, a 403 or any other 4xx is not.
The detail is the kind (`chat.backend.ErrorKind`'s words, sorted by `claude_client.error_kind`, which tells a spent
credit balance and a spend limit apart from other 400s) and status alone: an SDK error's message can quote the
request, and its `request` holds the key in its headers. No SDK exception leaves `__call__`, so none can carry the
key further. The SDK's own retries are off: they sleep any `retry-after` they are sent, uncapped, past the time limit.

Every response is metered (rule 3), the paused and unusable ones too, by `meter`, with cache reads and writes and
the searches counted apart from input and output (`ClaudeUsage`); each one that could search
writes the `grounded_search` line with the API's own count of searches (complete, unlike Gemini's lower bound).
"""

from __future__ import annotations

import contextlib
import functools
import logging
import time
from collections.abc import Callable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, NoReturn

from agentic_librarian.agents.claude_client import (
    check_pinned,
    error_kind,
    failure_word,
    keep_contents_out_of_the_logs,
    may_pass,
    refuse_sdk_logging,
)
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, T, read_answer
from agentic_librarian.core import turn_context
from agentic_librarian.core.search_log import log_grounded_search

if TYPE_CHECKING:  # the service must not import `anthropic` at start-up; the functions import it when they run
    import anthropic
    import httpx2

logger = logging.getLogger(__name__)

VENDOR = "anthropic"
ANTHROPIC_API_URL = "https://api.anthropic.com"
WEB_SEARCH_TOOL = "web_search_20260209"

Effort = Literal["low", "medium", "high", "xhigh", "max"]

# As on Gemini (`gemini_helper`): one more try, soon, and only with time for an answer to come.
_PAUSE_SECONDS = 0.5
_WORTH_TRYING_SECONDS = 3.0


def make_client(
    api_key: str,
    *,
    base_url: str = ANTHROPIC_API_URL,
    timeout: float = 30.0,
    http_client: httpx2.Client | None = None,
) -> anthropic.Anthropic:
    """A client whose requests carry our key, our address and the SDK's own headers, whatever the environment holds.

    What is guaranteed, and checked on the client before it is returned (anthropic 2.25.0):

    - The credential is `api_key` and nothing else: an explicit key keeps the SDK from reading `ANTHROPIC_API_KEY`,
      `ANTHROPIC_AUTH_TOKEN`, profiles, the config directory and the federation variables; the client is refused
      unless `auth_token` and `credentials` are None, the credential headers are empty and `Authorization` is
      `Bearer <api_key>`.
    - The address is `base_url`, so `ANTHROPIC_BASE_URL` cannot move a request.
    - The headers are the SDK's own (`Accept`, `Content-Type`, `User-Agent`, `anthropic-version`, `Authorization`,
      `X-Stainless-*`). `ANTHROPIC_CUSTOM_HEADERS` is merged in by the constructor even under explicit headers, and an
      `Authorization` line in it replaces the key (`_client.py`), so the merged headers are emptied after construction.
    - The transport reads no proxy, certificate or key-log setting from the environment (`HTTPS_PROXY`, `ALL_PROXY`,
      `SSL_CERT_FILE`, `SSLKEYLOGFILE`...): it is the SDK's `DefaultHttpxClient(trust_env=False)`, and a client given
      in its place is refused unless its `trust_env` is False.
    - The client cannot be copied: `copy()` and `with_options()` run the constructor again, which merges
      `ANTHROPIC_CUSTOM_HEADERS` anew, so on this client both raise `TypeError`.
    - No OpenTelemetry spans and no trace context sent to Anthropic; the SDK's own retries are off (the helper retries
      once itself, within its time limit).

    Not guaranteed: anything the SDK sends that these checks do not see, such as a future SDK version adding a header
    under another name in the request itself rather than in `default_headers`; `ANTHROPIC_LOG` still sets the SDK's
    log level (the request bodies are filtered out of its log). Never log the client, `vars()` of it, or an error's
    `request`: the key is in `client.api_key` and in the headers.

    Args:
        api_key: The key that pays: the app's or the reader's. Never empty.
        base_url: Where requests go.
        timeout: The SDK's limit for one request; each request also gets the time its call has left.
        http_client: An HTTP client of the SDK's `httpx2` with `trust_env=False`, for tests (a mock transport).

    Returns:
        The client. The caller closes it (`client.close()`) when the turn is over.

    Raises:
        ValueError: When the key is empty, `ANTHROPIC_LOG` is set, the given HTTP client trusts the environment, or
            the client built fails a check. The message never holds the key.
    """
    if not api_key:
        raise ValueError("a Claude helper needs an explicit API key")
    refuse_sdk_logging()
    if http_client is not None and http_client.trust_env is not False:
        raise ValueError("the HTTP client must not read the environment: build it with trust_env=False")
    import anthropic  # noqa: PLC0415 - lazily: the service does not load the SDK until a Claude call is made

    client = _pinned_client_class()(
        api_key=api_key,
        base_url=base_url,
        default_headers={},
        max_retries=0,
        timeout=timeout,
        open_telemetry={"traces": False, "propagation": False},
        http_client=http_client if http_client is not None else anthropic.DefaultHttpxClient(trust_env=False),
    )
    client._custom_headers = {}  # noqa: SLF001 - the one way to drop what ANTHROPIC_CUSTOM_HEADERS put in
    try:
        check_pinned(client, api_key=api_key, base_url=base_url)
    except BaseException:
        client.close()
        raise
    keep_contents_out_of_the_logs()
    return client


@functools.cache
def _pinned_client_class() -> type[anthropic.Anthropic]:
    """`anthropic.Anthropic` without `copy` and `with_options`, which would merge the environment back in."""
    import anthropic  # noqa: PLC0415

    class PinnedAnthropic(anthropic.Anthropic):
        def copy(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise TypeError("copy() would merge ANTHROPIC_CUSTOM_HEADERS anew; build another client with make_client")

        def with_options(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise TypeError(
                "with_options() would merge ANTHROPIC_CUSTOM_HEADERS anew; pass per-request options to the call"
            )

    return PinnedAnthropic


@dataclass(frozen=True)
class ClaudeUsage:
    """What one response is billed for (`usage` of a Message).

    Attributes:
        input_tokens: Input tokens read at the full price.
        output_tokens: Output tokens, thinking included.
        cache_read_input_tokens: Input tokens read from the prompt cache (a tenth of the price).
        cache_creation_input_tokens: Input tokens written to the cache (a quarter more than the price, 5 minutes).
        web_search_requests: Searches run, billed per search; a failed search is not billed.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    web_search_requests: int = 0

    @property
    def all_input_tokens(self) -> int:
        """Every input token, cached or not (for a total; billing prices the three kinds differently)."""
        return self.input_tokens + self.cache_read_input_tokens + self.cache_creation_input_tokens

    @classmethod
    def of(cls, response: Any) -> ClaudeUsage:
        """The usage of a Message; zeros where the API sent none."""
        usage = getattr(response, "usage", None)
        if usage is None:
            return cls()
        server = getattr(usage, "server_tool_use", None)
        return cls(
            input_tokens=int(usage.input_tokens or 0),
            output_tokens=int(usage.output_tokens or 0),
            cache_read_input_tokens=int(usage.cache_read_input_tokens or 0),
            cache_creation_input_tokens=int(usage.cache_creation_input_tokens or 0),
            web_search_requests=int(getattr(server, "web_search_requests", 0) or 0),
        )


# Called with each response's model and usage. The usage table has one input column and writes `key_source="app"`,
# so a meter that writes today's row would have to fold the cache counts into input (wrong prices) and book a
# reader's key as the app's: slice 3 supplies the meter, with the columns and the key source.
Meter = Callable[[str, ClaudeUsage], None]


@dataclass(frozen=True)
class WebSource:
    """One page a web search returned: a link that a search proves, unlike any the model writes."""

    title: str
    url: str


def web_sources(response: Any) -> list[WebSource]:
    """The pages the searches of a response returned, in order, each URL once. Failed searches have none."""
    seen: dict[str, WebSource] = {}
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) != "web_search_tool_result" or not isinstance(block.content, list):
            continue
        for result in block.content:
            if result.url not in seen:
                seen[result.url] = WebSource(title=result.title, url=result.url)
    return list(seen.values())


def _grounding_record(response: Any) -> str:
    """`present` when a search returned pages, `empty` when searches ran but returned none, `absent` when none ran."""
    results = [
        b for b in getattr(response, "content", None) or [] if getattr(b, "type", None) == "web_search_tool_result"
    ]
    if not results:
        return "absent"
    return "present" if any(isinstance(b.content, list) and b.content for b in results) else "empty"


@dataclass(frozen=True)
class ClaudeHelper:
    """A `helpers.Run` on Claude: hand it to `helpers.ask(request, run=helper)`.

    Attributes:
        client: From `make_client`. Out of `repr`: it holds the key.
        meter: Called with each response's model and usage (rule 3 of `helpers`). No default: see `Meter`.
        max_searches: The most searches one call may run (`max_uses`), each billed, unless the request names its own
            (`HelperRequest.max_searches`). The owner's decision.
        effort: `output_config.effort`; None leaves the model's default (medium on Opus and Haiku 5.5, high on Sonnet
            5.5). The owner's decision.
        dynamic_filtering: Let the model filter the search results in code before it reads them (the tool's default).
            Off: the searches are called directly, quicker and simpler to read.
        cache_instructions: Mark the instructions for the prompt cache.
        max_continuations: How often a paused turn (`pause_turn`) is sent back for the server to go on.
        stops_thinking: Whether a call's model is told not to think (`thinking: disabled`); None, or False for the
            model, is adaptive thinking. The caller supplies the list of models, so that the route has one. A call
            that carries a tool (web search) always thinks (`_stopped`).
    """

    client: anthropic.Anthropic = field(repr=False)
    meter: Meter = field(repr=False)
    max_searches: int = 3
    effort: Effort | None = None
    dynamic_filtering: bool = False
    cache_instructions: bool = True
    max_continuations: int = 2
    stops_thinking: Callable[[str], bool] | None = field(default=None, repr=False)

    def __call__(self, request: HelperRequest[T]) -> HelperAnswer[T]:
        """Send one request to Claude (a `helpers.Run`). Never raises."""
        if request.read_url is not None:
            # Claude's page reader is slice 5 of GH #56; until then an answer could only come from memory (rule 7).
            return HelperAnswer(problem="unreadable", detail="unreadable:not_on_this_provider")
        if request.thinking_level is not None:
            # A Gemini thinking level (ADR-153). Claude's thinking is the route's own (`stops_thinking`, `effort`):
            # dropping the level would run another call than the one asked for, so nothing is sent.
            return HelperAnswer(problem="failed", detail="thinking_level:not_on_this_provider")
        over = time.monotonic() + request.timeout_seconds
        messages: list[dict[str, Any]] = [{"role": "user", "content": request.text}]
        most = request.max_searches or self.max_searches
        try:
            response = self._send(request, messages, over, searches=most)
            searched = ClaudeUsage.of(response).web_search_requests
            for _ in range(self.max_continuations):
                left = most - searched
                if response.stop_reason != "pause_turn" or not _time_for_another(over):
                    break
                if request.web_search and left <= 0:
                    break  # the call's searches are spent: a continuation could only pay for more
                # The paused turn goes back as it came (thinking and encrypted search results included), with nothing
                # after it. A continuation holds only new content, so every paused response stays, in order.
                messages = [*messages, {"role": "assistant", "content": response.content}]
                response = self._send(request, messages, over, searches=left if self.dynamic_filtering else most)
                searched += ClaudeUsage.of(response).web_search_requests
        except Exception as error:  # noqa: BLE001 - rule 4 of `helpers`: a problem, not an exception
            return HelperAnswer(problem="failed", detail=_error_detail(error))
        return _read(request, response)

    def _params(self, request: HelperRequest[Any], messages: list[dict[str, Any]], searches: int) -> dict[str, Any]:
        import anthropic  # noqa: PLC0415

        system: str | list[dict[str, Any]] = request.instructions
        if self.cache_instructions:
            system = [{"type": "text", "text": request.instructions, "cache_control": {"type": "ephemeral"}}]
        output_config: dict[str, Any] = {
            "format": {"type": "json_schema", "schema": anthropic.transform_schema(request.answer)}
        }
        if self.effort is not None:
            output_config["effort"] = self.effort
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_output_tokens,
            "system": system,
            "messages": messages,
            "thinking": {"type": "disabled" if self._stopped(request) else "adaptive"},
            "output_config": output_config,
        }
        if request.web_search:
            tool: dict[str, Any] = {"type": WEB_SEARCH_TOOL, "name": "web_search", "max_uses": searches}
            if not self.dynamic_filtering:
                tool["allowed_callers"] = ["direct"]
            params["tools"] = [tool]
        return params

    def _stopped(self, request: HelperRequest[Any]) -> bool:
        """The route's one rule for a helper call: it thinks when the setting is on (no `stops_thinking`), when its
        model cannot be stopped, or when it carries a tool. With thinking off a model may skip a needed tool call
        when the request also asks for JSON output (the claude-api reference, "Migrating to Claude Haiku 5.5"), and a
        web request that answers from memory without searching is the miss discovery cannot take."""
        if self.stops_thinking is None or request.web_search or request.read_url is not None:
            return False
        return self.stops_thinking(request.model)

    def _send(self, request: HelperRequest[Any], messages: list[dict[str, Any]], over: float, *, searches: int) -> Any:
        """One response, after one more try if the first failed in a way that may pass. Each response is metered.

        `searches` is the search tool's `max_uses` for this request.
        """
        params = self._params(request, messages, searches)
        try:
            response = self.client.messages.create(**params, timeout=max(over - time.monotonic(), 1.0))
        except Exception as error:
            if not may_pass(error) or not _time_for_another(over, after=_PAUSE_SECONDS):
                raise
            time.sleep(_PAUSE_SECONDS)
            if turn_context.is_turn_over():  # the reader may have gone during the pause
                raise
            response = self.client.messages.create(**params, timeout=max(over - time.monotonic(), 1.0))
        self._account(request, response)
        return response

    def _account(self, request: HelperRequest[Any], response: Any) -> None:
        """The usage row and, for a call that could search, the `grounded_search` line. Never raises."""
        usage = ClaudeUsage.of(response)
        model = getattr(response, "model", None) or request.model
        try:
            self.meter(model, usage)
        except Exception as error:  # noqa: BLE001
            logger.warning("usage metering failed for a Claude helper (%s); the turn continues", type(error).__name__)
        if request.web_search:
            try:
                log_grounded_search(
                    requested_model=request.model,
                    model_version=model,
                    search_queries=usage.web_search_requests,
                    grounding_record=_grounding_record(response),
                    caller=f"helper.{request.helper.lower()}",
                )
            except Exception as error:  # noqa: BLE001
                logger.warning("could not log grounded_search for a Claude helper (%s)", type(error).__name__)


def _time_for_another(over: float, *, after: float = 0.0) -> bool:
    return over - time.monotonic() - after >= _WORTH_TRYING_SECONDS and not turn_context.is_turn_over()


def _error_detail(error: BaseException) -> str:
    """The kind of failure in `chat.backend.ErrorKind`'s words, and the status: never the message or the request."""
    kind, status = error_kind(error)
    return f"{kind} {status if status is not None else failure_word(error)}"


def _read(request: HelperRequest[T], response: Any) -> HelperAnswer[T]:
    reason = response.stop_reason
    if reason == "refusal":
        details = getattr(response, "stop_details", None)
        category = getattr(details, "category", None)
        return HelperAnswer(problem="refused", detail=" ".join(filter(None, ("refusal", category))))
    if reason in ("max_tokens", "model_context_window_exceeded"):
        return HelperAnswer(problem="cut_off", detail=reason)
    if reason == "pause_turn":
        return HelperAnswer(problem="failed", detail="pause_turn")
    if reason not in ("end_turn", "stop_sequence"):  # schema_enforcement_failed, tool_use, or one not known yet
        return HelperAnswer(problem="wrong_format", detail=str(reason))
    return _answer_text(request, response.content)


def _answer_text(request: HelperRequest[T], content: Sequence[Any]) -> HelperAnswer[T]:
    """The answer from the text after the last block of another kind: the last block alone, else the run joined."""
    tail: list[str] = []
    for block in reversed(content or []):
        if getattr(block, "type", None) != "text":
            break
        tail.append(block.text)
    tail.reverse()
    if len(tail) > 1:
        last = read_answer(tail[-1], request)
        if last.problem is None:
            return last
    return read_answer("".join(tail), request)


# The turn's helper, while the Claude chat backend's clients are open (`agents/claude_chat.py`). A context variable, so
# that it reaches the threads the turn's tools and helpers run in (they copy the context) and no other turn's.
_turn_helper: ContextVar[ClaudeHelper | None] = ContextVar("claude_turn_helper", default=None)


@contextlib.contextmanager
def serving(helper: ClaudeHelper) -> Iterator[None]:
    """Let the helpers of the search for books ask Claude with `helper` for the length of the block (one turn)."""
    token = _turn_helper.set(helper)
    try:
        yield
    finally:
        _turn_helper.reset(token)


def run(request: HelperRequest[T]) -> HelperAnswer[T]:
    """Claude's `helpers.Run` for `helpers._PROVIDERS`: the turn's own helper, or `failed` when the turn has none.

    Never raises (`ClaudeHelper.__call__` does not), and never builds a client.
    """
    helper = _turn_helper.get()
    if helper is None:
        return HelperAnswer(problem="failed", detail="no Claude client in this turn")
    return helper(request)
