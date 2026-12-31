"""The web chat's Claude route through `POST /api/chat` (GH #190 slice 7, S1): dark unless an account is allow-listed.

The endpoint asks `chat.routing.web_route` for the turn's route. These tests drive the real endpoint, the real
`chat.turn` and `chat.stream`, the real registry and backends: Gemini's on scripted models (`conformance_gemini`),
Claude's on the fake Claude API at the HTTP wire (`claude_wire`), seated under the SDK's own HTTP client factories so
the backend the registry builds is the one that runs. No request leaves the process; the key is a fake string.

What is measured:
1. With the list unset, blank or malformed, or without the reader on it, a turn is byte for byte today's: frames,
   the route the opener got, stored messages, usage rows, log records. A fresh process loads nothing of the route.
2. An allow-listed turn runs on Claude with the web's own model, though the agents' settings name Gemini models as
   production sets them, the helpers behind `find_books` included.
3. The turn's models are in that turn's context alone.
4. The key is in nothing a turn leaves behind, on the success path and the generic-error path.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import logging
import os
import subprocess
import sys
import threading
import traceback
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi.testclient import TestClient

from agentic_librarian.agents import claude_chat, claude_client, claude_helper, genre_list, services, style_tags
from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.chat import routing, transcript
from agentic_librarian.chat import turn as chat_turn
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE, Route, TurnRequest
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core import budgets, claude_models
from agentic_librarian.core.user_context import as_user
from test.unit import claude_wire as cw
from test.unit.adk_scripted import row_tuples
from test.unit.chat_conformance import CONVERSATION, HISTORY_USER_FIRST, REPLY, USER, CallTools, Reply
from test.unit.conformance_gemini import GeminiHarness
from test.unit.ideas_harness import READER
from test.unit.test_claude_chat import built  # noqa: F401 - a fixture, read with `request.getfixturevalue`
from test.unit.test_claude_new_cycle import REPLY as CYCLE_REPLY
from test.unit.test_claude_new_cycle import (
    CycleWire,
    _librarian_script,
    gemini_calls,  # noqa: F401 - a fixture, read with `request.getfixturevalue`
    world,  # noqa: F401 - a fixture, read with `request.getfixturevalue`
)
from test.unit.test_claude_offline_proof import _patch_adk_tracer, _span_text
from test.unit.test_evals_helper_calls import Rows
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_ready")

SRC = Path(__file__).resolve().parents[2] / "src"
OTHER = UUID("a0b1c2d3-e4f5-4a6b-8c7d-8e9f0a1b2c3d")
SECOND_CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c2")
KEY = cw.FAKE_KEY
KEY_MARK = "OFFLINE-PROOF-NOT-A-KEY"
# As production sets them (deploy.yml): the agents' settings name Gemini models.
PRODUCTION_MODELS = {"LIBRARIAN_MODEL": "gemini-3.5-flash-lite", "GEMINI_MODEL": "gemini-3.1-flash-lite"}
GENERIC_ERROR = "The Librarian hit a problem. Please try again."


@pytest.fixture
def claude_ready(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No Claude or Anthropic setting from the developer's environment; the route's pauses and warm-ups made instant."""
    cw.scrub_anthropic_env(monkeypatch)
    for name in list(os.environ):
        if name.startswith("CLAUDE_"):
            monkeypatch.delenv(name)
    monkeypatch.setattr(claude_client, "_PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(claude_helper, "_PAUSE_SECONDS", 0.0)

    async def warmed() -> None:
        return None

    monkeypatch.setattr(style_tags, "awarm", warmed)
    monkeypatch.setattr(genre_list, "awarm", warmed)
    routing._allowed.cache_clear()
    routing._Warm.failed = False
    yield
    routing._allowed.cache_clear()


def seat_wire(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    """Put the fake Claude API under the HTTP clients the SDK's own factories build, which is where the pinned clients
    get theirs when nobody hands them one (the registry's `ClaudeChatBackend()`)."""
    import anthropic

    transport = httpx2.MockTransport(handler)
    monkeypatch.setattr(
        anthropic, "DefaultAsyncHttpxClient", lambda **_kw: httpx2.AsyncClient(transport=transport, trust_env=False)
    )
    monkeypatch.setattr(
        anthropic, "DefaultHttpxClient", lambda **_kw: httpx2.Client(transport=transport, trust_env=False)
    )


@pytest.fixture
def mesh(monkeypatch: pytest.MonkeyPatch) -> GeminiHarness:
    harness = GeminiHarness()
    harness.install(monkeypatch)
    monkeypatch.setattr(
        transcript,
        "get_or_create_active_conversation",
        lambda: TurnContext(conversation_id=CONVERSATION, history=HISTORY_USER_FIRST),
    )
    monkeypatch.setattr(transcript, "thread_items", lambda _conversation_id: [])
    return harness


class Opened:
    """Every route the endpoint's opener was handed, and every plan the endpoint made."""

    def __init__(self) -> None:
        self.routes: list[Route] = []
        self.plans: list[chat_turn.TurnPlan] = []
        self.requests: list[TurnRequest] = []


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Opened:
    seen = Opened()
    open_conversation, plan_turn = api_main._open_conversation, chat_turn.plan_turn

    async def recording_open(request: TurnRequest):
        seen.routes.append(request.route)
        seen.requests.append(request)
        return await open_conversation(request)

    def recording_plan(*args, **kwargs):
        plan = plan_turn(*args, **kwargs)
        seen.plans.append(plan)
        return plan

    monkeypatch.setattr(api_main, "_open_conversation", recording_open)
    monkeypatch.setattr(chat_turn, "plan_turn", recording_plan)
    return seen


def _client(monkeypatch: pytest.MonkeyPatch, reader: UUID) -> TestClient:
    monkeypatch.setattr(budgets, "chat_turn_allowed", lambda _user_id: (True, ""))
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=reader, email="reader@example.test"),
    )
    return TestClient(api_main.app)


