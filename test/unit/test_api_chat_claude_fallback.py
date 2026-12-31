"""The web chat's Claude route when it fails (GH #190, ADR-148): a failure before any tool stops the turn and offers the
standard model; no other model answers unless the reader asks for it on a turn of its own.

Through the real endpoint, `chat.turn.run_turn`, `chat.stream` and the registry's backends: Gemini's on scripted models
(`conformance_gemini`), Claude's (`ClaudeWebChatBackend`) on the fake Claude API at the HTTP wire. The line the design
draws is still "has any tool run": before it, an offered kind ends the turn with an `error` event that carries the kind
and `"offer": "standard_model"`; after it, or for a refusal, the turn ends with its kind and no offer. The reader's
choice comes back as a new request with `standard_model: true`, which runs on Gemini's route from the start. Every
turn of an allow-listed account writes one `chat_route` line on stdout. No request leaves the process; the key is a
fake string.
"""

# ruff: noqa: F811 - the fixtures `client`, `mesh` and `opened` are imported from the slice-1 tests and taken as
# test arguments, which ruff reads as redefinitions.
from __future__ import annotations

import asyncio
import functools
import json
import logging
import threading
import traceback
from uuid import uuid4

import httpx2
import pytest

from agentic_librarian.agents import claude_chat, claude_client, services
from agentic_librarian.chat import routing, stream
from agentic_librarian.chat import turn as chat_turn
from agentic_librarian.chat.backend import ERROR_KINDS, GEMINI_APP_ROUTE, ChatBackendError
from agentic_librarian.chat.transcript import AnsweredBy, TurnContext
from agentic_librarian.core import claude_models, search_log
from test.unit import claude_wire as cw
from test.unit.adk_scripted import row_tuples
from test.unit.chat_conformance import CONVERSATION, REPLY, USER, CallTools, Fail, Reply
from test.unit.test_api_chat_claude_route import (
    KEY,
    KEY_MARK,
    OTHER,
    _allow,
    _client,
    _walk_error,
    built,  # noqa: F401 - a fixture, read with `request.getfixturevalue`
    claude_ready,  # noqa: F401 - a fixture, used by pytestmark
    client,  # noqa: F401 - a fixture
    mesh,  # noqa: F401 - a fixture
    opened,  # noqa: F401 - a fixture
)
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_ready")

FAILED = "The Librarian hit a problem. Please try again."
# The reader's words, recognisable: they may be stored and sent to the model, and must reach nothing else.
PHRASE = "my-sisters-divorce-CANARY-PHRASE-41c7"
MESSAGE = f"Something gentle after {PHRASE}?"
OFFER = "standard_model"
NOT_PASSED = "not passed"  # what the transcript fake records for a reply stored without `answered_by`

# Each Claude failure as the API sends it, how many of them the client's one retry consumes, and its kind.
FAILURES: dict[str, tuple[list[cw.Http], str]] = {
    "key_invalid": ([cw.error(401, "authentication_error", f"invalid x-api-key {KEY}")], "key_invalid"),
    "key_no_permission": ([cw.error(403, "permission_error", "not allowed")], "key_no_permission"),
    "no_credit": (
        [cw.error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API.")],
        "no_credit",
    ),
    "no_credit_402": ([cw.error(402, "billing_error", "billing")], "no_credit"),
    "spend_limit": (
        [cw.error(400, "invalid_request_error", "You have reached your specified API usage limits.")],
        "spend_limit",
    ),
    "rate_limited": ([cw.error(429, "rate_limit_error", "slow down")] * 2, "rate_limited"),
    "provider_busy": ([cw.error(529, "overloaded_error", "overloaded")] * 2, "provider_busy"),
    "provider_error": ([cw.error(500, "api_error", "boom")] * 2, "provider_error"),
}


def frames_of(body: str) -> list[tuple[str, dict]]:
    """The SSE frames as `(event, data)` pairs, in order."""
    out = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def route_lines(capsys) -> list[dict]:
    """The `chat_route` lines written on stdout since the last read; any other output is left out."""
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return [line for line in out if line.get("message") == search_log.CHAT_ROUTE]


class Wire:
    """The fake Claude API for these tests: the Librarian's script (`claude_wire`), with an async handler for ADK's
    client so that a step can wait (a slow model) without blocking the event loop."""

    def __init__(self) -> None:
        self.claude = cw.ClaudeWire()
        self.slow_seconds: float = 0.0

    async def handle_async(self, request: httpx2.Request) -> httpx2.Response:
        if self.slow_seconds:
            await asyncio.sleep(self.slow_seconds)
        return self.claude.handle(request)

    def seat(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import anthropic

        async_transport = httpx2.MockTransport(self.handle_async)
        sync_transport = httpx2.MockTransport(self.claude.handle)
        monkeypatch.setattr(
            anthropic,
            "DefaultAsyncHttpxClient",
            lambda **_kw: httpx2.AsyncClient(transport=async_transport, trust_env=False),
        )
        monkeypatch.setattr(
            anthropic, "DefaultHttpxClient", lambda **_kw: httpx2.Client(transport=sync_transport, trust_env=False)
        )


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    made = Wire()
    made.seat(monkeypatch)
    _allow(monkeypatch, USER)
    return made


def _tool_then(wire: Wire, failure: list[cw.Http]) -> None:
    """The Librarian calls a tool (which writes, as far as the turn knows), then its next model call fails."""
    wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        *failure,
    ]


def _gemini_answers(mesh) -> None:
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])


