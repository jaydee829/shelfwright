"""The new cycle on the Claude route, offline (GH #190): `find_books`'s helpers on the turn's own Claude client.

A whole turn runs as the eval runs it: the eval's plan (`evals.runner.eval_plan`) carries Claude's route, `chat.turn`
drives the turn, the real `ClaudeChatBackend` opens it on two pinned clients whose transports a fake Claude API answers,
and the Librarian calls the real `find_books`. Behind it the ideas Analyst, one web request for each idea and the
cycle's Critic go through `helpers.ask` to Claude's registered provider, which reaches the turn's client through
`claude_helper.serving`. Made up (`find_books_harness`): the catalog, the book sources and the database. No request
leaves the process; the key is a fake string.

The centre: nothing of a Claude turn's search goes to Gemini's chat models (`gemini_helper_calls_during_claude_turn`),
and nothing of a Gemini turn's goes to Claude (`claude_calls_during_gemini_turn`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import replace
from uuid import UUID, uuid4

import httpx2
import pytest

from agentic_librarian.agents import claude_chat, claude_helper, gemini_helper, helpers, services
from agentic_librarian.agents.claude_chat import CLAUDE_APP_ROUTE, ClaudeChatBackend
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.chat import transcript
from agentic_librarian.chat import turn as chat_turn
from agentic_librarian.chat.backend import GEMINI_APP_ROUTE
from agentic_librarian.core import claude_models
from agentic_librarian.evals import helper_calls
from agentic_librarian.evals import runner as eval_runner
from agentic_librarian.ideas import analyst, critic, web
from agentic_librarian.ideas.answer import Brainstorm
from agentic_librarian.ideas.web import WebFinds, WebRequest
from test.unit import claude_wire as cw
from test.unit.find_books_harness import SOURCE, THREE, FindBooks, Says, World, siege, vault, web_book
from test.unit.ideas_harness import READER, TODAY, Library, idea
from test.unit.test_claude_chat import (
    Built,
    built,  # noqa: F401 - a fixture, read with `request.getfixturevalue`
    claude_settings,  # noqa: F401 - a fixture, used by pytestmark
)
from test.unit.test_evals_helper_calls import Rows
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_settings", "new_cycle")

CONVERSATION = UUID("00000000-0000-4000-8000-0000000003c1")
REPLY = "Try Vault, Roses or Siege."
MESSAGE = "A heist with a crew, please; nothing romantic."
ANALYST_MODEL = cw.SPECIALIST_MODEL  # ANALYST_MODEL, the "analyst" role
CRITIC_MODEL = cw.SPECIALIST_MODEL  # CRITIC_MODEL, the "critic" role
WEB_MODEL = cw.EXPLORER_MODEL  # CLAUDE_EXPLORER_MODEL, the "explorer" role
SEARCHES = 2


@pytest.fixture
def new_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Production's cycle since 2026-12-30, on an eval run of the Claude route."""
    monkeypatch.setenv("CHAT_IDEAS", "on")
    monkeypatch.setenv("CHAT_CYCLE_CRITIC", "on")
    monkeypatch.setenv(eval_runner.PROVIDER_SETTING, "claude")


