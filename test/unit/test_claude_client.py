"""The pinned async Claude client of the ADK route (GH #190 slice 3, step 1 and 2).

Built on the offline proof's harness (`claude_wire`, PR #395): a real `anthropic.AsyncAnthropic` subclass whose
`httpx2.AsyncClient` sits on a `MockTransport`, handed to ADK's real `AnthropicLlm` and driven through ADK's real
runner. So what is tested is what the SDK actually sends and raises, and what ADK does with it. No request leaves the
process, the key is a fake string, and no production path builds this client (the last section pins that).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import logging
import pickle
import subprocess
import sys
import time
import traceback

import anthropic
import httpx2
import pytest

from agentic_librarian.agents import claude_client, runtime, services
from agentic_librarian.agents.claude_client import ClaudeCallError, make_async_client
from agentic_librarian.core import turn_context
from agentic_librarian.core.user_context import as_user
from test.unit import claude_wire as cw
from test.unit.test_claude_offline_proof import USER
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "no_anthropic_env")

REPLY = "Try The Lantern Keeper."
SECRET = "my sister's divorce, and a cozy book"


@pytest.fixture
def no_anthropic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cw.scrub_anthropic_env(monkeypatch)
    monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 0.0)


@pytest.fixture
def wire() -> cw.ClaudeWire:
    return cw.ClaudeWire()


def _http(handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler), trust_env=False)


def _pinned(wire_or_handler, **options) -> anthropic.AsyncAnthropic:
    handler = wire_or_handler.handle if isinstance(wire_or_handler, cw.ClaudeWire) else wire_or_handler
    return asyncio.run(make_async_client(cw.FAKE_KEY, http_client=_http(handler), **options))


async def _turn(message: str = SECRET) -> str:
    with as_user(USER):
        conversation = await runtime.astart_conversation(user_id=str(USER), runner=runtime.build_runner())
        return await conversation.asend(message)


def _librarian_turn(wire: cw.ClaudeWire, client, monkeypatch: pytest.MonkeyPatch, *script) -> str:
    """One turn in which only the Librarian calls Claude, answered by `script`."""
    cw.seat_claude(monkeypatch, client)
    wire.scripts["Librarian"] = list(script) or [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]
    return asyncio.run(_turn())


def _failed_turn(wire: cw.ClaudeWire, client, monkeypatch: pytest.MonkeyPatch, *script) -> ClaudeCallError:
    with pytest.raises(ClaudeCallError) as caught:
        _librarian_turn(wire, client, monkeypatch, *script)
    return caught.value


def _chain(error: BaseException) -> list[BaseException]:
    """The error and every exception it links to (cause and context, all the way down), each once."""
    seen: list[BaseException] = []
    todo = [error]
    while todo:
        found = todo.pop()
        if found is None or any(found is s for s in seen):
            continue
        seen.append(found)
        todo += [found.__cause__, found.__context__]
    return seen


def _no_sdk_error_behind(error: BaseException) -> bool:
    """ADK re-raises our error inside its own handlers, so the context may hold ADK's errors: never the SDK's."""
    return not [found for found in _chain(error) if isinstance(found, anthropic.APIError | httpx2.HTTPError)]


def _inner(client):
    """The hidden pinned client behind the facade ADK is given; only tests and the checks reach it."""
    return object.__getattribute__(client, "_pinned")


# Objects the walk does not enter: they hold the key by design (the residual named in ADR-139), never an error.
_STOP_TYPES = ("AsyncAnthropic", "AnthropicLlm", "_GuardedMessages", "AsyncMessages", "Runner", "LlmAgent")


def _walk(error: BaseException, *, depth: int = 6) -> list[object]:
    """Every object reachable from an error through its attributes, args, cause and context, and the locals of its
    traceback frames, to `depth` hops: what an error reporter could reach. Clients and models are not entered."""
    seen: dict[int, object] = {}
    todo: list[tuple[object, int]] = [(error, 0)]
    while todo:
        found, hops = todo.pop()
        if id(found) in seen or hops > depth:
            continue
        seen[id(found)] = found
        if any(type(found).__name__ == name or isinstance(found, anthropic.AsyncAnthropic) for name in _STOP_TYPES):
            continue
        nxt: list[object] = []
        if isinstance(found, BaseException):
            nxt += [found.__cause__, found.__context__, *found.args]
            tb = found.__traceback__
            while tb is not None:
                nxt += list(tb.tb_frame.f_locals.values())
                tb = tb.tb_next
        if isinstance(found, dict):
            nxt += list(found.values())
        elif isinstance(found, list | tuple | set | frozenset):
            nxt += list(found)
        elif hasattr(found, "__dict__") and not isinstance(found, type):
            with contextlib.suppress(TypeError):
                nxt += list(vars(found).values())
        todo += [(item, hops + 1) for item in nxt if item is not None]
    return list(seen.values())


def _no_request_reachable(error: BaseException) -> bool:
    """No SDK or HTTP error and no HTTP request anywhere an error reporter could reach from the error."""
    return not [
        found
        for found in _walk(error)
        if isinstance(found, anthropic.APIError | httpx2.HTTPError | httpx2.Request | httpx2.Response)
    ]


def _rendered(error: BaseException) -> str:
    """Everything a careless handler or an error reporter could print about an error, frame locals included."""
    return "\n".join(
        [
            str(error),
            repr(error),
            "".join(traceback.format_exception(error)),
            "".join(traceback.TracebackException.from_exception(error, capture_locals=True).format()),
        ]
    )


# --- 1. The client: our key, our address, the SDK's own headers, whatever the environment holds -------------------


def test_a_turn_on_the_pinned_client_sends_only_our_key_address_and_headers_whatever_the_environment(
    wire: cw.ClaudeWire, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    other_key = "sk-ant-api03-OTHERKEY-from-the-environment"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://elsewhere.example/proxy")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", f"X-From-Env: injected\nAuthorization: Bearer {other_key}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-ENVKEY")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "env-token")
    monkeypatch.setenv("ANTHROPIC_PROFILE", "no-such-profile")
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_PROPAGATION", "true")

    assert _librarian_turn(wire, _pinned(wire), monkeypatch) == REPLY

    (sent,) = wire.sent
    assert sent.url == f"{cw.BASE_URL}/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {cw.FAKE_KEY}"
    assert "x-from-env" not in sent.headers and "x-api-key" not in sent.headers
    assert "traceparent" not in sent.headers
    assert other_key not in str(sent.headers) and "env-token" not in str(sent.headers)
    assert sent.body["model"] == cw.LIBRARIAN_MODEL  # ADK's real request, through the pinned client


def test_the_default_transport_reads_no_proxy_or_tls_setting_from_the_environment(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "someone-elses-ca.pem"))
    monkeypatch.setenv("SSLKEYLOGFILE", str(tmp_path / "keys.log"))

    async def build_and_close() -> tuple[bool, list, object]:
        client = await make_async_client(cw.FAKE_KEY)
        try:
            http = _inner(client)._client
            mounts = [mount for mount in http._mounts.values() if mount is not None]
            return http.trust_env, mounts, http._transport._pool._ssl_context.keylog_filename
        finally:
            await client.close()

    trust_env, proxies, keylog = asyncio.run(build_and_close())

    assert trust_env is False
    assert proxies == []
    assert keylog is None


def test_a_given_http_client_that_trusts_the_environment_is_refused(wire: cw.ClaudeWire) -> None:
    trusting = httpx2.AsyncClient(transport=httpx2.MockTransport(wire.handle))

    with pytest.raises(ValueError, match="trust_env"):
        asyncio.run(make_async_client(cw.FAKE_KEY, http_client=trusting))


def test_a_client_is_never_made_without_an_explicit_key(wire: cw.ClaudeWire) -> None:
    with pytest.raises(ValueError, match="explicit API key"):
        asyncio.run(make_async_client("", http_client=_http(wire.handle)))


@pytest.mark.parametrize("name", ["copy", "with_options", "with_middleware"])
def test_the_client_cannot_be_copied_with_the_environment_merged_back_in(
    wire: cw.ClaudeWire, monkeypatch, name
) -> None:
    """Each of them runs the constructor again, which merges ANTHROPIC_CUSTOM_HEADERS anew."""
    client = _pinned(wire)
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "Authorization: Bearer sk-ant-api03-OTHERKEY")

    with pytest.raises(TypeError, match=name):
        getattr(client, name)()
    asyncio.run(client.close())


_PUBLIC = sorted(name for name in dir(anthropic.AsyncAnthropic) if not name.startswith("_"))
_SHUT = sorted(
    {name for name in _PUBLIC if name not in claude_client.OPEN_ATTRIBUTES}
    | {"api_key", "auth_token", "credentials", "_client", "_custom_query", "_credential_headers", "_post", "_request"}
)


def test_the_allowlist_is_short_and_exactly_what_adk_and_the_turn_use() -> None:
    """`messages` (ADK's one call), `close` and `is_closed` (the turn's), and the two header maps ADK 2.17.1 reads with
    getattr to learn the API version (`_extract_anthropic_version_header`)."""
    assert (
        frozenset({"messages", "close", "is_closed", "default_headers", "_custom_headers"})
        == claude_client.OPEN_ATTRIBUTES
    )


@pytest.mark.parametrize("name", _SHUT)
def test_every_other_attribute_of_the_sdks_client_is_shut(wire: cw.ClaudeWire, name: str) -> None:
    """Every public attribute of `anthropic.AsyncAnthropic` at the installed version (resources such as `files`,
    `skills`, `user_profiles`, `organization`; request methods `post`, `get`, `put`, `patch`, `delete`, `request`,
    `get_api_list`) and the private ones that hold the key or send requests: each raises on the client ADK is given.
    A resource a newer SDK adds is shut too, as it is not on the allowlist."""
    client = _pinned(wire)

    with pytest.raises(TypeError, match="shut"):
        getattr(client, name)
    asyncio.run(client.close())
    assert wire.sent == []


def test_what_adk_reads_is_open_and_holds_no_key(wire: cw.ClaudeWire) -> None:
    client = _pinned(wire)

    headers = client.default_headers
    assert headers["anthropic-version"] == "2026-10-21"
    assert not {name.lower() for name in headers} & {"authorization", "x-api-key"}
    assert client._custom_headers == {}
    assert isinstance(client, anthropic.AsyncAnthropic) and bool(client)  # ADK's `if self.client:` must hold
    assert cw.FAKE_KEY not in repr(client) + str(client) + str(headers)
    asyncio.run(client.close())


@pytest.mark.parametrize("name", ["__dict__", "__getstate__", "__weakref__", "__init__", "__getattribute__"])
def test_no_special_name_hands_out_the_client_behind_the_facade(wire: cw.ClaudeWire, name: str) -> None:
    """`__dict__` would give the pinned client, and its `api_key` the key (the review of the facade)."""
    client = _pinned(wire)

    with pytest.raises(TypeError, match="shut"):
        getattr(client, name)
    with pytest.raises(TypeError):
        vars(client)
    asyncio.run(client.close())


@pytest.mark.parametrize(
    "duplicate", [copy.copy, copy.deepcopy, lambda c: pickle.dumps(c)], ids=["copy", "deepcopy", "pickle"]
)
def test_the_client_cannot_be_copied_by_the_copy_module_or_pickled(wire: cw.ClaudeWire, duplicate) -> None:
    """`copy.copy` would skip the constructor and share the transport and the key with another holder."""
    client = _pinned(wire)

    with pytest.raises(TypeError):
        duplicate(client)
    asyncio.run(client.close())


def _breaks(attribute: str, value: object):
    """An `AsyncAnthropic.__init__` that leaves `attribute` at `value`: a stand-in for an SDK that changed."""

    def install(monkeypatch) -> None:
        original = anthropic.AsyncAnthropic.__init__

        def init(self, *args, **kwargs):
            original(self, *args, **kwargs)
            setattr(self, attribute, value)

        monkeypatch.setattr(anthropic.AsyncAnthropic, "__init__", init)

    return install


@pytest.mark.parametrize(
    ("install", "check"),
    [
        (_breaks("auth_token", "env-token"), "auth_token"),
        (_breaks("credentials", object()), "credentials"),
        (_breaks("_credential_headers", {"X-Profile": "1"}), "credential headers"),
        (_breaks("_custom_headers", {"X-Late": "1"}), "X-Late"),
        (_breaks("api_key", "sk-ant-api03-OTHERKEY"), "Authorization"),
        (_breaks("base_url", "https://elsewhere.example/"), "base_url"),
        (_breaks("_client", httpx2.AsyncClient(trust_env=True)), "trust_env"),
        (_breaks("_custom_query", {"beta": "true"}), "query"),
    ],
)
def test_each_check_after_construction_refuses_a_client_that_fails_it(
    wire: cw.ClaudeWire, monkeypatch, install, check
) -> None:
    install(monkeypatch)
    closed: list[bool] = []

    async def close(self) -> None:
        closed.append(True)

    monkeypatch.setattr(anthropic.AsyncAnthropic, "close", close)
    if check == "X-Late":  # the wipe after construction would undo this break; run the check on what was built
        monkeypatch.setattr(claude_client, "_wipe_environment_headers", lambda client: None)

    with pytest.raises(ValueError, match=check) as raised:
        asyncio.run(make_async_client(cw.FAKE_KEY, http_client=_http(wire.handle)))

    assert cw.FAKE_KEY not in str(raised.value) and cw.FAKE_KEY[:20] not in repr(raised.value)
    assert closed == [True]  # the client that failed is closed, not left open


@pytest.mark.parametrize("name", ["X-Stainless-Leak", "x-stainless-anything"])
def test_a_platform_header_is_allowed_only_by_its_exact_name(wire: cw.ClaudeWire, monkeypatch, name: str) -> None:
    """The SDK's `X-Stainless-*` headers are named one by one; another name under that prefix is refused."""
    original = anthropic.AsyncAnthropic.platform_headers
    monkeypatch.setattr(anthropic.AsyncAnthropic, "platform_headers", lambda self: {**original(self), name: "1"})

    with pytest.raises(ValueError, match=name):
        asyncio.run(make_async_client(cw.FAKE_KEY, http_client=_http(wire.handle)))