def _send(client, body: dict) -> str:
    answer = client.post("/api/chat", json=body)
    assert answer.status_code == 200, answer.text
    return answer.text


def _post(client, message: str = MESSAGE) -> str:
    return _send(client, {"message": message})


def _choose_standard(client, reason: object = "key_invalid", **more: object) -> str:
    return _send(client, {"message": MESSAGE, "standard_model": True, "standard_model_reason": reason, **more})


def _stopped(frames: list[tuple[str, dict]], kind: str, *, offer: bool) -> None:
    """The turn ended with exactly one error event, its kind, the offer or none, and no reply."""
    expected = {"detail": FAILED, "kind": kind, **({"offer": OFFER} if offer else {})}
    assert frames[-1] == ("error", expected)
    events = [event for event, _ in frames]
    assert events.count("error") == 1
    assert not {"text", "done", "answered_by", "notice", "recommendations"} & set(events)


# --- 1. After a tool ran: the turn stops with its kind and offers nothing --------------------------------------------


@pytest.mark.parametrize("name", list(FAILURES))
def test_a_failure_after_a_tool_ran_stops_with_its_kind_offers_nothing_and_never_opens_gemini(
    client, mesh, opened, wire: Wire, capsys, name: str
) -> None:
    failure, kind = FAILURES[name]
    _tool_then(wire, failure)
    _gemini_answers(mesh)  # there to be taken, were Gemini opened
    capsys.readouterr()

    frames = frames_of(_post(client))

    _stopped(frames, kind, offer=False)
    assert [route.provider for route in opened.routes] == ["claude"]
    assert mesh.received() == []  # no Gemini model was asked
    assert mesh.stored == []  # nothing stored, so nothing stored twice and no turn counted
    assert len(mesh.tool_seen["recall_pitches"]) == 1  # the tool ran once and was not run again
    assert not wire.claude.leftovers()
    assert all(r.vendor == "anthropic" for r in mesh.rows) and len(mesh.rows) == 1  # the one billed call
    assert route_lines(capsys) == [
        {
            "severity": "WARNING",
            "message": "chat_route",
            "provider": "anthropic",
            "why": "allow_listed",
            "outcome": "stopped",
            "kind": kind,
            "offered": False,
        }
    ]


# --- 2. Before any tool: the turn stops, says its kind and offers the standard model ------------------------------


@pytest.mark.parametrize("name", list(FAILURES))
def test_a_failure_before_any_tool_stops_and_offers_the_standard_model_and_no_other_model_answers(
    client, mesh, opened, wire: Wire, capsys, name: str
) -> None:
    failure, kind = FAILURES[name]
    wire.claude.scripts["Librarian"] = list(failure)
    _gemini_answers(mesh)
    capsys.readouterr()

    body = _post(client)
    frames = frames_of(body)

    _stopped(frames, kind, offer=True)
    assert frames[0][0] == "conversation"
    assert [route.provider for route in opened.routes] == ["claude"]  # one backend, never Gemini's
    assert mesh.received() == []  # no Gemini model was asked
    assert mesh.stored == [] and mesh.stored.answered_by == []  # no reader message, no reply: no turn counted
    assert [r for r in mesh.rows if r.vendor == "gemini"] == []  # no second model's usage row
    assert not wire.claude.leftovers()
    assert "notice" not in body
    assert route_lines(capsys) == [
        {
            "severity": "WARNING",
            "message": "chat_route",
            "provider": "anthropic",
            "why": "allow_listed",
            "outcome": "stopped",
            "kind": kind,
            "offered": True,
        }
    ]


@pytest.mark.parametrize("where", ["client_build", "open"])
def test_a_route_that_cannot_start_stops_as_unavailable_with_the_offer(
    client, mesh, opened, wire: Wire, monkeypatch, where: str
) -> None:
    if where == "client_build":

        async def refused(*_args, **_kwargs):
            raise ValueError("ANTHROPIC_LOG is set: the SDK would log this route's requests; unset it")

        monkeypatch.setattr(claude_client, "make_async_client", refused)
    else:

        def refused_plan(_chosen):
            raise ValueError("CLAUDE_MAX_OUTPUT_TOKENS=1 leaves the answer too little room")

        monkeypatch.setattr(claude_chat, "thinking_plan", refused_plan)
    _gemini_answers(mesh)

    body = _post(client)

    _stopped(frames_of(body), "unavailable", offer=True)
    assert [route.provider for route in opened.routes] == ["claude"]
    assert wire.claude.sent == [] and mesh.received() == [] and mesh.stored == []
    assert "ANTHROPIC_LOG" not in body and "CLAUDE_MAX_OUTPUT_TOKENS" not in body


def test_a_refusal_by_the_librarians_model_stops_as_refused_with_no_offer(client, mesh, opened, wire: Wire) -> None:
    """Claude's own refusal is not offered to another model: that would route around the refusal."""
    wire.claude.scripts["Librarian"] = [cw.message(usage=cw.usage(10, 0), stop_reason="refusal")]
    _gemini_answers(mesh)

    frames = frames_of(_post(client))

    _stopped(frames, "refused", offer=False)
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.stored == [] and mesh.received() == []


# --- 3. The reader's choice: a new request, on Gemini from the start ----------------------------------------------