@pytest.fixture
def gemini_calls(monkeypatch: pytest.MonkeyPatch) -> list[HelperRequest]:
    """The counting fixture: every question that reaches Gemini's helper function, and every Gemini model the mesh
    builds. On a Claude turn both must stay empty."""
    asked: list = []

    def counting(request: HelperRequest) -> HelperAnswer:
        asked.append(request)
        return HelperAnswer(problem="failed", detail="Gemini was asked on a Claude turn")

    def gemini_model(name: str):
        asked.append(f"ADK model {name}")
        raise AssertionError("a Gemini model was built on a Claude turn")

    monkeypatch.setattr(gemini_helper, "run", counting)
    monkeypatch.setattr(services, "_gemini", gemini_model)
    return asked


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    """The made-up catalog, sources and database of `find_books_harness`, with the helpers left REAL: the harness's
    stand-in for the provider's function is taken out again, so `helpers.ask` reaches Claude's registered one."""
    made = World(
        Library([vault(), siege()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE}
    )
    registered = helpers._registered
    FindBooks(monkeypatch).install(made)
    monkeypatch.setattr(helpers, "_registered", registered)
    monkeypatch.setattr(transcript, "append_message", lambda *args, **kwargs: None)
    monkeypatch.setattr(transcript, "turn_recommendations", lambda turn_id: [])
    return made


class CycleWire:
    """The fake Claude API for a turn of the new cycle: the Librarian from a script (`claude_wire`), the helpers by the
    format each asks for (its JSON schema): the Analyst's brainstorm, the web's finds after two searches, the Critic's
    verdicts on the books it was told of. Requests come from several threads at once."""

    def __init__(self, world: World, librarian: list[dict]) -> None:
        self.adk = cw.ClaudeWire()
        self.adk.scripts["Librarian"] = librarian
        self.world = world
        self.helper: list[tuple[str, dict, dict]] = []  # (kind, headers, body)
        self.hold_web: threading.Event | None = None
        self.web_arrived = threading.Event()
        self._lock = threading.Lock()

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content.decode("utf-8"))
        kind = _helper_kind(body)
        if kind is None:
            return self.adk.handle(request)
        with self._lock:
            self.helper.append((kind, dict(request.headers), body))
        text = body["messages"][0]["content"]
        if kind == "Analyst":
            content = [cw.text_block(Brainstorm.model_validate(THREE.model_dump()).model_dump_json())]
            counts = {**cw.usage(400, 700, cache_read=0, cache_write=8000)}
        elif kind == "Critic":
            content = [cw.text_block(Says().answer(text).model_dump_json())]
            counts = {**cw.usage(3400, 600, cache_read=0, cache_write=0)}
        elif "Kind of book: " not in text:  # the Claude Explorer tool's own request, which the Librarian made
            found = {"books": [{"title": "Legends & Lattes", "author": "Travis Baldree", "why": "A cozy crew."}]}
            content = [*_searched("cozy"), cw.text_block(json.dumps(found))]
            counts = {**cw.usage(900, 90, cache_read=0, cache_write=0), "server_tool_use": {"web_search_requests": 1}}
            kind = "Explorer"
            with self._lock:
                self.helper[-1] = (kind, *self.helper[-1][1:])
        else:
            self.web_arrived.set()
            if self.hold_web is not None:
                self.hold_web.wait(10)
            line = next(line for line in text.splitlines() if line.startswith("Kind of book: "))
            found = WebFinds(books=self.world.web.get(line.split(": ", 1)[1], []))
            content = [*_searched("heist"), *_searched("crew", "srvtoolu_02"), cw.text_block(found.model_dump_json())]
            counts = {**cw.usage(2000, 300, cache_read=0, cache_write=0), "server_tool_use": {"web_search_requests": 2}}
        served = {
            "id": f"msg_helper_{len(self.helper):03d}",
            "type": "message",
            "role": "assistant",
            "model": body["model"],
            "stop_sequence": None,
            "stop_reason": "end_turn",
            "content": content,
            "usage": counts,
        }
        return httpx2.Response(200, json=served, headers={"request-id": "req_helper"})

    def bodies(self, kind: str) -> list[dict]:
        return [body for each, _headers, body in self.helper if each == kind]


def _helper_kind(body: dict) -> str | None:
    """Which helper of the search sent a request, by the answer format it asks for; None for an ADK agent's."""
    schema = (body.get("output_config") or {}).get("format", {}).get("schema", {})
    keys = set(schema.get("properties", {}))
    if not keys:
        return None
    if "ideas" in keys:
        return "Analyst"
    if "best_first" in keys:
        return "Critic"
    return "Web"


def _searched(query: str, tool_id: str = "srvtoolu_01") -> list[dict]:
    return [
        {"type": "server_tool_use", "id": tool_id, "name": "web_search", "input": {"query": query}},
        {
            "type": "web_search_tool_result",
            "tool_use_id": tool_id,
            "content": [
                {
                    "type": "web_search_result",
                    "url": f"https://reviews.example/{query}",
                    "title": "Review",
                    "encrypted_content": "EqgfCio",
                    "page_age": None,
                }
            ],
        },
    ]