def test_nothing_reachable_from_the_open_messages_attribute_holds_the_key(wire: cw.ClaudeWire) -> None:
    """A walk that STARTS at `client.messages` and enters everything it reaches by attribute (no stop types) finds no
    SDK client, resource or HTTP object and no key (the recheck of the facade)."""
    import anthropic.resources.messages as sdk_messages

    client = _pinned(wire)
    guarded = client.messages
    seen: dict[int, object] = {}
    todo: list[object] = [guarded]
    while todo:
        found = todo.pop()
        if id(found) in seen:
            continue
        seen[id(found)] = found
        with contextlib.suppress(TypeError):
            todo += [v for v in vars(found).values() if v is not None]
        for name in ("create", "_create", "_messages", "_seconds"):
            with contextlib.suppress(TypeError, AttributeError):
                todo.append(getattr(found, name))
    reached = list(seen.values())
    assert not [o for o in reached if isinstance(o, anthropic.AsyncAnthropic | sdk_messages.AsyncMessages)]
    assert not [o for o in reached if isinstance(o, httpx2.AsyncClient | httpx2.Request)]
    assert cw.FAKE_KEY not in " ".join(repr(o) for o in reached)
    with pytest.raises(TypeError):
        vars(guarded)
    asyncio.run(client.close())