@pytest.mark.parametrize("kind", sorted(chat_turn.OFFER_KINDS))
def test_answer_with_the_standard_model_runs_on_gemini_from_the_start_and_stores_who_answered_and_why(
    client, mesh, opened, wire: Wire, capsys, kind: str
) -> None:
    wire.claude.scripts["Librarian"] = [cw.message(cw.text_block("Claude must not answer"), usage=cw.usage(1, 1))]
    _gemini_answers(mesh)
    capsys.readouterr()

    frames = frames_of(_choose_standard(client, kind))

    expected = AnsweredBy("gemini", services.model_for("librarian"), "app", kind)
    assert [f for f in frames if f[0] != "activity"][1:] == [
        ("text", {"text": REPLY}),
        ("answered_by", expected.as_dict()),
        ("done", {}),
    ]
    assert opened.routes == [GEMINI_APP_ROUTE]  # one backend, Gemini's
    assert opened.plans[-1].unavailable is None and opened.plans[-1].chosen_standard == kind
    assert wire.claude.sent == []  # Claude was never asked
    # One reader message and one reply: one ordinary turn against the daily limit.
    assert [(role, content) for _c, role, content, _t in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]
    assert mesh.stored.answered_by == [expected]
    assert {(r.vendor, r.key_source) for r in mesh.rows} == {("gemini", "app")}
    assert route_lines(capsys) == [
        {
            "severity": "INFO",
            "message": "chat_route",
            "provider": "gemini",
            "why": "chosen_standard",
            "outcome": "answered",
        }
    ]


@pytest.mark.parametrize(
    "reason",
    [None, "", "refused", "call_ceilingX", "<script>alert(1)</script>", "x" * 5000, "KEY_INVALID", "no_key"],
    ids=["missing", "empty", "not_offered", "near", "markup", "long", "upper", "routing_word"],
)
def test_a_junk_reason_is_stored_as_one_fixed_word_never_the_clients_text(
    client, mesh, wire: Wire, reason: str | None
) -> None:
    _gemini_answers(mesh)

    body = (
        _choose_standard(client, reason)
        if reason is not None
        else _send(client, {"message": MESSAGE, "standard_model": True})
    )

    expected = AnsweredBy("gemini", services.model_for("librarian"), "app", chat_turn.UNKNOWN_REASON)
    assert chat_turn.UNKNOWN_REASON == "unknown"
    assert mesh.stored.answered_by == [expected]
    assert [d for e, d in frames_of(body) if e == "answered_by"] == [expected.as_dict()]
    if reason:
        assert reason not in body.replace(REPLY, "")


def test_the_field_can_never_reach_claude_a_preset_or_a_key(client, mesh, opened, wire: Wire, monkeypatch) -> None:
    """Whatever else rides along, the field moves a turn only to Gemini's route; the extra fields are not read."""
    wire.claude.scripts["Librarian"] = [cw.message(cw.text_block("Claude must not answer"), usage=cw.usage(1, 1))]
    _gemini_answers(mesh)

    _choose_standard(
        client, "key_invalid", provider="claude", route="claude", preset="best", key="sk-ant-reader", model="opus"
    )
    _gemini_answers(mesh)
    refused = client.post("/api/chat", json={"message": MESSAGE, "standard_model": "claude"})

    assert opened.routes == [GEMINI_APP_ROUTE] and wire.claude.sent == []
    assert refused.status_code == 422  # not a boolean: refused before anything was planned
    assert len(opened.plans) == 1


def _turn_left(client, mesh, opened, capsys, caplog, body: dict) -> dict:
    """One scripted Gemini turn through the endpoint with this request body, and everything it left."""
    mesh.script("Librarian", [CallTools((("recall_pitches", {"description": "orchard"}),), 10, 1), Reply(REPLY, 12, 2)])
    stored, rows, routes = len(mesh.stored), len(mesh.rows), len(opened.routes)
    answered = len(mesh.stored.answered_by)
    caplog.clear()
    capsys.readouterr()
    frames = _send(client, body)
    turn_id = opened.plans[-1].turn_id
    return {
        "frames": frames,
        "routes": opened.routes[routes:],
        "stored": [(c, role, content, t == turn_id if t else None) for c, role, content, t in mesh.stored[stored:]],
        "answered_by": mesh.stored.answered_by[answered:],
        "rows": row_tuples(mesh.rows[rows:]),
        # The voided list's warning is written once a process, on whichever turn reads the list first.
        "logs": sorted(
            (r.name, r.levelno, r.getMessage().replace(str(turn_id), "<turn>").replace(turn_id.hex, "<turn>"))
            for r in caplog.records
            if "the list is ignored" not in r.getMessage()
        ),
        "stdout": capsys.readouterr().out,
        "plan": (opened.plans[-1].route, opened.plans[-1].unavailable, opened.plans[-1].chosen_standard),
    }