def _librarian_script(*, explorer: bool = False) -> list[dict]:
    """The Librarian searches for books, and with `explorer` also asks the Claude Explorer tool in the same reply."""
    calls = [cw.tool_use_block("toolu_F1", "find_books", {"request": "A heist with a crew.", "avoid": ["romance"]})]
    if explorer:
        calls.append(cw.tool_use_block("toolu_E1", "Explorer", {"request": "new heist novels"}))
    return [
        cw.message(*calls, usage=cw.usage(100, 10)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(300, 30)),
    ]


def _http_pair(handler) -> tuple[httpx2.AsyncClient, httpx2.Client]:
    transport = httpx2.MockTransport(handler)
    return httpx2.AsyncClient(transport=transport, trust_env=False), httpx2.Client(transport=transport, trust_env=False)


def _plan() -> chat_turn.TurnPlan:
    """What `chat.turn.plan_turn` makes, always with Gemini's route, as the eval runner then sends it."""
    made = chat_turn.TurnPlan(
        ctx=transcript.TurnContext(conversation_id=CONVERSATION, history=[]), note="", turn_id=uuid4(), today=TODAY
    )
    assert made.route == GEMINI_APP_ROUTE
    return eval_runner.eval_plan(made)


def _run_turn(wire: CycleWire, plan: chat_turn.TurnPlan | None = None) -> str:
    backend = ClaudeChatBackend(api_key=cw.FAKE_KEY, http_clients=lambda: _http_pair(wire.handle))
    result = asyncio.run(chat_turn.run_turn(plan or _plan(), MESSAGE, READER, open_conversation=backend.open))
    return result.reply


# --- 1. The eval's plan carries Claude's route ---------------------------------------------------------------------


def test_a_claude_run_sends_its_plans_with_claudes_route_and_a_gemini_run_as_made(monkeypatch) -> None:
    made = chat_turn.TurnPlan(ctx=transcript.TurnContext(CONVERSATION, []), note="", turn_id=uuid4())

    assert eval_runner.eval_plan(made).route == CLAUDE_APP_ROUTE
    assert eval_runner.eval_plan(made) == replace(made, route=CLAUDE_APP_ROUTE)
    monkeypatch.setenv(eval_runner.PROVIDER_SETTING, "gemini")
    assert eval_runner.eval_plan(made) is made


# --- 2-4. A whole turn of the new cycle on Claude --------------------------------------------------------------------