@pytest.fixture
def client(mesh: GeminiHarness, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    return _client(monkeypatch, USER)


def _post(client: TestClient, message: str = "Something like the last one?") -> str:
    answer = client.post("/api/chat", json={"message": message})
    assert answer.status_code == 200, answer.text
    return answer.text


# --- 1. Empty, blank, malformed, or not on it: today's turn exactly ---------------------------------------------------


def _gemini_turn(client: TestClient, mesh: GeminiHarness, opened: Opened, caplog) -> dict:
    """One scripted Gemini turn through the endpoint, and everything it left, ids of the turn normalised."""
    mesh.script("Librarian", [CallTools((("recall_pitches", {"description": "orchard"}),), 10, 1), Reply(REPLY, 12, 2)])
    stored, rows, routes = len(mesh.stored), len(mesh.rows), len(opened.routes)
    caplog.clear()
    frames = _post(client)
    turn_id = opened.plans[-1].turn_id
    return {
        "frames": frames,
        "routes": opened.routes[routes:],
        "stored": [(c, role, content, t == turn_id if t else None) for c, role, content, t in mesh.stored[stored:]],
        "rows": row_tuples(mesh.rows[rows:]),
        # Sorted: the test client's own request line lands among the turn's, wherever its thread is scheduled.
        "logs": sorted(
            (r.name, r.levelno, r.getMessage().replace(str(turn_id), "<turn>").replace(turn_id.hex, "<turn>"))
            for r in caplog.records
        ),
        "plan": (opened.plans[-1].route, opened.plans[-1].fallback, opened.plans[-1].unavailable),
    }


@pytest.mark.parametrize(
    ("allowed", "key"),
    [
        (None, KEY),
        ("", KEY),
        ("   ", KEY),
        (f"{USER},not-an-account", KEY),
        (f"{{{USER}}}", KEY),
        (str(OTHER), KEY),
        (str(OTHER), None),
    ],
    ids=["unset", "empty", "blank", "malformed_beside_the_reader", "braces", "another_account", "another_no_key"],
)
def test_without_the_reader_on_a_valid_list_the_turn_is_todays_byte_for_byte(
    client, mesh, opened, monkeypatch, caplog, allowed: str | None, key: str | None
) -> None:
    caplog.set_level(logging.DEBUG)
    today = _gemini_turn(client, mesh, opened, caplog)
    assert today["routes"] == [GEMINI_APP_ROUTE] and "event: done" in today["frames"]

    if allowed is not None:
        monkeypatch.setenv(routing.ALLOW_SETTING, allowed)
    if key is not None:
        monkeypatch.setenv(routing.KEY_SETTING, key)
    monkeypatch.setenv(claude_models.PRESET_SETTING, "best")
    now = _gemini_turn(client, mesh, opened, caplog)

    malformed = allowed is not None and allowed.strip() and str(OTHER) not in allowed
    if malformed:
        # The one difference allowed: the warning that the list is ignored, which names a count and nothing else.
        (warning,) = [log for log in now["logs"] if log[0] == routing.__name__]
        assert warning[1] == logging.WARNING and "the list is ignored" in warning[2] and str(USER) not in warning[2]
        now["logs"].remove(warning)
    assert now == today
    assert now["plan"] == (GEMINI_APP_ROUTE, None, None)
    assert KEY not in repr(now) and KEY_MARK not in repr(now)


def test_a_fresh_process_loads_nothing_of_the_route_until_a_list_and_a_key_are_set() -> None:
    """The measurement, not the source text: the API imported, the start-up warm-up and a turn's routing run in a fresh
    process for each setting in turn; only the last, a list naming an account and a key, loads the route. That last
    one is the control that shows the probe sees a loaded module."""
    code = f"""
import asyncio, json, os, sys
from uuid import UUID
for name in list(os.environ):
    if name.upper().startswith(("CLAUDE_", "ANTHROPIC")):
        del os.environ[name]
os.environ["CHAT_PROVIDER"] = "claude"  # the eval's switch: the web must not read it
import agentic_librarian.api.main
from agentic_librarian.chat import routing

def loaded():
    return sorted(m for m in sys.modules if m.startswith(("anthropic", "agentic_librarian.agents.claude",
                                                          "agentic_librarian.evals")))

settings = [
    ("unset", {{}}),
    ("blank", {{"CLAUDE_WEB_ALLOWED_USERS": "  "}}),
    ("malformed", {{"CLAUDE_WEB_ALLOWED_USERS": "{USER},x", "CLAUDE_CHAT_API_KEY": "k"}}),
    ("list_without_key", {{"CLAUDE_WEB_ALLOWED_USERS": "{USER}"}}),
    ("key_without_list", {{"CLAUDE_CHAT_API_KEY": "k"}}),
    ("enabled", {{"CLAUDE_WEB_ALLOWED_USERS": "{USER}", "CLAUDE_CHAT_API_KEY": "k"}}),
]
seen = {{}}
for name, env in settings:
    os.environ.update(env)
    asyncio.run(routing.warm_claude())
    routing.web_route(UUID("{OTHER}"))
    seen[name] = loaded()
    for key in env:
        del os.environ[key]
print(json.dumps(seen))
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")])}
    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=600, check=False, env=env
    )

    assert done.returncode == 0, done.stderr[-3000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    for name in ("unset", "blank", "malformed", "list_without_key", "key_without_list"):
        assert seen[name] == [], name
    assert "anthropic" in seen["enabled"] and "agentic_librarian.agents.claude_chat" in seen["enabled"]
    assert not [m for m in seen["enabled"] if m.startswith("agentic_librarian.evals")]


# --- 2. An allow-listed turn on Claude, though the agents' settings name Gemini ---------------------------------------


def _allow(monkeypatch: pytest.MonkeyPatch, reader: UUID, **more: str) -> None:
    for name, value in {**PRODUCTION_MODELS, **more}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(routing.ALLOW_SETTING, str(reader))
    monkeypatch.setenv(routing.KEY_SETTING, KEY)


def _claude_script(wire: cw.ClaudeWire) -> None:
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "orchard"}), usage=cw.usage(10, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
    ]


@pytest.mark.parametrize("preset", [None, "economy", "balanced"], ids=["unset", "economy", "balanced"])
def test_an_allow_listed_turn_runs_on_claude_with_its_presets_models_not_the_agents_gemini_settings(
    client, mesh, opened, monkeypatch, caplog, preset: str | None
) -> None:
    caplog.set_level(logging.DEBUG)
    wire = cw.ClaudeWire()
    seat_wire(monkeypatch, wire.handle)
    _allow(monkeypatch, USER, **({} if preset is None else {"CLAUDE_WEB_PRESET": preset}))
    _claude_script(wire)
    models = claude_models.PRESETS[preset or "economy"]

    frames = _post(client)

    assert "event: done" in frames and json.dumps({"text": REPLY}) in frames
    (route,) = opened.routes
    assert route.provider == "claude" and route.key_source == "app" and dict(route.models) == models
    assert opened.plans[-1].fallback == GEMINI_APP_ROUTE and opened.plans[-1].unavailable is None
    assert not wire.leftovers()
    librarian = wire.bodies("Librarian")
    assert len(librarian) == 2 and {body["model"] for body in librarian} == {models["librarian"]}
    # The thinking plan of a mixed turn: Haiku is told not to think; Sonnet 5.5 cannot be, so it thinks (no field), and
    # the output floor doubles for every agent of the turn.
    if models["librarian"] == "claude-haiku-5-5" and models["critic"] == "claude-haiku-5-5":
        assert all(body["thinking"] == {"type": "disabled"} and body["max_tokens"] == 8192 for body in librarian)
    else:
        assert all("thinking" not in body and body["max_tokens"] == 16384 for body in librarian)
    assert all(s.headers["authorization"] == f"Bearer {KEY}" for s in wire.sent)
    assert [(role, content) for _c, role, content, _t in mesh.stored] == [
        ("user", "Something like the last one?"),
        ("assistant", REPLY),
    ]
    assert {(r.vendor, r.model, r.key_source, r.user_id, r.conversation_id) for r in mesh.rows} == {
        ("anthropic", models["librarian"], "app", USER, CONVERSATION)
    }
    assert mesh.received() == []  # no Gemini model was asked
    # No account id in any log record of the turn: the routing line says that it was allow-listed, never who.
    logged = caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records])
    assert "chat turn on claude" in logged
    assert str(USER) not in logged and USER.hex not in logged


# Which role's model each helper of the search takes (`claude_models.model_of`): the ideas Analyst the analyst's, a web
# request the explorer's, the cycle's Critic the critic's.
_HELPER_ROLE = {"Analyst": "analyst", "Web": "explorer", "Critic": "critic"}


@pytest.mark.parametrize("preset", ["economy", "balanced"])
def test_the_helpers_behind_find_books_take_their_roles_models_of_the_preset_with_the_new_cycle_on(
    request: pytest.FixtureRequest, monkeypatch, preset: str
) -> None:
    made, gemini_asked = request.getfixturevalue("world"), request.getfixturevalue("gemini_calls")
    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")
    _allow(monkeypatch, READER, CLAUDE_WEB_PRESET=preset)
    monkeypatch.setattr(
        transcript, "get_or_create_active_conversation", lambda: TurnContext(conversation_id=CONVERSATION, history=[])
    )
    monkeypatch.setattr(transcript, "thread_items", lambda _conversation_id: [])
    table = Rows()
    monkeypatch.setattr("agentic_librarian.core.usage.db_manager", table)
    wire = CycleWire(made, _librarian_script())
    seat_wire(monkeypatch, wire.handle)
    models = claude_models.PRESETS[preset]

    frames = _post(_client(monkeypatch, READER))

    assert "event: done" in frames and json.dumps({"text": CYCLE_REPLY}) in frames
    assert len(gemini_asked) == 0  # neither a Gemini helper nor a Gemini model on this turn
    assert sorted(kind for kind, _h, _b in wire.helper) == ["Analyst", "Critic", "Web", "Web", "Web"]
    for kind, _headers, body in wire.helper:
        assert body["model"] == models[_HELPER_ROLE[kind]], kind
    # A helper with no tool is told not to think where its model allows it (Haiku); Sonnet 5.5 thinks.
    (critic,) = [body for kind, _h, body in wire.helper if kind == "Critic"]
    (analyst,) = [body for kind, _h, body in wire.helper if kind == "Analyst"]
    assert analyst["thinking"] == {"type": "disabled"}
    assert critic["thinking"] == ({"type": "disabled"} if preset == "economy" else {"type": "adaptive"})
    assert {s.body["model"] for s in wire.adk.sent} == {models["librarian"]}
    expected = {models["librarian"]} | {models[role] for role in _HELPER_ROLE.values()}
    assert {r.model for r in table.rows} == expected
    assert {(r.vendor, r.key_source, r.conversation_id) for r in table.rows} == {("anthropic", "app", CONVERSATION)}


def test_a_route_saying_a_readers_key_pays_is_never_served_by_the_claude_backend() -> None:
    """The backend pays with the app's key: a route of the reader's key (#192) must be refused, whatever its models."""
    route = Route("claude", "reader", models=tuple(claude_models.PRESETS["economy"].items()))
    request = TurnRequest(user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=route)

    with pytest.raises(ValueError, match="cannot serve route"):
        asyncio.run(claude_chat.ClaudeChatBackend(api_key=KEY).open(request))


def test_two_allow_listed_web_turns_at_once_share_no_client_and_close_every_one(
    mesh, monkeypatch, request: pytest.FixtureRequest
) -> None:
    """Through the registry as the endpoint opens them (`chat.backend.open_backend`): each turn builds its own two
    clients in its own task, every client is closed after, and each turn's rows carry its own conversation."""
    from agentic_librarian.chat import backend as chat_backend

    clients = request.getfixturevalue("built")
    wire = cw.ClaudeWire()
    seat_wire(monkeypatch, wire.handle)
    _allow(monkeypatch, USER)
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(10, 1)) for _ in range(2)]
    choice = routing.web_route(USER)
    assert choice.route.provider == "claude"
    conversations = (CONVERSATION, SECOND_CONVERSATION)
    plans = [
        chat_turn.TurnPlan(
            ctx=TurnContext(conversation_id=c, history=[]),
            note="",
            turn_id=uuid4(),
            route=choice.route,
            fallback=choice.fallback,
        )
        for c in conversations
    ]

    async def both() -> list:
        turns = (chat_turn.run_turn(p, "hi", USER, open_conversation=chat_backend.open_backend) for p in plans)
        return await asyncio.gather(*turns)

    results = asyncio.run(both())

    assert [r.reply for r in results] == [REPLY, REPLY]
    assert len(clients.adk) == len(clients.helper) == 2
    assert len({id(c) for _t, c in clients.adk}) == 2 and len({id(c) for _t, c in clients.helper}) == 2
    assert len({id(t) for t, _c in clients.adk}) == 2  # each built in its own turn's task
    assert clients.open_after() == []
    assert sorted(r.conversation_id for r in mesh.rows) == sorted(conversations)
    assert {(r.vendor, r.key_source) for r in mesh.rows} == {("anthropic", "app")}