@pytest.mark.parametrize("allowed", [None, f"{USER},not-an-account", str(OTHER)], ids=["no_list", "malformed", "other"])
def test_the_field_from_an_account_not_on_the_list_changes_nothing_byte_for_byte(
    client, mesh, opened, monkeypatch, capsys, caplog, allowed: str | None
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv(routing.KEY_SETTING, KEY)
    if allowed is not None:
        monkeypatch.setenv(routing.ALLOW_SETTING, allowed)

    today = _turn_left(client, mesh, opened, capsys, caplog, {"message": MESSAGE})
    chosen = _turn_left(
        client,
        mesh,
        opened,
        capsys,
        caplog,
        {"message": MESSAGE, "standard_model": True, "standard_model_reason": "key_invalid"},
    )

    assert chosen == today
    assert today["answered_by"] == [NOT_PASSED]  # `append_message` called exactly as before: no `answered_by`
    assert today["stdout"] == "" and "answered_by" not in today["frames"]
    assert today["plan"] == (GEMINI_APP_ROUTE, None, None)


def test_a_chosen_standard_turn_with_the_new_cycle_on_asks_every_helper_of_find_books_on_gemini(
    mesh, opened, monkeypatch
) -> None:
    """The turn's search state names the provider its helpers ask (`TurnState.provider`). A chosen turn is Gemini's
    from the start, so every helper behind `find_books` (the ideas Analyst, one web request for each idea, the cycle's
    Critic) is asked through Gemini's provider with Gemini's models; no Claude helper is asked; the rows are Gemini's."""
    from agentic_librarian.agents import helpers
    from test.unit.find_books_harness import SOURCE, THREE, FindBooks, World, siege, vault, web_book
    from test.unit.ideas_harness import READER, Library

    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")
    made = World(
        Library([vault(), siege()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE}
    )
    FindBooks(monkeypatch).install(made)
    providers: list[str] = []

    def claude_trap(request):
        raise AssertionError(f"a Claude helper was asked on a chosen standard turn: {request.helper}")

    def registered(provider: str):
        providers.append(provider)
        return made.run if provider == "gemini" else claude_trap

    monkeypatch.setattr(helpers, "_registered", registered)
    claude = Wire()
    claude.seat(monkeypatch)
    _allow(monkeypatch, READER)
    mesh.script(
        "Librarian",
        [
            CallTools((("find_books", {"request": "A heist with a crew.", "avoid": ["romance"]}),), 10, 1),
            Reply(REPLY, 12, 2),
        ],
    )

    body = _choose_standard(_client(monkeypatch, READER), "no_credit")

    assert [f for f in frames_of(body) if f[0] != "answered_by"][-2:] == [("text", {"text": REPLY}), ("done", {})]
    assert opened.routes == [GEMINI_APP_ROUTE] and claude.claude.sent == []
    asked = sorted(request.helper for request in made.asked)
    assert asked == ["Analyst", "Critic", "Explorer", "Explorer", "Explorer"]
    assert set(providers) == {"gemini"} and len(providers) == len(made.asked)
    assert not [request.model for request in made.asked if request.model and request.model.startswith("claude")]
    assert {(r.vendor, r.key_source) for r in mesh.rows} == {("gemini", "app")}


def test_a_chosen_standard_turn_that_fails_on_gemini_ends_with_todays_frame_and_stores_nothing(
    client, mesh, opened, wire: Wire, capsys
) -> None:
    mesh.script("Librarian", [Fail(RuntimeError("scripted: the Gemini call failed"))])
    capsys.readouterr()

    frames = frames_of(_choose_standard(client, "key_invalid"))

    assert frames[-1] == ("error", {"detail": FAILED})  # no kind, no offer: there is nothing else to offer
    assert opened.routes == [GEMINI_APP_ROUTE] and mesh.stored == [] and wire.claude.sent == []
    (line,) = route_lines(capsys)
    assert line["why"] == "chosen_standard" and line["outcome"] == "stopped" and line["kind"] == "untyped"


# --- 4. An allow-listed account whose route is not available at routing time stops and asks ------------------------


def _not_available(monkeypatch, reason: str) -> None:
    if reason == "no_key":
        monkeypatch.setenv(routing.KEY_SETTING, "")
    elif reason == "settings":
        monkeypatch.setenv(claude_models.PRESET_SETTING, "Best")
    elif reason == "warm_failed":
        routing._Warm.failed = True
        routing._Warm.retried = True
    elif reason == "routing_failed":

        def broken(_env):
            raise RuntimeError(f"preset table fault {KEY}")

        monkeypatch.setattr(claude_models, "web_models", broken)


@pytest.mark.parametrize("reason", ["no_key", "settings", "warm_failed", "routing_failed"])
def test_a_listed_account_whose_route_is_not_available_stops_and_asks_and_gemini_is_never_opened(
    client, mesh, opened, monkeypatch, capsys, caplog, reason: str
) -> None:
    _allow(monkeypatch, USER)
    _not_available(monkeypatch, reason)
    _gemini_answers(mesh)
    capsys.readouterr()
    caplog.set_level(logging.DEBUG)

    try:
        frames = frames_of(_post(client))
    finally:
        routing._Warm.failed = routing._Warm.retried = False

    _stopped(frames, "unavailable", offer=True)
    assert opened.routes == [] and mesh.received() == [] and mesh.stored == [] and mesh.rows == []
    assert opened.plans[-1].unavailable == reason
    assert route_lines(capsys) == [
        {
            "severity": "WARNING",
            "message": "chat_route",
            "provider": "none",
            "why": f"unavailable:{reason}",
            "outcome": "stopped",
            "kind": "unavailable",
            "offered": True,
        }
    ]
    # The plain-text warning stays, names the reason in words, and nothing of the reader or the key.
    assert any("allow-listed" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)
    assert str(USER) not in caplog.text and KEY not in caplog.text


@pytest.mark.parametrize("reason", ["no_key", "settings", "warm_failed"])
def test_after_routing_stopped_the_turn_the_readers_choice_is_answered_on_gemini_as_unavailable(
    client, mesh, opened, monkeypatch, reason: str
) -> None:
    _allow(monkeypatch, USER)
    _not_available(monkeypatch, reason)
    _gemini_answers(mesh)

    try:
        _choose_standard(client, "unavailable")
    finally:
        routing._Warm.failed = routing._Warm.retried = False

    assert opened.routes == [GEMINI_APP_ROUTE]
    assert mesh.stored.answered_by == [AnsweredBy("gemini", services.model_for("librarian"), "app", "unavailable")]


def test_a_routing_fault_for_an_ordinary_account_is_still_a_plain_gemini_turn(
    client, mesh, opened, monkeypatch, capsys
) -> None:
    """Routing that fails before it knows whether the reader is on the list never costs the reader the turn."""
    monkeypatch.setenv(routing.ALLOW_SETTING, str(OTHER))
    monkeypatch.setenv(routing.KEY_SETTING, KEY)

    def broken(_raw: str) -> frozenset:
        raise RuntimeError("parse fault")

    broken.cache_clear = lambda: None  # type: ignore[attr-defined] - the fixture clears the parse cache after
    monkeypatch.setattr(routing, "_allowed", broken)
    _gemini_answers(mesh)
    capsys.readouterr()

    body = _post(client)

    assert frames_of(body)[-1] == ("done", {}) and "answered_by" not in body
    assert opened.routes == [GEMINI_APP_ROUTE] and mesh.stored.answered_by == [NOT_PASSED]
    assert route_lines(capsys) == []


# --- 5. The rest of the route ---------------------------------------------------------------------------------------


def test_run_turn_raises_the_failure_as_it_came_and_opens_nothing_else(mesh, wire: Wire) -> None:
    from agentic_librarian.chat import backend as chat_backend

    wire.claude.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid")]
    _gemini_answers(mesh)
    choice = routing.web_route(USER)
    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), route=choice.route
    )

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(chat_turn.run_turn(plan, MESSAGE, USER, open_conversation=chat_backend.open_backend))

    assert raised.value.kind == "key_invalid" and raised.value.tools_ran is False
    assert mesh.received() == [] and mesh.stored == []