def test_the_whole_search_of_a_claude_turn_runs_on_the_turns_claude_client_and_none_of_it_on_gemini(
    world: World, request: pytest.FixtureRequest, gemini_calls: list, monkeypatch, caplog
) -> None:
    clients: Built = request.getfixturevalue("built")
    caplog.set_level(logging.DEBUG)
    table = Rows()
    monkeypatch.setattr("agentic_librarian.core.usage.db_manager", table)
    wire = CycleWire(world, _librarian_script())
    plan = _plan()

    with helper_calls.recording_helper_calls() as recorder:
        reply = _run_turn(wire, plan)
        noted = recorder.take(str(plan.turn_id))

    gemini_helper_calls_during_claude_turn = len(gemini_calls)
    assert gemini_helper_calls_during_claude_turn == 0
    assert reply == REPLY
    assert not wire.adk.leftovers()
    # The helpers, each once a search: the ideas Analyst, one web request for each of the three ideas, the Critic.
    assert sorted(kind for kind, _h, _b in wire.helper) == ["Analyst", "Critic", "Web", "Web", "Web"]
    # The books that find_books handed the Librarian came from those answers.
    result = next(
        r for r in wire.adk.bodies("Librarian")[1]["messages"][-1]["content"] if r.get("tool_use_id") == "toolu_F1"
    )
    assert [book["title"] for book in json.loads(result["content"])["books"]] == ["Vault", "Roses", "Siege"]
    # Every request on the turn's key, on the one sync client the turn built, which is closed.
    assert all(headers["authorization"] == f"Bearer {cw.FAKE_KEY}" for _k, headers, _b in wire.helper)
    assert len(clients.helper) == 1 and len(clients.adk) == 1 and clients.open_after() == []

    # The requests' shape.
    (ideas,) = wire.bodies("Analyst")
    (verdicts,) = wire.bodies("Critic")
    webs = wire.bodies("Web")
    assert ideas["model"] == ANALYST_MODEL and verdicts["model"] == CRITIC_MODEL
    assert {body["model"] for body in webs} == {WEB_MODEL}
    # CLAUDE_THINKING unset is off: the Haiku helpers without a tool are told not to think; the web requests think.
    assert ideas["thinking"] == verdicts["thinking"] == {"type": "disabled"}
    assert all(body["thinking"] == {"type": "adaptive"} for body in webs)
    for body in (ideas, verdicts, *webs):
        assert body["output_config"]["format"]["type"] == "json_schema"
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert "stream" not in body
    assert "tools" not in ideas and "tools" not in verdicts
    for body in webs:
        assert body["tools"] == [
            {"type": claude_helper.WEB_SEARCH_TOOL, "name": "web_search", "max_uses": 2, "allowed_callers": ["direct"]}
        ]
    assert ideas["system"][0]["text"] == analyst.instructions(world.library.names())

    # Usage: one row for each Claude call, Anthropic's, on the app's key, with the cache counts and the searches.
    helper_rows = sorted(
        (r.model, r.input_tokens, r.output_tokens, r.cache_creation_input_tokens, r.web_search_requests)
        for r in table.rows
        if r.input_tokens not in (100, 300)
    )
    assert helper_rows == sorted(
        [
            (ANALYST_MODEL, 8400, 700, 8000, 0),
            (CRITIC_MODEL, 3400, 600, 0, 0),
            *[(WEB_MODEL, 2000, 300, 0, 2)] * 3,
        ]
    )
    assert {(r.vendor, r.key_source, r.user_id, r.conversation_id) for r in table.rows} == {
        ("anthropic", "app", READER, CONVERSATION)
    }
    assert len(table.rows) == 7  # the Librarian's two ADK calls and the five helper calls

    # The eval notes each helper call with its model, its answer, its cost and its searches.
    assert sorted((one.helper, one.model, one.problem) for one in noted) == sorted(
        [
            ("Analyst", ANALYST_MODEL, None),
            ("Critic", CRITIC_MODEL, None),
            *[("Explorer", WEB_MODEL, None)] * 3,
        ]
    )
    assert all(one.answer is not None and one.seconds is not None for one in noted)
    assert sorted(sum(one.searches) for one in noted) == [0, 0, 2, 2, 2]
    assert sorted(row[4] for one in noted for row in one.rows) == [0, 0, 0, 0, 8000]  # cache writes

    # The key is in nothing the turn leaves behind.
    left = [caplog.text, repr(table.rows), repr([vars(one) for one in noted]), repr(world.steps)]
    assert all(cw.FAKE_KEY not in text and "OFFLINE-PROOF-NOT-A-KEY" not in text for text in left)


def test_the_find_books_log_line_of_a_claude_turn_says_how_long_each_helper_took(
    world: World, gemini_calls: list, capsys
) -> None:
    """The smoke run reads lateness from here: the same fields as on Gemini, filled."""
    _run_turn(CycleWire(world, _librarian_script()))

    (line,) = [json.loads(row) for row in capsys.readouterr().out.splitlines() if '"find_books"' in row]
    assert line["late"] == [] and line["failed"] == []
    assert {"analyst", "critic"} <= set(line["seconds"])
    assert gemini_calls == []