@pytest.mark.parametrize("name", ["messages", "close", "_pinned", "_guarded", "create", "_create", "anything"])
def test_no_name_can_be_set_or_deleted_on_the_client_or_its_messages(wire: cw.ClaudeWire, name: str) -> None:
    """Setting `messages` to a raw resource would reopen the door (a mutation the review found unkilled)."""
    client = _pinned(wire)
    for target in (client, client.messages):
        with pytest.raises(TypeError):
            setattr(target, name, object())
        with pytest.raises(TypeError):
            delattr(target, name)
    asyncio.run(client.close())


@pytest.mark.parametrize("duplicate", [copy.copy, copy.deepcopy, pickle.dumps], ids=["copy", "deepcopy", "pickle"])
def test_the_guarded_messages_cannot_be_copied(wire: cw.ClaudeWire, duplicate) -> None:
    client = _pinned(wire)

    with pytest.raises(TypeError):
        duplicate(client.messages)
    asyncio.run(client.close())


def test_a_cancellation_during_the_pause_finds_no_sdk_error_in_any_frame(wire: cw.ClaudeWire, monkeypatch) -> None:
    """The reader leaves while the guard waits to try again: the cancellation's frames hold only words."""
    monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 5.0)
    monkeypatch.setattr(claude_client, "_WORTH_TRYING_SECONDS", 0.0)
    wire.scripts["?"] = [cw.error(529, "overloaded_error", "Overloaded")] * 2
    client = _pinned(wire)
    caught: list[BaseException] = []

    async def leave_during_the_pause() -> None:
        task = asyncio.create_task(
            client.messages.create(model=cw.LIBRARIAN_MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}])
        )
        while not wire.sent:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)  # into the pause
        task.cancel()
        try:
            await task
        except asyncio.CancelledError as cancelled:
            caught.append(cancelled)

    asyncio.run(leave_during_the_pause())
    asyncio.run(client.close())

    (cancelled,) = caught
    assert len(wire.sent) == 1
    locals_seen = []
    tb = cancelled.__traceback__
    while tb is not None:
        locals_seen += list(tb.tb_frame.f_locals.values())
        tb = tb.tb_next
    assert locals_seen  # the frames were there to look at
    assert not [v for v in locals_seen if isinstance(v, anthropic.APIError | httpx2.Request | httpx2.Response)]
    assert not _chain_has_sdk(cancelled)