def test_a_plan_whose_route_was_not_available_opens_nothing_and_raises_unavailable() -> None:
    opens: list = []

    async def opener(request):
        opens.append(request)
        raise AssertionError("nothing may be opened")

    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), unavailable="no_key"
    )

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(chat_turn.run_turn(plan, MESSAGE, USER, open_conversation=opener))

    assert raised.value.kind == "unavailable" and raised.value.tools_ran is False and opens == []
    assert PHRASE not in str(raised.value)


def test_the_machinery_of_the_old_fallback_is_gone() -> None:
    """No second model inside one request: nothing that could carry a turn over to another route is left."""
    import dataclasses

    for name in ("FALLBACK_KINDS", "NOTICE", "NOTICE_STANDARD_MODEL", "_OnceLibrarian", "_may_fall_back"):
        assert not hasattr(chat_turn, name), name
    assert "fallback" not in {f.name for f in dataclasses.fields(chat_turn.TurnPlan)}
    assert "fallback_reason" not in {f.name for f in dataclasses.fields(chat_turn.TurnResult)}
    assert "fallback" not in {f.name for f in dataclasses.fields(routing.RouteChoice)}
    assert chat_turn.OFFER_KINDS <= ERROR_KINDS


def test_the_evals_own_opener_never_falls_back_and_never_offers(mesh, wire: Wire, monkeypatch) -> None:
    """The eval's opener (`evals.runner.open_eval_conversation` with `CHAT_PROVIDER=claude`) on the eval's plan
    (`eval_plan`): a key failure before any tool stays failed, Gemini is never opened, nothing is stored. The offer is
    the web stream's alone; the eval reads the raised error."""
    from agentic_librarian.agents import style_tags
    from agentic_librarian.evals import runner as eval_runner

    monkeypatch.setenv(eval_runner.PROVIDER_SETTING, "claude")
    monkeypatch.setenv(claude_chat.KEY_SETTING, KEY)
    monkeypatch.setenv("LIBRARIAN_MODEL", "claude-haiku-5-5")  # an eval configuration names Claude's models
    monkeypatch.setattr(style_tags, "load_strict", lambda: None)
    wire.claude.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid")]
    _gemini_answers(mesh)
    made = chat_turn.TurnPlan(ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4())
    plan = eval_runner.eval_plan(made)
    assert plan.route.provider == "claude" and plan.unavailable is None and plan.chosen_standard is None
    opened: list[str] = []

    async def opener(turn_request):
        conversation = await eval_runner.open_eval_conversation(turn_request)
        opened.append(type(conversation).__name__)
        return conversation

    with pytest.raises(ChatBackendError) as raised:
        asyncio.run(chat_turn.run_turn(plan, MESSAGE, USER, open_conversation=opener))

    assert raised.value.kind == "key_invalid"
    assert opened == ["ClaudeConversation"] and mesh.received() == [] and mesh.stored == []