def test_a_cancelled_turn_closes_its_client_and_leaves_no_helper_behind(
    world: World, request: pytest.FixtureRequest, gemini_calls
) -> None:
    """The reader leaves while the web requests are out. The clients close and the turn's helper is gone from the
    turn's context. (A request already in flight is not stopped: it is paid for and ends at its own deadline.)"""
    clients: Built = request.getfixturevalue("built")
    wire = CycleWire(world, _librarian_script())
    wire.hold_web = threading.Event()
    backend = ClaudeChatBackend(api_key=cw.FAKE_KEY, http_clients=lambda: _http_pair(wire.handle))
    left_in_the_turn: list = []

    async def the_turn() -> None:
        # Read inside the turn's own task: asyncio.run copies the context, so the test's thread never sees it set.
        try:
            await chat_turn.run_turn(_plan(), MESSAGE, READER, open_conversation=backend.open)
        finally:
            left_in_the_turn.append(claude_helper._turn_helper.get())

    async def leave_mid_search() -> None:
        task = asyncio.create_task(the_turn())
        await asyncio.to_thread(wire.web_arrived.wait, 30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(leave_mid_search())
    finally:
        wire.hold_web.set()

    assert len(clients.helper) == 1 and clients.open_after() == []
    assert left_in_the_turn == [None]  # set while the turn ran (the whole-search test), reset when it ended
    assert gemini_calls == []


# --- thinking: one rule for the route ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setting", "model", "sent"),
    [
        ("off", "claude-haiku-5-5", "disabled"),
        ("", "claude-haiku-5-5", "disabled"),
        ("on", "claude-haiku-5-5", "adaptive"),
        ("off", "claude-sonnet-5-5", "adaptive"),
        ("on", "claude-sonnet-5-5", "adaptive"),
    ],
)
def test_every_helper_call_follows_the_routes_thinking_rule_and_keeps_its_answer_format(
    world: World, request: pytest.FixtureRequest, gemini_calls: list, monkeypatch, setting: str, model: str, sent: str
) -> None:
    """With CLAUDE_THINKING off the helpers without a tool (the ideas Analyst, the cycle's Critic) are told not to
    think where the model lets them (claude_chat.accepts_disabled_thinking); a call with web search (the web requests,
    the Claude Explorer tool) always thinks, so that structured output cannot make it skip its search. On, every
    request is as before (adaptive)."""
    request.getfixturevalue("built")
    monkeypatch.setenv(claude_chat.THINKING_SETTING, setting)
    for name in ("ANALYST_MODEL", "CRITIC_MODEL", claude_models.EXPLORER_MODEL_SETTING):
        monkeypatch.setenv(name, model)
    wire = CycleWire(world, _librarian_script(explorer=True))

    _run_turn(wire)

    assert sorted(kind for kind, _h, _b in wire.helper) == ["Analyst", "Critic", "Explorer", "Web", "Web", "Web"]
    for kind, _headers, body in wire.helper:
        assert body["model"] == model, kind
        searches = kind in ("Web", "Explorer")
        assert body["thinking"] == {"type": "adaptive" if searches else sent}, kind
        assert ("tools" in body) == searches, kind
        assert body["output_config"]["format"]["type"] == "json_schema", kind
    (explorer,) = wire.bodies("Explorer")
    assert explorer["tools"][0]["max_uses"] == claude_chat.EXPLORER_SEARCHES
    assert gemini_calls == []


def test_the_helpers_rule_is_the_agents_list_of_models() -> None:
    plan = claude_chat.Thinking(stopped=frozenset(), limit=claude_chat.ANSWER_FLOOR, helpers_stop=True)

    assert claude_chat.helper_thinking(plan) is claude_chat.accepts_disabled_thinking
    assert claude_chat.helper_thinking(replace(plan, helpers_stop=False)) is None


# --- the seam -----------------------------------------------------------------------------------------------------------


def test_claudes_provider_answers_failed_and_builds_no_client_without_a_turn_helper(monkeypatch) -> None:
    def no_client(*args, **kwargs):
        raise AssertionError("the provider built a client")

    monkeypatch.setattr(claude_helper, "make_client", no_client)
    monkeypatch.setenv(claude_chat.KEY_SETTING, cw.FAKE_KEY)  # there for the taking, and not taken
    question = HelperRequest(helper="Analyst", model=ANALYST_MODEL, instructions="Fixed.", text="?", answer=Brainstorm)

    answer = helpers.ask(question, provider="claude")

    assert (answer.data, answer.problem, answer.detail) == (None, "failed", "no Claude client in this turn")


def test_the_turn_helper_reaches_the_threads_of_its_turn_and_no_other() -> None:
    seen: list = []

    def helper(request: HelperRequest) -> HelperAnswer:
        seen.append(request.helper)
        return HelperAnswer(data=THREE)

    question = HelperRequest(helper="Analyst", model=ANALYST_MODEL, instructions="Fixed.", text="?", answer=Brainstorm)
    outside: list = []
    with claude_helper.serving(helper):  # type: ignore[arg-type]
        inside = helpers.ask(question, provider="claude")
        other = threading.Thread(target=lambda: outside.append(claude_helper.run(question)))  # copies no context
        other.start()
        other.join()

    assert inside.problem is None and seen == ["Analyst"]
    assert outside[0].problem == "failed"
    assert claude_helper.run(question).problem == "failed"