# --- 3. The turn's models are in its own context only -------------------------------------------------------------


def _probing_tool(monkeypatch: pytest.MonkeyPatch, name: str, seen: list, *, inside=None, release=None) -> None:
    """Replace a mesh tool by one that notes what the helpers would be told in its thread, optionally holding the turn
    there until released. The original's signature is kept, so the model is declared the same tool."""
    original = getattr(services, name)

    @functools.wraps(original)
    def probe(*args, **kwargs):
        seen.append((claude_models.turn_models(), claude_models.model_of("analyst", os.environ)))
        if inside is not None:
            inside.set()
            assert release.wait(10)
        return {"read": False}

    monkeypatch.setattr(services, name, probe)


def test_the_turns_models_reach_its_tools_threads_and_no_other_turn_now_or_later(
    client, mesh, opened, monkeypatch
) -> None:
    turn_model = "claude-opus-5"  # the turn's; outside it the analyst role reads its default, Haiku 5.5
    wire = cw.ClaudeWire()
    seat_wire(monkeypatch, wire.handle)
    wire.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_1", "check_reading_history", {"title": "Vault", "author": "A. Writer"}),
            usage=cw.usage(10, 1),
        ),
        cw.message(cw.text_block(REPLY), usage=cw.usage(12, 2)),
    ]
    in_claude: list = []
    inside, release = threading.Event(), threading.Event()
    _probing_tool(monkeypatch, "check_reading_history", in_claude, inside=inside, release=release)
    route = Route("claude", "app", models=tuple((role, turn_model) for role in claude_models.ROLES))
    beside: list = []
    after_in_task: list = []

    async def claude_turn() -> str:
        with as_user(USER):
            backend = claude_chat.ClaudeChatBackend(api_key=KEY)
            request = TurnRequest(
                user_id=str(USER), session_id=CONVERSATION.hex, history=[], on_event=None, route=route
            )
            conversation = await backend.open(request)
            answer = await conversation.asend("hello")
            # Back in the very task that ran the turn (where `run_turn` stores the reply, and where a fallback would
            # open Gemini): the turn's models are gone.
            after_in_task.append(claude_models.turn_models())
            return answer

    async def concurrent_turn() -> None:
        assert await asyncio.to_thread(inside.wait, 10)
        beside.append((claude_models.turn_models(), claude_models.model_of("analyst", os.environ)))
        await asyncio.to_thread(
            lambda: beside.append((claude_models.turn_models(), claude_models.model_of("analyst", os.environ)))
        )
        release.set()

    async def both() -> list:
        return await asyncio.gather(claude_turn(), concurrent_turn())

    reply, _ = asyncio.run(both())

    assert reply == REPLY
    assert after_in_task == [None]
    expected_inside = dict.fromkeys(claude_models.ROLES, turn_model)
    assert in_claude == [(expected_inside, turn_model)]
    assert beside == [(None, claude_models.DEFAULT_MODEL)] * 2
    assert claude_models.turn_models() is None

    # A later Gemini turn through the endpoint, in the same process, by a reader not on any list.
    later: list = []
    _probing_tool(monkeypatch, "check_reading_history", later)
    mesh.script(
        "Librarian",
        [CallTools((("check_reading_history", {"title": "Vault", "author": "A. Writer"}),), 4, 1), Reply(REPLY, 5, 1)],
    )
    frames = _post(client)
    assert "event: done" in frames and opened.routes[-1] == GEMINI_APP_ROUTE
    assert later == [(None, claude_models.DEFAULT_MODEL)]