def test_the_evals_backend_has_no_web_limits(monkeypatch) -> None:
    """Pinned directly, not by accident: the eval's `ClaudeChatBackend` has no ceilings, no turn deadline, and never
    turns a refusal into `unavailable` (its `ValueError` stays one)."""
    from agentic_librarian.agents import runtime
    from agentic_librarian.chat.backend import TurnRequest

    assert claude_chat.ClaudeChatBackend.limits is None
    assert claude_chat.ClaudeWebChatBackend.limits == claude_chat.WebLimits()
    monkeypatch.setenv(claude_chat.KEY_SETTING, KEY)
    request = TurnRequest(
        user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=claude_chat.CLAUDE_APP_ROUTE
    )
    conversation = asyncio.run(claude_chat.ClaudeChatBackend().open(request))
    assert conversation._limits is None

    # A turn: no run_config is handed to the runner, and no deadline wraps it.
    seen: dict = {}

    async def no_turn(**kwargs):
        seen.update(kwargs)
        raise RuntimeError("stop here")

    timeouts: list = []
    real_timeout = asyncio.timeout
    monkeypatch.setattr(runtime, "astart_conversation", no_turn)
    monkeypatch.setattr(asyncio, "timeout", lambda *a, **k: timeouts.append(a) or real_timeout(*a, **k))
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(conversation.asend("hi"))
    assert "run_config" not in seen and seen["session_id"] == CONVERSATION.hex
    assert timeouts == []

    # A refusal of its settings, or a client that will not build, stays a ValueError.
    bad = TurnRequest(
        user_id=str(USER),
        session_id=CONVERSATION.hex,
        history=[],
        on_event=None,
        route=claude_chat.Route("claude", "app", models=(("librarian", "gemini-3.5-flash-lite"),)),
    )
    with pytest.raises(ValueError):
        asyncio.run(claude_chat.ClaudeChatBackend().open(bad))

    async def refused(*_args, **_kwargs):
        raise ValueError("ANTHROPIC_LOG is set")

    monkeypatch.setattr(claude_client, "make_async_client", refused)
    with pytest.raises(ValueError, match="ANTHROPIC_LOG"):
        asyncio.run(_asend_eval(request))


async def _asend_eval(request) -> str:
    conversation = await claude_chat.ClaudeChatBackend().open(request)
    return await conversation.asend("hi")


def test_a_typed_failure_on_a_gemini_route_turn_has_no_kind_and_no_offer_on_its_frame(capsys) -> None:
    """The rule is the route's, not an accident of what Gemini raises: a Gemini-route turn whose backend raised a
    `ChatBackendError` (a fake: Gemini's raises none today) still ends with today's frame, and writes no route line."""

    class Failing:
        async def asend(self, message: str) -> str:
            raise ChatBackendError("key_invalid", "scripted", tools_ran=False)

        def close(self) -> None:
            return None

    async def opener(_request):
        return Failing()

    plan = chat_turn.TurnPlan(ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4())
    assert plan.route == GEMINI_APP_ROUTE
    capsys.readouterr()

    async def frames() -> list[str]:
        return [frame async for frame in stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener)]

    got = asyncio.run(frames())

    assert got[-1] == f'event: error\ndata: {{"detail": "{FAILED}"}}\n\n'
    assert route_lines(capsys) == []


# --- 6. The ceilings ------------------------------------------------------------------------------------------------


def test_the_thirty_first_model_call_ends_the_turn_as_call_ceiling_with_no_offer(
    client, mesh, opened, wire: Wire, request: pytest.FixtureRequest
) -> None:
    clients = request.getfixturevalue("built")
    wire.claude.scripts["Librarian"] = [
        cw.message(cw.tool_use_block(f"toolu_{i}", "recall_pitches", {"description": "x"}), usage=cw.usage(10, 1))
        for i in range(40)
    ]
    _gemini_answers(mesh)

    frames = frames_of(_post(client))

    _stopped(frames, "call_ceiling", offer=False)
    assert len(wire.claude.bodies("Librarian")) == claude_chat.WEB_MAX_LLM_CALLS
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.stored == []
    assert clients.open_after() == [] and len(clients.adk) == 1


class TurnDeadline:
    """The web turn's deadline (`asyncio.timeout(WebLimits.turn_seconds)` in `ClaudeConversation.asend`), set far
    beyond any test's run and tripped on purpose: `trip()` ends it now, from any thread. A test then says WHEN the
    deadline passes (after the tool has begun, or while the first model call is out) with events, not a race between a
    short limit and how fast the machine builds the runner."""

    SECONDS = 600.0

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.made: list[tuple[asyncio.Timeout, asyncio.AbstractEventLoop]] = []
        # Set once the turn has left the deadline's block, expired: what a held tool or call waits for.
        self.passed = threading.Event()
        real = asyncio.timeout
        monkeypatch.setattr(
            claude_chat.ClaudeWebChatBackend, "limits", claude_chat.WebLimits(turn_seconds=self.SECONDS)
        )
        passed = self.passed

        class Recorded:
            def __init__(self, made: asyncio.Timeout) -> None:
                self.made = made

            def expired(self) -> bool:
                return self.made.expired()

            async def __aenter__(self):
                return await self.made.__aenter__()

            async def __aexit__(self, *exc):
                try:
                    return await self.made.__aexit__(*exc)
                finally:
                    if self.made.expired():
                        passed.set()

        def recording(delay):
            made = real(delay)
            if delay != self.SECONDS:
                return made
            self.made.append((made, asyncio.get_running_loop()))
            return Recorded(made)

        monkeypatch.setattr(asyncio, "timeout", recording)

    def trip(self) -> None:
        ((deadline, loop),) = self.made
        loop.call_soon_threadsafe(lambda: deadline.reschedule(loop.time()))