def _chain_has_sdk(error: BaseException) -> bool:
    return bool([e for e in _chain(error) if isinstance(e, anthropic.APIError | httpx2.HTTPError)])


# --- 1b. Logging: nothing on this route writes a key, a request or a response ---------------------------------------


@pytest.mark.parametrize("level", ["debug", "info", "DEBUG"])
def test_the_client_is_refused_while_anthropic_log_is_set(wire: cw.ClaudeWire, monkeypatch, level: str) -> None:
    """`ANTHROPIC_LOG` makes the SDK log at that level and adds a handler of its own (anthropic 2.25.0 `_logs.py`)."""
    monkeypatch.setenv("ANTHROPIC_LOG", level)

    with pytest.raises(ValueError, match="ANTHROPIC_LOG"):
        asyncio.run(make_async_client(cw.FAKE_KEY, http_client=_http(wire.handle)))


def test_at_debug_everywhere_no_request_or_response_content_reaches_the_log(
    wire: cw.ClaudeWire, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """ADK logs every Claude response whole at DEBUG and the SDK every request's options: both are filtered on their
    own loggers, so they hold whatever level or handler an operator sets. The control: DEBUG really was on."""
    for name in ("", "anthropic", "httpx2", "google_adk", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)
    reply_only_in_the_response = "The Lantern Keeper, a quiet book about grief."
    client = _pinned(wire)

    assert (
        _librarian_turn(
            wire, client, monkeypatch, cw.message(cw.text_block(reply_only_in_the_response), usage=cw.usage(1, 1))
        )
        == reply_only_in_the_response
    )

    assert "Sending HTTP Request" in caplog.text  # the SDK's DEBUG lines were captured
    assert "Received response from Claude" in caplog.text  # ADK's INFO line beside the filtered DEBUG one
    assert "Claude response:" not in caplog.text
    assert "Request options" not in caplog.text
    assert reply_only_in_the_response not in caplog.text and SECRET not in caplog.text
    assert cw.FAKE_KEY not in caplog.text


# --- 2. Every error leaves wrapped, classified, and with no way back to the request ------------------------------


@pytest.mark.parametrize(
    ("status", "kind", "message", "details", "expected", "attempts"),
    [
        (401, "authentication_error", "invalid x-api-key", None, "key_invalid", 1),
        (403, "permission_error", "Your API key does not have permission", None, "key_no_permission", 1),
        (402, "billing_error", "Payment required", None, "no_credit", 1),
        (
            400,
            "invalid_request_error",
            "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing.",
            None,
            "no_credit",
            1,
        ),
        (
            400,
            "invalid_request_error",
            "You have reached your specified API usage limits. You will regain access on 2027-01-01.",
            None,
            "spend_limit",
            1,
        ),
        (
            429,
            "rate_limit_error",
            "monthly limit",
            {"error_code": "enforced_spend_limit_reached"},
            "spend_limit",
            1,
        ),
        (400, "invalid_request_error", "messages: roles must alternate", None, "provider_error", 1),
        (429, "rate_limit_error", "Number of request tokens has exceeded your limit.", None, "rate_limited", 2),
        (529, "overloaded_error", "Overloaded", None, "provider_busy", 2),
        (500, "api_error", "Internal server error", None, "provider_error", 2),
    ],
)
def test_each_api_error_reaches_the_turn_wrapped_and_sorted(
    wire: cw.ClaudeWire, monkeypatch, status, kind, message, details, expected, attempts
) -> None:
    body_error = {"type": kind, "message": message, **({"details": details} if details else {})}
    answer = cw.Http(status, {"type": "error", "error": body_error})

    error = _failed_turn(wire, _pinned(wire), monkeypatch, answer, answer)

    assert (error.kind, error.status) == (expected, status)
    assert _no_sdk_error_behind(error)
    assert set(vars(error)) == {"kind", "status", "detail"}
    assert _no_request_reachable(error)
    assert len(wire.sent) == attempts  # one more try for a busy or failing server, none for a refusal
    rendered = _rendered(error)
    assert cw.FAKE_KEY not in rendered and cw.FAKE_KEY[:20] not in rendered
    printed = "\n".join([str(error), repr(error), "".join(traceback.format_exception(error))])
    assert message not in printed  # the API's words can quote the request: only the kind and status leave


def test_a_broken_connection_is_tried_once_more_and_then_wrapped(wire: cw.ClaudeWire, monkeypatch) -> None:
    calls: list[httpx2.Request] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        raise httpx2.ConnectError("connection refused", request=request)

    error = _failed_turn(wire, _pinned(refuse), monkeypatch)

    assert (error.kind, error.status, error.detail) == ("provider_error", None, "unreachable")
    assert len(calls) == 2
    assert _no_sdk_error_behind(error) and cw.FAKE_KEY not in _rendered(error)


def test_a_long_retry_after_is_not_slept(wire: cw.ClaudeWire, monkeypatch) -> None:
    """The SDK would sleep any `retry-after` it is sent, uncapped; the guard's own retry waits its own short pause."""
    busy = cw.error(429, "rate_limit_error", "slow down", {"retry-after": "120"})
    started = time.monotonic()

    error = _failed_turn(wire, _pinned(wire), monkeypatch, busy, busy)

    assert time.monotonic() - started < 5.0
    assert error.kind == "rate_limited" and len(wire.sent) == 2


def test_x_should_retry_false_is_not_tried_again(wire: cw.ClaudeWire, monkeypatch) -> None:
    final = cw.error(529, "overloaded_error", "Overloaded", {"x-should-retry": "false"})

    error = _failed_turn(wire, _pinned(wire), monkeypatch, final, final)

    assert error.kind == "provider_busy" and len(wire.sent) == 1


def test_the_sdk_retries_nothing_itself(wire: cw.ClaudeWire) -> None:
    client = _pinned(wire)

    assert _inner(client).max_retries == 0
    asyncio.run(client.close())


# --- 2b. A deadline for the whole call: the SDK's timeout is per phase, and a server that drips has no limit -------


def _never_answers(sent: list[httpx2.Request]):
    async def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        await asyncio.sleep(60)
        raise AssertionError("the deadline should have ended this request")

    return handle


def test_a_server_that_never_finishes_is_given_up_at_the_calls_deadline(wire: cw.ClaudeWire, monkeypatch) -> None:
    sent: list[httpx2.Request] = []
    started = time.monotonic()

    error = _failed_turn(wire, _pinned(_never_answers(sent), call_seconds=0.3), monkeypatch)

    assert time.monotonic() - started < 3.0
    assert (error.kind, error.status, error.detail) == ("provider_error", None, "deadline")
    assert len(sent) == 1  # no second try: the deadline covers the call, every try included
    assert _no_sdk_error_behind(error)


def test_the_deadline_covers_the_retry_as_well(wire: cw.ClaudeWire, monkeypatch) -> None:
    sent: list[httpx2.Request] = []
    hangs = _never_answers(sent)

    async def busy_then_hang(request: httpx2.Request) -> httpx2.Response:
        if not sent:
            sent.append(request)
            return httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "x"}})
        return await hangs(request)

    monkeypatch.setattr(claude_client, "_WORTH_TRYING_SECONDS", 0.0)
    started = time.monotonic()

    error = _failed_turn(wire, _pinned(busy_then_hang, call_seconds=0.5), monkeypatch)

    assert time.monotonic() - started < 3.0
    assert error.detail == "deadline" and len(sent) == 2