def test_a_gemini_turn_with_claudes_provider_registered_makes_no_claude_call(monkeypatch) -> None:
    """The reverse: Claude registered, nothing in the turn's context, the search on Gemini as before."""
    monkeypatch.delenv(eval_runner.PROVIDER_SETTING)
    made = World(
        Library([vault(), siege()]), THREE, web={"garden memoir": [web_book("Roses")]}, sources={"Roses": SOURCE}
    )
    registered = helpers._registered
    look = FindBooks(monkeypatch)
    look.install(made)
    monkeypatch.setattr(helpers, "_registered", registered)
    monkeypatch.setattr(gemini_helper, "run", made.run)
    claude_asked: list = []
    monkeypatch.setattr(claude_helper, "run", lambda request: claude_asked.append(request))

    answer = look(made, "A heist.")

    claude_calls_during_gemini_turn = len(claude_asked)
    assert claude_calls_during_gemini_turn == 0
    assert sorted(request.helper for request in made.asked) == ["Analyst", "Critic", "Explorer", "Explorer", "Explorer"]
    assert {request.max_searches for request in made.asked} == {None}  # Gemini's requests as before
    assert [book["title"] for book in answer["books"]] == ["Vault", "Roses", "Siege"]


# --- 3. The models and the search limit ------------------------------------------------------------------------------


def test_each_helper_takes_the_claude_model_of_its_role(monkeypatch) -> None:
    monkeypatch.setenv("ANALYST_IDEAS_MODEL", "gemini-other")  # Gemini's helper models never reach Claude
    monkeypatch.setenv("CRITIC_IDEAS_MODEL", "gemini-other")
    monkeypatch.setenv("ANALYST_MODEL", "claude-sonnet-5-5")
    monkeypatch.setenv("CRITIC_MODEL", "claude-opus-5-5")
    monkeypatch.setenv(claude_models.EXPLORER_MODEL_SETTING, "claude-sonnet-5")

    assert analyst.model_name("claude") == "claude-sonnet-5-5"
    assert critic.model_name("claude") == "claude-opus-5-5"
    assert web.MODELS["claude"]() == "claude-sonnet-5"
    assert analyst.model_name("gemini") == "gemini-other" and critic.model_name("gemini") == "gemini-other"


def test_an_unset_role_falls_back_to_the_routes_default_and_a_gemini_id_is_no_claude_model(monkeypatch) -> None:
    for name in ("ANALYST_MODEL", "CRITIC_MODEL", claude_models.EXPLORER_MODEL_SETTING):
        monkeypatch.delenv(name, raising=False)
    assert analyst.model_name("claude") == claude_models.DEFAULT_MODEL
    monkeypatch.setenv(claude_models.DEFAULT_MODEL_SETTING, "claude-sonnet-5-5")
    assert critic.model_name("claude") == web.MODELS["claude"]() == "claude-sonnet-5-5"

    monkeypatch.setenv(claude_models.EXPLORER_MODEL_SETTING, "gemini-3.5-flash-lite")
    asked: list = []
    answer = web.ask_the_web(WebRequest(idea=idea("A", "B", "C")), seconds=5, provider="claude", run=asked.append)
    assert asked == [] and (answer.problem, answer.detail) == ("failed", "no model for provider 'claude'")


def test_a_web_request_on_claude_names_two_searches_and_on_gemini_none() -> None:
    asked: list[HelperRequest] = []

    def run(request: HelperRequest) -> HelperAnswer:
        asked.append(request)
        return HelperAnswer(data=WebFinds(books=[]))

    for provider in ("claude", "gemini"):
        web.ask_the_web(WebRequest(idea=idea("A", "B", "C")), seconds=5, provider=provider, run=run)

    assert [(r.max_searches, r.web_search) for r in asked] == [(SEARCHES, True), (None, True)]
    assert web.CLAUDE_SEARCHES == claude_models.IDEAS_WEB_SEARCHES == SEARCHES
    assert claude_chat.EXPLORER_SEARCHES == 3  # the Explorer tool keeps its own
