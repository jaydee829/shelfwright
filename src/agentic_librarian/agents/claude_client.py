"""The Claude client of the ADK route (GH #190 slice 3, ADR-139): an `AsyncAnthropic` for ADK's `AnthropicLlm`, pinned
like the helper's sync client (`claude_helper.make_client`) and guarded at its one door, `messages.create`.

Not wired: nothing in the app builds it. Production runs every agent on Gemini; this module is imported by tests and,
later, by the Claude route's own code, never at start-up, and it loads the `anthropic` SDK only when a client is made.

What a client from `make_async_client` guarantees (anthropic 2.25.0, google-adk 2.17.1, read in their source and the
documentation of 2026-12-30):

- **Its key, its address, the SDK's own headers.** The same construction and checks as the sync client: an explicit
  key, base address and empty `default_headers`; the headers `ANTHROPIC_CUSTOM_HEADERS` merged in are wiped; then the
  credential, headers, address and transport are checked and the client is closed and refused if one fails. The
  transport is `DefaultAsyncHttpxClient(trust_env=False)`: no proxy, certificate or key-log setting of the process.
- **One door, by allowlist.** ADK is given a facade: an `AsyncAnthropic` instance that is never initialised, whose
  every attribute raises unless it is in `OPEN_ATTRIBUTES` (`messages`, `close`, `is_closed`, and the two header maps
  ADK reads to learn the API version, given without the credential). Behind it a pinned client keeps the SDK's own
  internal paths; that one cannot be copied (`copy`, `with_options`, `with_middleware`, the copy module, pickle).
  `messages.create` refuses per-request `extra_headers`, `extra_query`, `extra_body` and `timeout`.
- **Every error wrapped.** An SDK error holds the request, and the request holds the key in its headers. Whatever
  `messages.create` raises leaves as a `ClaudeCallError` with its kind, status and a word (`deadline`, `unreachable`,
  `internal`) only, raised outside the handler, so it has neither `__cause__` nor `__context__` and no attribute
  that leads back to the original. The API's own message is not kept either: a 400's message can quote the request. ADK chains a rate-limit error (`raise ... from`), so the wrapping has
  to happen inside the client, before ADK sees the error.
- **A deadline for the whole call.** The SDK's timeout is per phase (connect, write, each read), so a server that
  drips bytes has no upper limit. `call_seconds` bounds the call, every try and pause included; each try is also given
  only the time left as its SDK timeout.
- **One retry, capped.** The SDK's own retries are off: they sleep any `retry-after` they are sent, uncapped. A 408,
  409, 429, 5xx or 529, or a broken connection, is tried once more after a short pause of our own, only with time left
  for an answer and while the turn is not over, and not when the server says `x-should-retry: false`.
- **No stream.** A stream's errors arrive while it is read, after `create` has returned and past the guard.
- **Logs.** The client is refused while `ANTHROPIC_LOG` is set (it makes the SDK log at that level and add a handler of
  its own). ADK's DEBUG line with the whole response and the SDK's DEBUG line with the request's options are filtered on
  their own loggers, so they hold whatever level an operator sets.

What it does not guarantee:

- The hidden pinned client's fields hold the key (`api_key`, its headers); never log it.
- A retry after a 5xx, or after a connection dropped once the request was sent, can be billed twice.
- A `CancelledError` from outside (the reader leaving) is not wrapped: its traceback's frames hold the SDK's httpx
  request, whose `.headers` hold the key (their repr hides them). Nothing here logs a cancellation's frames.
- The SDK's own DEBUG record "Encountered Exception" carries the request object; the SDK logs at DEBUG only when
  asked (`ANTHROPIC_LOG` is refused, and production does not run at DEBUG).
- `ClaudeCallError`'s own traceback frame holds `params`, the reader's words: its attributes hold nothing of them. Debug logging elsewhere (ADK's request logs of any model) carries readers' words: production never
runs at DEBUG. `SSLKEYLOGFILE` is ignored by this client but honoured by Gemini's: it is never set in production.
Those are operator rules, not checks.

One client per turn, closed when the turn ends (`await client.close()`), never shared between readers: the caller's
part, built in the next step of slice 3.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, NoReturn

from agentic_librarian.chat.backend import ErrorKind
from agentic_librarian.core import claude_models, turn_context
from agentic_librarian.core.provider_errors import status_code_of

if TYPE_CHECKING:  # the SDK is imported when a client is made, never at start-up
    import anthropic
    import httpx2

logger = logging.getLogger(__name__)

ANTHROPIC_API_URL = "https://api.anthropic.com"
LOG_SETTING = claude_models.LOG_SETTING

# One more try, soon, and only with time for an answer to come (as `claude_helper` and `gemini_helper`).
_PAUSE_SECONDS = 0.5
_WORTH_TRYING_SECONDS = 3.0
_RETRYABLE_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504, 529})

# The SDK's own headers (anthropic 2.25.0), compared case-insensitively and by their exact names, its platform
# headers too: a header the SDK adds under a new name fails the check until it is read and added here.
_ALLOWED_HEADERS = frozenset(
    {
        "accept",
        "content-type",
        "user-agent",
        "anthropic-version",
        "authorization",
        "x-stainless-arch",
        "x-stainless-async",
        "x-stainless-lang",
        "x-stainless-os",
        "x-stainless-package-version",
        "x-stainless-runtime",
        "x-stainless-runtime-version",
    }
)
# What the client ADK is given opens; every other attribute raises. `messages` is ADK's one call, `close` and
# `is_closed` the turn's; ADK 2.17.1 reads the two header maps with getattr to learn the API version
# (`models/anthropic_llm.py`, `_extract_anthropic_version_header`), and is given them without the credential.
OPEN_ATTRIBUTES = frozenset({"messages", "close", "is_closed", "default_headers", "_custom_headers"})
# The special names Python itself reads on an instance: `isinstance` (`__class__`), printing and comparing, `async with`,
# and the copy module and pickle, which this class answers by raising. `__dict__` and `__getstate__` stay shut: they
# would hand out the pinned client behind the facade.
_OPEN_DUNDERS = frozenset(
    {
        "__class__",
        "__repr__",
        "__str__",
        "__eq__",
        "__ne__",
        "__hash__",
        "__aenter__",
        "__aexit__",
        "__copy__",
        "__deepcopy__",
        "__reduce_ex__",
        "__reduce__",
    }
)
# Per-request options that would get past the pin (headers, query), add to the body, or replace the deadline.
# ADK 2.17.1 sends `extra_body` only with sampling settings, which it drops for this API version, and none of the rest.
_REFUSED_OPTIONS = frozenset({"extra_headers", "extra_query", "extra_body", "timeout"})

_ERROR_KINDS: dict[int, ErrorKind] = {
    401: "key_invalid",
    402: "no_credit",
    403: "key_no_permission",
    429: "rate_limited",
    503: "provider_busy",
    529: "provider_busy",
}
# `error.details.error_code` (anthropic 2.25.0 `types/shared/*_details.py`; the API's error reference).
_SPEND_LIMIT_CODES = frozenset(
    {"enforced_spend_limit_reached", "contract_spend_limit_reached", "linked_organization_spend_limit_reached"}
)
_NO_CREDIT_CODES = frozenset({"linked_organization_billing_unavailable"})
# Two 400s have no code of their own. The API's documentation says a spend limit the account set returns a 400; a spent
# credit balance is a 400 too (seen on the API, written in the spec's appendix C as the message alone). The SDK warns
# that messages may change, so these are matched by their opening words only, and anything else is `provider_error`.
_SPEND_LIMIT_WORDS = "you have reached your specified api usage limits"
_NO_CREDIT_WORDS = "your credit balance is too low"


def error_kind(error: BaseException) -> tuple[ErrorKind, int | None]:
    """The kind of a failed Claude request in `chat.backend.ErrorKind`'s words, and its HTTP status.

    Reads the status, `error.type`, `error.details.error_code` and the opening words of the API's message; never
    returns any of the message.

    Args:
        error: What the SDK raised.

    Returns:
        The kind and the status; the status is None when the request got no answer (`provider_error`).
    """
    status = status_code_of(error)
    if status is None:
        return "provider_error", None
    code = getattr(error, "error_code", None)
    words = str(getattr(error, "api_message", None) or "").strip().lower()
    if code in _SPEND_LIMIT_CODES or words.startswith(_SPEND_LIMIT_WORDS):
        return "spend_limit", status
    if (
        code in _NO_CREDIT_CODES
        or getattr(error, "type", None) == "billing_error"
        or words.startswith(_NO_CREDIT_WORDS)
    ):
        return "no_credit", status
    return _ERROR_KINDS.get(status, "provider_error"), status


class ClaudeCallError(Exception):
    """A Claude request that failed, with nothing in it that could hold the key or the reader's words.

    Attributes:
        kind: One of `chat.backend.ERROR_KINDS`.
        status: The HTTP status, None when no answer came.
        detail: A word for a failure without a status (`unreachable`, `deadline`, `stream`), else empty.
    """

    def __init__(self, kind: ErrorKind, status: int | None = None, detail: str = "") -> None:
        """Creates the error.

        Args:
            kind: The kind of failure.
            status: The HTTP status, if an answer came.
            detail: A word for a failure without a status.
        """
        words = " ".join(str(part) for part in (kind, status, detail) if part not in (None, ""))
        super().__init__(f"Claude request failed: {words}")
        self.kind: ErrorKind = kind
        self.status = status
        self.detail = detail

    def __repr__(self) -> str:
        return f"ClaudeCallError(kind={self.kind!r}, status={self.status!r}, detail={self.detail!r})"


async def make_async_client(
    api_key: str,
    *,
    base_url: str = ANTHROPIC_API_URL,
    call_seconds: float = 60.0,
    http_client: httpx2.AsyncClient | None = None,
) -> anthropic.AsyncAnthropic:
    """A pinned and guarded `AsyncAnthropic` for ADK's `AnthropicLlm(client=...)`; the module's description says what
    it guarantees.

    The key is an argument, never read here from the environment or a setting: the caller decides whose key pays (the
    app's from server configuration now; a reader's own key, GH #192, later, through the same argument).

    Args:
        api_key: The key that pays. Never empty.
        base_url: Where requests go.
        call_seconds: The deadline of one model call, every try included.
        http_client: An `httpx2.AsyncClient` with `trust_env=False`, for tests (a mock transport).

    Returns:
        The client. The caller closes it (`await client.close()`) when the turn is over, and hands it to no other turn.

    Raises:
        ValueError: When the key is empty, `ANTHROPIC_LOG` is set, the given HTTP client trusts the environment, or the
            client built fails a check. The message never holds the key.
    """
    if not api_key:
        raise ValueError("a Claude client needs an explicit API key")
    refuse_sdk_logging()
    if http_client is not None and http_client.trust_env is not False:
        raise ValueError("the HTTP client must not read the environment: build it with trust_env=False")
    import anthropic  # noqa: PLC0415 - lazily: the service does not load the SDK until a Claude client is made

    client = _pinned_async_class()(
        api_key=api_key,
        base_url=base_url,
        default_headers={},
        max_retries=0,
        timeout=call_seconds,
        open_telemetry={"traces": False, "propagation": False},
        http_client=http_client if http_client is not None else anthropic.DefaultAsyncHttpxClient(trust_env=False),
    )
    _wipe_environment_headers(client)
    try:
        check_pinned(client, api_key=api_key, base_url=base_url)
    except BaseException:
        await client.close()
        raise
    keep_contents_out_of_the_logs()
    return _facade(client, call_seconds=call_seconds)


def refuse_sdk_logging() -> None:
    """Refuse to build a Claude client while `ANTHROPIC_LOG` is set: the SDK would log at that level with a handler of
    its own (anthropic 2.25.0 `_utils/_logs.py`). Shared by the async client and the helper's sync one.

    Raises:
        ValueError: When it is set to anything.
    """
    if os.environ.get(LOG_SETTING):
        raise ValueError(f"{LOG_SETTING} is set: the SDK would log this route's requests; unset it")


def _wipe_environment_headers(client: Any) -> None:
    # ANTHROPIC_CUSTOM_HEADERS is merged in by the constructor even under explicit headers, and an Authorization line
    # there replaces the key (anthropic 2.25.0 `_client.py`): emptying the merged headers is the one way to drop it.
    client._custom_headers = {}  # noqa: SLF001


def check_pinned(client: Any, *, api_key: str, base_url: str) -> None:
    """Raise `ValueError` when a client could send anything but our key, our address and the SDK's own headers.

    For the sync and the async client alike. Reads private fields of anthropic 2.25.0 (`_client.py`,
    `_base_client.py`): a newer SDK that renames one fails here, which is the safe way to fail.

    Args:
        client: An `Anthropic` or `AsyncAnthropic`, just built.
        api_key: The key it must carry.
        base_url: The address it must send to.

    Raises:
        ValueError: Naming the check that failed; never the key.
    """
    if client.auth_token is not None:
        raise ValueError("the Claude client has an auth_token besides its key")
    if client.credentials is not None:
        raise ValueError("the Claude client has credentials besides its key")
    if client._credential_headers:  # noqa: SLF001
        raise ValueError("the Claude client has credential headers from a profile or config")
    headers = client.default_headers
    extra = sorted(name for name in headers if name.lower() not in _ALLOWED_HEADERS)
    if extra:
        raise ValueError(f"the Claude client would send headers it should not: {', '.join(extra)}")
    authorization = [value for name, value in headers.items() if name.lower() == "authorization"]
    if authorization != [f"Bearer {api_key}"]:
        raise ValueError("the Claude client's Authorization header is not its own key")
    if client.default_query:
        raise ValueError("the Claude client would send a query string with every request")
    if str(client.base_url).rstrip("/") != base_url.rstrip("/"):
        raise ValueError("the Claude client's base_url is not the address it was given")
    if client._client.trust_env is not False:  # noqa: SLF001
        raise ValueError("the Claude client's transport reads the environment (trust_env)")


class _DropsContents(logging.Filter):
    """Drops a log line that holds a request's options (the reader's words) or a whole response."""

    def __init__(self, opening: str) -> None:
        super().__init__()
        self.opening = opening

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.msg).startswith(self.opening)


# The SDK's DEBUG dump of each request (anthropic 2.25.0 `_base_client.py`), and ADK's DEBUG dump of each Claude
# response (google-adk 2.17.1 `models/anthropic_llm.py`, `message_to_generate_content_response`).
_FILTERS = {
    "anthropic._base_client": _DropsContents("Request options"),
    "google_adk.google.adk.models.anthropic_llm": _DropsContents("Claude response"),
}


def keep_contents_out_of_the_logs() -> None:
    """Put the filters on the SDK's and ADK's own loggers, once; they hold whatever handlers are configured."""
    for name, drops in _FILTERS.items():
        named = logging.getLogger(name)
        if drops not in named.filters:
            named.addFilter(drops)


@functools.cache
def _pinned_async_class() -> type[anthropic.AsyncAnthropic]:
    """`anthropic.AsyncAnthropic` that cannot be copied: the hidden client behind the facade."""
    import anthropic  # noqa: PLC0415

    copying = "it would merge ANTHROPIC_CUSTOM_HEADERS anew; build another client with make_async_client"

    class PinnedAsyncAnthropic(anthropic.AsyncAnthropic):
        def copy(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise TypeError(f"copy() {copying}")

        def with_options(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise TypeError(f"with_options() {copying}")

        def with_middleware(self, *args: Any, **kwargs: Any) -> NoReturn:
            raise TypeError(f"with_middleware() {copying}")

        def __copy__(self) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be copied")

        def __deepcopy__(self, memo: Any) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be copied")

        def __reduce_ex__(self, protocol: Any) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be pickled")

    return PinnedAsyncAnthropic


def _facade(pinned: Any, *, call_seconds: float) -> anthropic.AsyncAnthropic:
    """The client ADK is given: an `AsyncAnthropic` (ADK's field takes nothing else) that is never initialised and
    opens only `OPEN_ATTRIBUTES`, over the pinned client, which keeps every internal path the SDK needs."""
    from anthropic.resources.messages import AsyncMessages  # noqa: PLC0415

    facade = object.__new__(_facade_class())
    object.__setattr__(facade, "_pinned", pinned)
    object.__setattr__(facade, "_guarded", _GuardedMessages(AsyncMessages(pinned), seconds=call_seconds))
    return facade


def is_guarded(client: object) -> bool:
    """Whether `client` is the guarded facade `make_async_client` returns (and so not None, nor a plain client).

    Args:
        client: What is about to be handed to ADK.

    Returns:
        True only for the facade.
    """
    return type(client) is _facade_class()


@functools.cache
def _facade_class() -> type[anthropic.AsyncAnthropic]:
    import anthropic  # noqa: PLC0415

    class GuardedAsyncAnthropic(anthropic.AsyncAnthropic):
        """See `_facade`. Every name raises unless it is in `OPEN_ATTRIBUTES` or `_OPEN_DUNDERS`.

        A guard against careless use, not against code set on reaching the key: `object.__getattribute__` still
        reads the pinned client. ADK is trusted code.
        """

        def __getattribute__(self, name: str) -> Any:
            if name in OPEN_ATTRIBUTES or name in _OPEN_DUNDERS:
                return object.__getattribute__(self, name)
            raise TypeError(f"{name} is shut on the pinned Claude client: only {sorted(OPEN_ATTRIBUTES)} are open")

        def __setattr__(self, name: str, value: Any) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be changed")

        def __delattr__(self, name: str) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be changed")

        def __repr__(self) -> str:
            return "<pinned Claude client>"

        def __copy__(self) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be copied")

        def __deepcopy__(self, memo: Any) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be copied")

        def __reduce_ex__(self, protocol: Any) -> NoReturn:
            raise TypeError("the pinned Claude client cannot be pickled")

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *exc: object) -> None:
            await self.close()

        @property
        def messages(self) -> Any:
            return object.__getattribute__(self, "_guarded")

        async def close(self) -> None:
            await object.__getattribute__(self, "_pinned").close()

        def is_closed(self) -> bool:
            return object.__getattribute__(self, "_pinned").is_closed()

        @property
        def default_headers(self) -> dict[str, Any]:
            headers = object.__getattribute__(self, "_pinned").default_headers
            return {
                name: value for name, value in headers.items() if name.lower() not in ("authorization", "x-api-key")
            }

        @property
        def _custom_headers(self) -> dict[str, str]:
            return {}

    return GuardedAsyncAnthropic


class _GuardedMessages:
    """`messages.create` with the deadline, the one retry and the wrapping; nothing else is reachable.

    The SDK's resource (which holds the pinned client, and so the key) lives only in the closure of `create`: the
    object has no `__dict__`, every name but `create` and the special names Python reads raises, nothing can be set or
    deleted, and it cannot be copied or pickled. Like the facade, a guard against careless use: code set on it can
    still read a function's closure.
    """

    __slots__ = ("_create", "_seconds")

    def __init__(self, messages: Any, *, seconds: float) -> None:
        object.__setattr__(self, "_create", _guarded_create(messages, seconds))
        object.__setattr__(self, "_seconds", seconds)

    def __getattribute__(self, name: str) -> Any:
        if name == "create":
            return object.__getattribute__(self, "_create")
        if name in _OPEN_DUNDERS:
            return object.__getattribute__(self, name)
        raise TypeError(f"{name} is shut on the guarded Claude messages: only create is open")

    def __setattr__(self, name: str, value: Any) -> NoReturn:
        raise TypeError("the guarded Claude messages cannot be changed")

    def __delattr__(self, name: str) -> NoReturn:
        raise TypeError("the guarded Claude messages cannot be changed")

    def __repr__(self) -> str:
        return f"<guarded Claude messages, {object.__getattribute__(self, '_seconds'):g} s a call>"

    def __copy__(self) -> NoReturn:
        raise TypeError("the guarded Claude messages cannot be copied")

    def __deepcopy__(self, memo: Any) -> NoReturn:
        raise TypeError("the guarded Claude messages cannot be copied")

    def __reduce_ex__(self, protocol: Any) -> NoReturn:
        raise TypeError("the guarded Claude messages cannot be pickled")


def _guarded_create(messages: Any, seconds: float) -> Callable[..., Awaitable[Any]]:
    """The guarded `create` over `messages` (an `AsyncMessages`), which only this closure holds."""

    async def tries(params: dict[str, Any], over: float) -> Any:
        try:
            return await messages.create(**params, timeout=max(over - time.monotonic(), 0.1))
        except Exception as error:
            if not may_pass(error) or not _time_for_another(over):
                raise
            kind, status = error_kind(error)
            # Only words cross the pause: a cancellation during it must find no SDK error (which holds the request,
            # and the request the key) in this frame's locals.
            first = ClaudeCallError(kind, status, "" if status is not None else failure_word(error))
        await asyncio.sleep(_PAUSE_SECONDS)
        if turn_context.is_turn_over():  # the reader may have gone during the pause
            raise first
        return await messages.create(**params, timeout=max(over - time.monotonic(), 0.1))

    async def create(**params: Any) -> Any:
        """`AsyncMessages.create`, never longer than the call's deadline; raises only `ClaudeCallError`.

        Raises:
            ClaudeCallError: For every failure, with no link to what the SDK raised.
        """
        if params.get("stream"):
            raise ClaudeCallError("provider_error", detail="stream")
        if _REFUSED_OPTIONS & params.keys():
            raise ClaudeCallError("provider_error", detail="refused option")
        failure: ClaudeCallError | None = None
        try:
            async with asyncio.timeout(seconds):
                return await tries(params, time.monotonic() + seconds)
        except TimeoutError:
            failure = ClaudeCallError("provider_error", detail="deadline")
        except ClaudeCallError as ours:
            failure = ClaudeCallError(ours.kind, ours.status, ours.detail)
        except Exception as error:  # noqa: BLE001 - every SDK error is wrapped
            kind, status = error_kind(error)
            failure = ClaudeCallError(kind, status, "" if status is not None else failure_word(error))
        # Raised here, outside the handler, so that the new error has no __context__ that leads to the SDK's.
        raise failure

    return create


def _time_for_another(over: float) -> bool:
    return over - time.monotonic() - _PAUSE_SECONDS >= _WORTH_TRYING_SECONDS and not turn_context.is_turn_over()


def failure_word(error: BaseException) -> str:
    """A word for a failure that has no HTTP status: `deadline` (the SDK's timeout), `unreachable` (the network) or
    `internal` (anything else: a programming error must not look like an outage)."""
    import anthropic  # noqa: PLC0415

    if isinstance(error, anthropic.APITimeoutError | TimeoutError):
        return "deadline"
    if isinstance(error, anthropic.APIConnectionError | ConnectionError):
        return "unreachable"
    return "internal"


def may_pass(error: BaseException) -> bool:
    """Whether a failed request may succeed if sent again: a busy or failing server, or the network; never when the
    server says `x-should-retry: false`, nor a spend limit or spent credit. Shared with the helper.

    Args:
        error: What the SDK raised.

    Returns:
        Whether one more try is worth it.
    """
    import anthropic  # noqa: PLC0415

    response = getattr(error, "response", None)
    if response is not None and response.headers.get("x-should-retry", "").lower() == "false":
        return False
    kind, status = error_kind(error)
    if kind in ("spend_limit", "no_credit"):  # a 429 at the tier's monthly cap does not pass by waiting
        return False
    if status is not None:
        return status in _RETRYABLE_STATUSES
    return isinstance(error, anthropic.APIConnectionError | ConnectionError | TimeoutError)