# --- 4. The key in nothing a turn leaves behind --------------------------------------------------------------------


def _walk_error(error: BaseException) -> str:
    """Everything an error reporter could print of an error: its text, repr, attributes, args, chain and the repr of
    every local of every frame of its traceback."""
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
        tb = current.__traceback__
        while tb is not None:
            parts += [f"{name}={value!r}" for name, value in tb.tb_frame.f_locals.items()]
            tb = tb.tb_next
        stack += [current.__cause__, current.__context__]
    return "\n".join(parts)


@pytest.mark.parametrize("path", ["success", "generic_error"])
def test_the_key_is_in_no_log_error_span_row_frame_or_repr_of_a_web_turn(
    client, mesh, opened, monkeypatch, caplog, path: str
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
    wire = cw.ClaudeWire()
    seat_wire(monkeypatch, wire.handle)
    _allow(monkeypatch, USER)
    if path == "success":
        _claude_script(wire)
    else:
        # After a tool, so that no fallback answers it (slice 2): the turn stops with its kind. The API's message
        # quotes the key, as a 401's can.
        wire.scripts["Librarian"] = [
            cw.message(cw.tool_use_block("toolu_1", "recall_pitches", {"description": "o"}), usage=cw.usage(10, 1)),
            cw.error(401, "authentication_error", f"invalid x-api-key {KEY}"),
        ]

    frames = _post(client)

    errors = [r.exc_info[1] for r in caplog.records if r.exc_info and r.exc_info[1] is not None]
    if path == "success":
        assert "event: done" in frames and errors == []
    else:
        # The one fixed sentence, and since slice 2 the kind on a turn that did not start on Gemini; nothing stored.
        assert json.dumps({"detail": GENERIC_ERROR, "kind": "key_invalid"}) in frames and "event: done" not in frames
        assert mesh.stored == []
        # ADK logs the failed model call too (the wrapped `ClaudeCallError`); the stream logs the backend's error.
        (error,) = [e for e in errors if type(e).__name__ == "ChatBackendError"]
        assert error.kind == "key_invalid" and error.tools_ran is True
        assert {type(e).__name__ for e in errors} <= {"ChatBackendError", "ClaudeCallError"}
    # The controls: the key was on the wire, so a search for it in what follows would find it.
    assert all(KEY in s.headers["authorization"] for s in wire.sent) and wire.sent
    assert exporter.get_finished_spans()  # the turn's spans were recorded, so the search below reads something
    left = {
        "logs": caplog.text,
        "log_args": repr([(r.msg, r.args) for r in caplog.records]),
        "errors": "\n".join(_walk_error(e) for e in errors),
        "spans": _span_text(exporter.get_finished_spans()),
        "rows": repr([vars(r) for r in mesh.rows]),
        "frames": frames,
        "stored": repr(mesh.stored),
        "plans": repr(opened.plans),
        "routes": repr(opened.routes),
        "plan_fields": repr([dataclasses.asdict(p) for p in opened.plans]),
        "requests": repr(opened.requests) + repr([dataclasses.asdict(r) for r in opened.requests]),
    }
    assert opened.plans and opened.requests
    # Nor the account id of the turn, in any log record: message, arguments or formatted.
    logged = caplog.text + repr([(r.msg, r.args, r.getMessage()) for r in caplog.records])
    assert str(USER) not in logged and USER.hex not in logged
    for place, text in left.items():
        assert KEY not in text and KEY_MARK not in text, place