@pytest.mark.parametrize("tool_first", [True, False], ids=["after_a_tool", "before_any_tool"])
def test_the_turns_deadline_ends_it_as_call_ceiling_offering_only_before_any_tool(
    client, mesh, opened, wire: Wire, monkeypatch, request: pytest.FixtureRequest, tool_first: bool
) -> None:
    clients = request.getfixturevalue("built")
    deadline = TurnDeadline(monkeypatch)
    if tool_first:

        @functools.wraps(services.check_reading_history)
        def slow_tool(*args, **kwargs):  # the deadline passes once the tool has begun, and the tool outlasts it
            deadline.trip()
            deadline.passed.wait(10)
            return {"read": False}

        monkeypatch.setattr(services, "check_reading_history", slow_tool)
        wire.claude.scripts["Librarian"] = [
            cw.message(
                cw.tool_use_block("toolu_1", "check_reading_history", {"title": "Vault", "author": "A. Writer"}),
                usage=cw.usage(10, 1),
            ),
            cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
        ]
    else:
        handle = wire.handle_async

        async def first_call_outlasts_the_turn(http_request):  # the deadline passes while the first call is out
            deadline.trip()
            await asyncio.to_thread(deadline.passed.wait, 10)
            return await handle(http_request)

        wire.handle_async = first_call_outlasts_the_turn  # type: ignore[method-assign]
        wire.seat(monkeypatch)
        wire.claude.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2))]
    _gemini_answers(mesh)

    frames = frames_of(_post(client))

    _stopped(frames, "call_ceiling", offer=not tool_first)
    assert len(deadline.made) == 1 and deadline.passed.is_set()
    assert [route.provider for route in opened.routes] == ["claude"] and mesh.received() == []
    assert mesh.stored == [] and clients.open_after() == []


# --- 7. Cancellation is not an error ------------------------------------------------------------------------------


def test_the_reader_leaving_opens_nothing_else_stores_nothing_and_closes_the_clients(
    mesh, wire: Wire, monkeypatch, capsys, request: pytest.FixtureRequest
) -> None:
    from agentic_librarian.chat import backend as chat_backend

    clients = request.getfixturevalue("built")
    inside, release = threading.Event(), threading.Event()

    @functools.wraps(services.check_reading_history)
    def held(*args, **kwargs):
        inside.set()
        release.wait(5)
        return {"read": False}

    monkeypatch.setattr(services, "check_reading_history", held)
    wire.claude.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_1", "check_reading_history", {"title": "Vault", "author": "A. Writer"}),
            usage=cw.usage(10, 1),
        ),
        cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
    ]
    _gemini_answers(mesh)
    choice = routing.web_route(USER)
    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), route=choice.route
    )
    opens: list = []
    capsys.readouterr()

    async def opener(turn_request):
        opens.append(turn_request.route)
        return await chat_backend.open_backend(turn_request)

    async def leave() -> list[str]:
        frames: list[str] = []
        gen = stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener)
        frames.append(await gen.__anext__())  # the opening event
        reading = asyncio.ensure_future(_drain(gen, frames))
        assert await asyncio.to_thread(inside.wait, 10)
        reading.cancel()  # the reader closed the page
        with pytest.raises(asyncio.CancelledError):
            await reading
        await gen.aclose()
        release.set()
        return frames

    frames = asyncio.run(leave())

    assert [route.provider for route in opens] == ["claude"]
    assert mesh.stored == [] and mesh.received() == []
    assert clients.open_after() == []
    assert not any("event: error" in f or "event: notice" in f for f in frames)
    (line,) = route_lines(capsys)
    assert line["outcome"] == "left" and line["why"] == "allow_listed" and "kind" not in line


@pytest.mark.parametrize("ending", ["answered", "stopped"])
def test_a_turn_that_ended_while_the_stream_was_paused_is_logged_as_it_ended_not_as_left(
    mesh, capsys, ending: str
) -> None:
    """The stream is paused at an activity frame; the turn then finishes (and, answered, stores its reply) before the
    reader goes away. The line says what the turn did, never `left`, which the runbook reads as "closed before the
    turn ended"."""
    from agentic_librarian.chat.backend import Route

    go = asyncio.Event()

    class Held:
        def __init__(self, request) -> None:
            self.request = request

        async def asend(self, message: str) -> str:
            self.request.on_event("agent", "Librarian")
            await go.wait()
            if ending == "stopped":
                raise ChatBackendError("provider_busy", "scripted", tools_ran=False)
            return REPLY

        def close(self) -> None:
            return None

    async def opener(request):
        return Held(request)

    route = Route("claude", "app", models=(("librarian", "claude-haiku-5-5"),))
    plan = chat_turn.TurnPlan(
        ctx=TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), route=route
    )
    capsys.readouterr()

    async def pause_then_leave() -> list[str]:
        gen = stream.sse_turn(plan, MESSAGE, USER, open_conversation=opener)
        frames = [await gen.__anext__(), await gen.__anext__()]  # the opening event, then the activity frame
        go.set()  # the turn finishes while the stream waits at that frame
        # The only other task is the stream's driver of the turn: wait until it has finished.
        for _ in range(1000):
            if not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]:
                break
            await asyncio.sleep(0.01)
        else:
            raise AssertionError("the turn did not finish")
        await gen.aclose()  # the reader goes away before reading the end
        return frames

    frames = asyncio.run(pause_then_leave())

    assert "event: activity" in frames[1]
    (line,) = route_lines(capsys)
    if ending == "answered":
        assert [(role, content) for _c, role, content, _t in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]
        assert line == {
            "severity": "INFO",
            "message": "chat_route",
            "provider": "anthropic",
            "why": "allow_listed",
            "outcome": "answered",
        }
    else:
        assert mesh.stored == []
        assert line["outcome"] == "stopped" and line["kind"] == "provider_busy" and line["offered"] is True