def test_no_second_try_without_the_time_for_an_answer(wire: cw.ClaudeWire, monkeypatch) -> None:
    busy = cw.error(529, "overloaded_error", "Overloaded")

    error = _failed_turn(wire, _pinned(wire, call_seconds=2.0), monkeypatch, busy, busy)

    assert error.kind == "provider_busy" and len(wire.sent) == 1  # 2 s left is under the 3 s worth trying


def test_no_second_try_once_the_turn_is_over(wire: cw.ClaudeWire, monkeypatch) -> None:
    busy = cw.error(529, "overloaded_error", "Overloaded")
    monkeypatch.setattr(turn_context, "is_turn_over", lambda: bool(wire.sent))

    error = _failed_turn(wire, _pinned(wire), monkeypatch, busy, busy)

    assert error.kind == "provider_busy" and len(wire.sent) == 1


def test_each_try_is_given_only_the_time_the_call_has_left(wire: cw.ClaudeWire, monkeypatch) -> None:
    """The SDK's own per-phase timeout is what the call has left: the second try, after a pause, gets less."""
    seen: list[float] = []
    busy = cw.error(529, "overloaded_error", "Overloaded")

    def note_timeout(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.extensions["timeout"]["read"])
        return wire.handle(request)

    monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 0.3)
    monkeypatch.setattr(claude_client, "_WORTH_TRYING_SECONDS", 0.0)
    reply = _librarian_turn(
        wire,
        _pinned(note_timeout, call_seconds=7.0),
        monkeypatch,
        busy,
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    )

    assert reply == REPLY and len(seen) == 2
    assert seen[0] <= 7.0 and seen[1] < seen[0] - 0.25  # less by about the 0.3 s pause


# --- 2c. What the guard refuses before any request -------------------------------------------------------------


def test_a_streamed_request_is_refused_before_it_is_sent(wire: cw.ClaudeWire) -> None:
    """A stream's errors arrive while it is read, past the guard, so the route has none."""
    client = _pinned(wire)

    async def stream() -> None:
        await client.messages.create(
            model=cw.LIBRARIAN_MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}], stream=True
        )

    with pytest.raises(ClaudeCallError) as caught:
        asyncio.run(stream())

    assert caught.value.detail == "stream"
    assert wire.sent == []
    asyncio.run(client.close())


def test_the_error_the_client_raises_has_no_link_at_all(wire: cw.ClaudeWire) -> None:
    """At the client itself, before ADK handles it: neither a cause nor a context."""
    wire.scripts["?"] = [cw.error(401, "authentication_error", "invalid x-api-key")]
    client = _pinned(wire)

    async def call() -> None:
        await client.messages.create(
            model=cw.LIBRARIAN_MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}]
        )

    with pytest.raises(ClaudeCallError) as caught:
        asyncio.run(call())
    asyncio.run(client.close())

    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert caught.value.__traceback__ is not None and caught.value.kind == "key_invalid"
    assert set(vars(caught.value)) == {"kind", "status", "detail"}  # nothing kept beside them, an SDK error least
    assert caught.value.args == ("Claude request failed: key_invalid 401",)
    assert _no_request_reachable(caught.value)