async def _drain(gen, frames: list[str]) -> None:
    async for frame in gen:
        frames.append(frame)


# --- 8. The key and the reader's words in nothing a failing turn leaves ---------------------------------------------


def _script(wire: Wire, path: str, monkeypatch) -> dict | None:
    """Sets up one failing path; returns a request body when the path is not a plain message."""
    if path == "offer":
        wire.claude.scripts["Librarian"] = list(FAILURES["key_invalid"][0])
    elif path == "stop_after_tool":
        _tool_then(wire, FAILURES["provider_busy"][0])
    elif path == "unavailable":

        async def refused(*_args, **_kwargs):
            raise ValueError("refused")

        monkeypatch.setattr(claude_client, "make_async_client", refused)
    elif path == "ceiling":
        wire.claude.scripts["Librarian"] = [
            cw.message(cw.tool_use_block(f"toolu_{i}", "recall_pitches", {"description": "x"}), usage=cw.usage(10, 1))
            for i in range(40)
        ]
    elif path == "refused":
        wire.claude.scripts["Librarian"] = [cw.message(usage=cw.usage(10, 0), stop_reason="refusal")]
    elif path == "routing_unavailable":
        _not_available(monkeypatch, "routing_failed")
    elif path == "chosen_standard":
        return {"message": MESSAGE, "standard_model": True, "standard_model_reason": f"key_invalid {KEY} {PHRASE}"}
    return None


@pytest.mark.parametrize(
    "path",
    ["offer", "stop_after_tool", "unavailable", "ceiling", "refused", "routing_unavailable", "chosen_standard"],
)
def test_the_key_and_the_readers_words_are_in_no_log_error_span_row_or_frame_of_a_failing_turn(
    client, mesh, opened, wire: Wire, monkeypatch, caplog, capsys, path: str
) -> None:
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    _patch_adk_tracer(monkeypatch, provider.get_tracer("test"))
    caplog.set_level(logging.DEBUG)
    for name in ("", "anthropic", "httpx", "httpx2", "google_adk", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)
    body_sent = _script(wire, path, monkeypatch)
    _gemini_answers(mesh)
    capsys.readouterr()

    body = _send(client, body_sent) if body_sent is not None else _post(client)

    stdout = capsys.readouterr().out
    frames = frames_of(body)
    if path == "chosen_standard":
        assert frames[-1] == ("done", {})
    else:
        (event, data) = frames[-1]
        assert event == "error" and set(data) <= {"detail", "kind", "offer"} and data["detail"] == FAILED
    errors = [r.exc_info[1] for r in caplog.records if r.exc_info and r.exc_info[1] is not None]
    logged = caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records])
    # The key in nothing, frame locals included (an error reporter that dumps them); the reader's words in no error's
    # text, arguments, chain or printed traceback. A frame's locals do hold the message being sent (`asend`'s
    # argument), as on Gemini: no reporter in production renders them (ADR-139).
    for error in errors:
        walked = _walk_error(error)
        assert KEY not in walked and KEY_MARK not in walked
    left = {
        "logs": logged,
        "stdout": stdout,
        "errors": "\n".join(_printed(e) for e in errors),
        "spans": _span_text(exporter.get_finished_spans()),
        "rows": repr([vars(r) for r in mesh.rows]),
        # The reader's message itself is stored, as on any turn; who answered holds none of their words.
        "answered_by": repr(mesh.stored.answered_by),
        "frames": body,
        "plans": repr(opened.plans),
    }
    for place, text in left.items():
        assert KEY not in text and KEY_MARK not in text, place
        assert PHRASE not in text, place
    assert str(USER) not in logged and USER.hex not in logged
    assert str(USER) not in stdout and USER.hex not in stdout
    assert len(route_lines_of(stdout)) == 1


def route_lines_of(stdout: str) -> list[dict]:
    out = [json.loads(line) for line in stdout.splitlines() if line.startswith("{")]
    return [line for line in out if line.get("message") == search_log.CHAT_ROUTE]


def _printed(error: BaseException) -> str:
    """What a logger prints of an error: text, repr, attributes, args, the chain and the formatted traceback."""
    parts: list[str] = []
    seen: set[int] = set()
    stack: list[BaseException | None] = [error]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        parts += [str(current), repr(current), repr(vars(current)), repr(current.args)]
        parts += traceback.format_exception(current)
        stack += [current.__cause__, current.__context__]
    return "\n".join(parts)


# --- 9. Gemini's own failure is what it has always been ------------------------------------------------------------


@pytest.mark.parametrize(
    "allowed", [None, f"{USER},not-an-account", str(OTHER)], ids=["no_list", "malformed", "another_account"]
)
def test_a_gemini_turns_error_event_is_byte_for_byte_todays(client, mesh, opened, monkeypatch, capsys, allowed) -> None:
    """With the reader not on a valid list, the turn's failure ends as it always has, and no route line is written."""
    monkeypatch.setenv(routing.KEY_SETTING, KEY)
    if allowed is not None:
        monkeypatch.setenv(routing.ALLOW_SETTING, allowed)
    mesh.script("Librarian", [Fail(RuntimeError("scripted: the Gemini call failed"))])
    capsys.readouterr()

    body = _post(client)

    assert body.endswith(f'event: error\ndata: {{"detail": "{FAILED}"}}\n\n')
    assert opened.routes == [GEMINI_APP_ROUTE] and opened.plans[-1].unavailable is None
    assert "event: notice" not in body and mesh.stored == []
    assert route_lines(capsys) == []