def test_a_closed_client_sends_nothing_and_its_error_is_wrapped(wire: cw.ClaudeWire, monkeypatch) -> None:
    client = _pinned(wire)
    asyncio.run(client.close())

    error = _failed_turn(wire, client, monkeypatch)

    assert error.kind == "provider_error" and wire.sent == []
    assert _no_sdk_error_behind(error)


@pytest.mark.parametrize(
    "option",
    [
        {"extra_headers": {"Authorization": "Bearer sk-ant-api03-OTHERKEY"}},
        {"extra_query": {"beta": "true"}},
        {"extra_body": {"temperature": 0.2}},
        {"timeout": 600},
    ],
    ids=["extra_headers", "extra_query", "extra_body", "timeout"],
)
def test_a_per_request_header_query_body_or_timeout_is_refused_before_it_is_sent(wire: cw.ClaudeWire, option) -> None:
    """Each would get past the pin or the deadline. ADK 2.17.1 sends `extra_body` only with sampling settings, which
    it drops for this API version (2026-10-21), and none of the others."""
    client = _pinned(wire)

    async def call() -> None:
        await client.messages.create(
            model=cw.LIBRARIAN_MODEL, max_tokens=10, messages=[{"role": "user", "content": "x"}], **option
        )

    with pytest.raises(ClaudeCallError) as caught:
        asyncio.run(call())
    asyncio.run(client.close())

    assert caught.value.detail == "refused option" and wire.sent == []


def test_a_programming_error_does_not_look_like_an_outage(wire: cw.ClaudeWire) -> None:
    client = _pinned(wire)

    async def call() -> None:
        await client.messages.create(model=cw.LIBRARIAN_MODEL, max_tokens=10, messages=[], no_such_argument=1)

    with pytest.raises(ClaudeCallError) as caught:
        asyncio.run(call())
    asyncio.run(client.close())

    assert (caught.value.kind, caught.value.detail) == ("provider_error", "internal")


def test_an_sdk_timeout_is_reported_as_the_deadline(wire: cw.ClaudeWire, monkeypatch) -> None:
    def time_out(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("read timed out", request=request)

    error = _failed_turn(wire, _pinned(time_out), monkeypatch)

    assert (error.kind, error.status, error.detail) == ("provider_error", None, "deadline")


def test_the_turn_is_checked_again_after_the_pause(wire: cw.ClaudeWire, monkeypatch) -> None:
    """The reader may leave during the pause before the second try: no second request then."""
    busy = cw.error(529, "overloaded_error", "Overloaded")
    asked: list[bool] = []

    def over() -> bool:
        asked.append(True)
        return len(asked) > 1  # still there when the first try failed, gone after the pause

    monkeypatch.setattr(turn_context, "is_turn_over", over)

    error = _failed_turn(wire, _pinned(wire), monkeypatch, busy, busy)

    assert error.kind == "provider_busy" and len(wire.sent) == 1 and len(asked) >= 2


def test_no_trace_context_is_sent_even_with_a_span_current(wire: cw.ClaudeWire, monkeypatch) -> None:
    """With a real span current, a client with propagation on sends `traceparent` (the control); the pinned one does
    not."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider()
    tracer = provider.get_tracer("test")

    def turn_with(client) -> dict:
        with trace.use_span(tracer.start_span("turn"), end_on_exit=True):
            _librarian_turn(wire, client, monkeypatch)
        return wire.sent[-1].headers

    propagating = cw.claude_client(wire, open_telemetry={"tracer_provider": provider, "traces": True})
    assert "traceparent" in turn_with(propagating)
    assert "traceparent" not in turn_with(_pinned(wire))


# --- 2d. The key, searched for everywhere a turn leaves a trace ---------------------------------------------------


def test_no_key_in_anything_a_turn_on_the_pinned_client_produces(
    wire: cw.ClaudeWire, monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A successful turn and four failed ones, logs at DEBUG everywhere. The key must be in no log record, no repr of
    the client or the model, and no error, rendered with frame locals or not. The positive controls show the search
    would find it: it is on the wire and in the client's own fields."""
    for name in ("", "anthropic", "httpx2", "google_adk", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)
    client = _pinned(wire)
    outputs = [repr(client), str(client)]
    assert _librarian_turn(wire, client, monkeypatch) == REPLY
    for answer in (
        cw.error(401, "authentication_error", "invalid x-api-key"),
        cw.error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
        cw.error(429, "rate_limit_error", "slow down"),
        cw.error(529, "overloaded_error", "Overloaded"),
    ):
        error = _failed_turn(wire, client, monkeypatch, answer, answer)
        logging.getLogger("agentic_librarian.chat.stream").warning("chat turn failed", exc_info=error)
        outputs.append(_rendered(error))
    services_model = services._gemini(cw.LIBRARIAN_MODEL)  # seat_claude's factory: AnthropicLlm round the client
    outputs += [repr(services_model), services_model.model_dump_json()]
    outputs.append(caplog.text + "\n".join(str(record.args) for record in caplog.records))
    asyncio.run(client.close())

    for text in outputs:
        assert cw.FAKE_KEY not in text
        assert "OFFLINE-PROOF-NOT-A-KEY" not in text
    assert all(sent.headers["authorization"] == f"Bearer {cw.FAKE_KEY}" for sent in wire.sent)
    assert cw.FAKE_KEY in str(vars(_inner(client)))  # the residual: never log the hidden client's fields


# --- 3. Production builds none of this -----------------------------------------------------------------------------


def test_the_default_mesh_builds_no_claude_client(monkeypatch) -> None:
    def refuse(*args, **kwargs):
        raise AssertionError("the default configuration must not build a Claude client")

    monkeypatch.setattr(claude_client, "make_async_client", refuse)

    runner = runtime.build_runner()

    librarian = runner.agent
    models = [type(librarian.model).__name__] + [
        type(t.agent.model).__name__ for t in librarian.tools if hasattr(t, "agent")
    ]
    assert set(models) == {"Gemini"}


def test_importing_the_client_module_loads_no_sdk() -> None:
    """A fresh process: importing the module must not import `anthropic`, whose import reads `ANTHROPIC_LOG` and sets
    up the SDK's logging; the SDK is loaded only when a client is made."""
    code = (
        "import sys\n"
        "import agentic_librarian.agents.claude_client\n"
        "assert 'anthropic' not in sys.modules, 'anthropic was imported'\n"
        "print('ok')\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)

    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == "ok"
