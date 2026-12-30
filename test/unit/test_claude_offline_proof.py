"""An offline proof that the chat mesh runs on Claude through ADK (GH #190, slice 2).

A real `anthropic.AsyncAnthropic`, its HTTP answered by a scripted fake (`claude_wire`), is handed to ADK's real
`AnthropicLlm`, and every mesh agent is built on it through the patch point the scripted Gemini tests use
(`services._gemini`). The real mesh then runs through ADK's real runner, so ADK's request building and response parsing
and the SDK's own serialisation, headers, errors and retries are what is tested. No request leaves the process, the key
is a fake string, and nothing here changes what production runs: no agent is built on Claude outside these tests.

Where the route does not work yet, the test pins today's behaviour under a name that starts with `test_known_gap_`
and says what a later slice must change; it is meant to fail once that is done, and then be turned round.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import traceback
from pathlib import Path
from uuid import UUID

import pytest
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from agentic_librarian.agents import runtime, services
from agentic_librarian.agents.metering import metered_runner
from agentic_librarian.core.provider_errors import mentions_account_problem, status_code_of
from agentic_librarian.core.user_context import as_user
from test.unit import claude_wire as cw
from test.unit.adk_scripted import capture_usage, record_tool, row_tuples
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "no_anthropic_env")

SNAPSHOT = Path(__file__).resolve().parents[1] / "data" / "chat" / "claude_wire_requests.json"
GEMINI_SNAPSHOT = SNAPSHOT.with_name("gemini_wire_requests.json")
AGENTS = ("librarian", "analyst", "critic", "explorer")
USER = UUID("00000000-0000-4000-8000-0000000001b1")
TARGETS = {"tropes": ["found family"], "styles": [], "session_constraints": []}
REPLY = "Try The Lantern Keeper."
SCHEMA_NOTE = "you must provide your final response using the set_model_response tool"
NO_ANALYST_RESULT = "The Analyst returned no result: its answer was not in its required format. Carry on without it."
# Headers whose values depend on the machine or the SDK's patch version; only their presence is pinned.
_VARYING_HEADERS = re.compile(r"^(user-agent|x-stainless-.*|content-length|host)$")


@pytest.fixture
def no_anthropic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cw.scrub_anthropic_env(monkeypatch)


@pytest.fixture
def wire() -> cw.ClaudeWire:
    return cw.ClaudeWire()


@pytest.fixture
def on_claude(wire: cw.ClaudeWire, monkeypatch: pytest.MonkeyPatch):
    """Every agent built from here on runs on `AnthropicLlm` around one real client on the fake wire."""
    client = cw.claude_client(wire)
    cw.seat_claude(monkeypatch, client)
    return client


def _first_requests(wire: cw.ClaudeWire) -> dict:
    """Each agent of a freshly built mesh run alone on 'hello'; the first request it sent, or the error it raised."""
    mesh = services.create_agent_mesh()
    found: dict = {}
    for key in AGENTS:
        agent = mesh[key]
        wire.scripts[agent.name] = [cw.message(cw.text_block("{}"), usage=cw.usage(1, 1))]
        before = len(wire.sent)

        async def run(agent=agent) -> None:
            runner = Runner(app_name="wire", agent=agent, session_service=InMemorySessionService())
            session = await runner.session_service.create_session(app_name="wire", user_id="reader")
            message = types.Content(role="user", parts=[types.Part(text="hello")])
            async for _ in runner.run_async(user_id="reader", session_id=session.id, new_message=message):
                pass

        try:
            asyncio.run(run())
            raised = None
        except Exception as exc:  # noqa: BLE001 - what an agent raises is part of what is pinned
            raised = f"{type(exc).__name__}: {exc}"
        sent = wire.sent[before:]
        if not sent:
            found[agent.name] = {"raised": raised, "requests_sent": 0}
            continue
        first = sent[0]
        body = dict(first.body)
        system = cw.system_text(body)
        body.pop("system", None)
        found[agent.name] = {
            "raised": raised,
            "url": first.url,
            "headers": {
                name: ("<varies>" if _VARYING_HEADERS.match(name) else value)
                for name, value in sorted(first.headers.items())
                if name != "authorization"
            },
            "authorization_is_the_explicit_key": first.headers.get("authorization") == f"Bearer {cw.FAKE_KEY}",
            "system_sha256": hashlib.sha256(system.encode("utf-8")).hexdigest(),
            "body": body,
        }
    return found


def write_snapshot(wire: cw.ClaudeWire) -> None:
    """Write the requests to the snapshot file (run with this module's fixtures in place)."""
    SNAPSHOT.write_text(
        json.dumps(_first_requests(wire), indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )


def _gemini_declarations(agent: str) -> list[dict]:
    snapshot = json.loads(GEMINI_SNAPSHOT.read_text(encoding="utf-8"))
    tools = snapshot[agent]["config"].get("tools", [])
    return [d for tool in tools for d in tool.get("function_declarations") or []]


async def _turn(message: str = "Another like that?", runner: Runner | None = None) -> str:
    with as_user(USER):
        conversation = await runtime.astart_conversation(user_id=str(USER), runner=runner or runtime.build_runner())
        return await conversation.asend(message)


def _script_full_turn(wire: cw.ClaudeWire) -> None:
    """The Librarian asks the Analyst; then the Critic and `recall_pitches` in ONE reply; then answers."""
    wire.scripts["Librarian"] = [
        cw.message(
            cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}),
            usage=cw.usage(100, 10, cache_read=1000, cache_write=50),
        ),
        cw.message(
            cw.tool_use_block("toolu_L2a", "Critic", {"request": "rank"}),
            cw.tool_use_block("toolu_L2b", "recall_pitches", {"description": "orchard"}),
            usage=cw.usage(200, 20, cache_read=1100),
        ),
        cw.message(cw.text_block(REPLY), usage=cw.usage(300, 30)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(11, 1)),
    ]
    wire.scripts["Critic"] = [
        cw.message(
            cw.tool_use_block(
                "toolu_C1", "check_reading_history", {"title": "The Lantern Keeper", "author": "A. Writer"}
            ),
            usage=cw.usage(21, 2),
        ),
        cw.message(cw.text_block("1. The Lantern Keeper"), usage=cw.usage(22, 2)),
    ]


@pytest.fixture
def tools_recorded(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The database-backed tools the scripted turns call, replaced by recorders (before the mesh is built)."""
    return {
        "recall_pitches": record_tool(monkeypatch, "recall_pitches", [{"title": "The Quiet Orchard", "status": "x"}]),
        "check_reading_history": record_tool(monkeypatch, "check_reading_history", {"read": False}),
    }


# --- 1. Declarations ------------------------------------------------------------------------------


def test_each_agents_first_request_to_claude_matches_the_snapshot(wire: cw.ClaudeWire, on_claude) -> None:
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert _first_requests(wire) == expected


def test_claude_is_sent_the_same_tools_and_system_prompt_as_gemini() -> None:
    """ADK passes each declaration through unchanged: the same names, in the same order, the same descriptions, and an
    input schema equal to the `parameters_json_schema` Gemini gets. The system prompts hash the same."""
    claude = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    gemini = json.loads(GEMINI_SNAPSHOT.read_text(encoding="utf-8"))
    for agent in ("Librarian", "Analyst", "Critic"):
        sent = claude[agent]["body"]["tools"]
        declared = _gemini_declarations(agent)
        assert [t["name"] for t in sent] == [d["name"] for d in declared]
        assert [t["description"] for t in sent] == [d.get("description", "") for d in declared]
        assert [t["input_schema"] for t in sent] == [d["parameters_json_schema"] for d in declared]
        assert claude[agent]["system_sha256"] == gemini[agent]["config"]["system_instruction_sha256"]


def _refs(schema: object) -> list[str]:
    if isinstance(schema, dict):
        return [v for k, v in schema.items() if k == "$ref"] + [r for v in schema.values() for r in _refs(v)]
    if isinstance(schema, list):
        return [r for v in schema for r in _refs(v)]
    return []


def test_every_tool_has_a_shape_claude_takes() -> None:
    """Claude wants a tool name of at most 64 letters, digits, `_` or `-`, and an input schema that is an object at the
    top with no combinator there. Every `$ref` must point into the schema's own `$defs`."""
    claude = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for agent in ("Librarian", "Analyst", "Critic"):
        for tool in claude[agent]["body"]["tools"]:
            schema = tool["input_schema"]
            assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", tool["name"]), tool["name"]
            assert tool["description"], tool["name"]
            assert schema["type"] == "object", tool["name"]
            assert not {"anyOf", "oneOf", "allOf"} & set(schema), tool["name"]
            for ref in _refs(schema):
                assert ref.startswith("#/$defs/") and ref.removeprefix("#/$defs/") in schema.get("$defs", {}), ref


def test_as_built_no_agent_asks_for_thinking_or_sends_sampling_settings() -> None:
    """No agent of the plain mesh sets a thinking config, so ADK leaves `thinking` out, and nothing sends temperature,
    top_p or top_k (the SDK's API version 2026-10-21 has none). Left out is NOT off on the 5.x models: they think when
    the field is missing (the API's thinking pages, read 2026-12-30). The Claude route decides per model
    (`claude_chat.thinking_plan`)."""
    claude = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    for agent in ("Librarian", "Analyst", "Critic"):
        body = claude[agent]["body"]
        assert sorted(body) == ["max_tokens", "messages", "model", "tool_choice", "tools"]
        assert body["tool_choice"] == {"type": "auto"}
        assert body["max_tokens"] == 8192  # AnthropicLlm's own default: no agent sets max_output_tokens
        assert claude[agent]["headers"]["anthropic-version"] == "2026-10-21"


# --- 2 and 3. Agents as tools, parallel tool calls ------------------------------------------------


def test_a_scripted_turn_runs_the_whole_mesh_on_claude(wire: cw.ClaudeWire, on_claude, tools_recorded) -> None:
    _script_full_turn(wire)

    reply = asyncio.run(_turn())

    assert reply == REPLY
    assert not wire.leftovers()
    assert [(s.agent, len(s.body["messages"])) for s in wire.sent] == [
        ("Librarian", 1),
        ("Analyst", 1),  # a nested run: the Analyst sees only what the Librarian asked
        ("Librarian", 3),
        ("Critic", 1),
        ("Critic", 3),
        ("Librarian", 5),
    ]
    assert wire.bodies("Analyst")[0]["messages"] == [{"role": "user", "content": [{"type": "text", "text": "gentle"}]}]
    librarian = wire.bodies("Librarian")
    # The Analyst's structured answer comes back as the Librarian's tool result.
    assert librarian[1]["messages"][2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_L1", "content": json.dumps(TARGETS), "is_error": False}
        ],
    }
    # Two tool calls in one reply: the reply goes back unchanged, then ONE user message holds both results, in the
    # order of the calls and with nothing before them, as Claude requires.
    assert librarian[2]["messages"][3] == {
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "toolu_L2a", "name": "Critic", "input": {"request": "rank"}},
            {"type": "tool_use", "id": "toolu_L2b", "name": "recall_pitches", "input": {"description": "orchard"}},
        ],
    }
    assert librarian[2]["messages"][4] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "toolu_L2a", "content": "1. The Lantern Keeper", "is_error": False},
            {
                "type": "tool_result",
                "tool_use_id": "toolu_L2b",
                "content": json.dumps([{"title": "The Quiet Orchard", "status": "x"}]),
                "is_error": False,
            },
        ],
    }
    # The nested Critic ran its own tool loop.
    assert wire.bodies("Critic")[1]["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "toolu_C1", "content": '{"read": false}', "is_error": False}
    ]
    assert len(tools_recorded["recall_pitches"]) == len(tools_recorded["check_reading_history"]) == 1
    assert all(seen.user_id == USER and seen.off_loop for seen in sum(tools_recorded.values(), []))


# --- 4. The answer format -------------------------------------------------------------------------


def test_the_analyst_is_asked_for_its_answer_through_set_model_response() -> None:
    """Claude cannot take an answer schema beside function tools here, so ADK adds its `set_model_response` tool and a
    line to the system prompt; the same as on Gemini 3.1 flash-lite (see the Gemini snapshot). AnthropicLlm's own
    `structured_output` tool is used only when an agent has a schema and NO tools, which no chat agent has."""
    analyst = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["Analyst"]["body"]
    set_response = analyst["tools"][0]
    assert set_response["name"] == "set_model_response"
    assert sorted(set_response["input_schema"]["properties"]) == ["session_constraints", "styles", "tropes"]
    assert "structured_output" not in [t["name"] for t in analyst["tools"]]
    assert analyst["tool_choice"] == {"type": "auto"}


def test_the_schema_note_is_in_the_analysts_system_prompt(wire: cw.ClaudeWire, on_claude, tools_recorded) -> None:
    _script_full_turn(wire)
    asyncio.run(_turn())
    assert SCHEMA_NOTE in cw.system_text(wire.bodies("Analyst")[0])


def test_an_analyst_answer_in_prose_becomes_an_error_result_the_librarian_carries_on_from(
    wire: cw.ClaudeWire, on_claude, caplog: pytest.LogCaptureFixture
) -> None:
    """`services._specialist_schema_failure` (and its private coupling `_raised_by_schema_check`) works on this route:
    the prose fails AgentTool's schema check, the Librarian gets a short error result and the turn goes on."""
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}), usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [cw.message(cw.text_block("Gentle books with found family."), usage=cw.usage(1, 1))]

    with caplog.at_level(logging.WARNING, logger=services.__name__):
        reply = asyncio.run(_turn())

    assert reply == REPLY
    result = wire.bodies("Librarian")[1]["messages"][2]["content"][0]
    assert result["tool_use_id"] == "toolu_L1"
    assert json.loads(result["content"]) == {"error": NO_ANALYST_RESULT}
    assert result["is_error"] is False  # ADK marks only an MCP-style error result
    assert "Gentle books" not in json.dumps(wire.bodies("Librarian")[1])
    assert "answered outside its output schema" in caplog.text


def test_an_invalid_set_model_response_call_goes_back_to_the_analyst_to_fix(wire: cw.ClaudeWire, on_claude) -> None:
    """ADK's set_model_response validates the call and sends the error back as a tool result; the Analyst tries again
    in the same nested run, and only the valid answer reaches the Librarian."""
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}), usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(
            cw.tool_use_block("toolu_A1", "set_model_response", {"tropes": "found family"}), usage=cw.usage(1, 1)
        ),
        cw.message(cw.tool_use_block("toolu_A2", "set_model_response", TARGETS), usage=cw.usage(1, 1)),
    ]

    assert asyncio.run(_turn()) == REPLY

    retry = wire.bodies("Analyst")[1]["messages"][-1]["content"][0]
    assert retry["tool_use_id"] == "toolu_A1"
    assert "Validation Error found" in retry["content"]
    assert retry["is_error"] is False
    assert wire.bodies("Librarian")[1]["messages"][2]["content"][0]["content"] == json.dumps(TARGETS)


# --- 5. Thinking ------------------------------------------------------------------------------------


def _runner_with_librarian_config(config: types.GenerateContentConfig) -> Runner:
    """The production runner, its Librarian given a generate-content config (what slice 3 would set)."""
    mesh = services.create_agent_mesh()
    mesh["librarian"].generate_content_config = config
    return metered_runner(mesh["librarian"], runtime.APP_NAME, InMemorySessionService())


def test_an_automatic_thinking_budget_becomes_adaptive_thinking(wire: cw.ClaudeWire, on_claude) -> None:
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]
    config = types.GenerateContentConfig(thinking_config=types.ThinkingConfig(thinking_budget=-1), temperature=0.2)

    with pytest.warns(UserWarning, match="Sampling parameters"):
        asyncio.run(_turn(runner=_runner_with_librarian_config(config)))

    body = wire.bodies("Librarian")[0]
    assert body["thinking"] == {"type": "adaptive", "display": "summarized"}
    assert "temperature" not in body


def test_thinking_blocks_go_back_to_claude_unchanged_within_the_turn(wire: cw.ClaudeWire, on_claude) -> None:
    """Claude checks that a turn's earlier thinking comes back as it was sent, signature included; redacted thinking
    comes back as the same opaque blob."""
    asked = [
        cw.thinking_block("The reader wants gentle books.", "sig-abc"),
        {"type": "redacted_thinking", "data": "opaque-redacted-blob"},
        cw.tool_use_block("toolu_L1", "Analyst", {"request": "gentle"}),
    ]
    wire.scripts["Librarian"] = [
        cw.message(*asked, usage=cw.usage(1, 1)),
        cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1)),
    ]
    wire.scripts["Analyst"] = [
        cw.message(cw.tool_use_block("toolu_A1", "set_model_response", TARGETS), usage=cw.usage(1, 1))
    ]

    asyncio.run(_turn())

    assert wire.bodies("Librarian")[1]["messages"][1] == {"role": "assistant", "content": asked}


def test_the_readers_reply_leaves_out_claudes_thinking(wire: cw.ClaudeWire, on_claude) -> None:
    """Turned round in slice 3 (step 5): ADK keeps a thinking block as a text part marked `thought`, and
    `LibrarianConversation.asend` now leaves such parts out, as AgentTool does for the specialists' answers. The whole
    turn's search for thinking text is `test_claude_thinking.test_thinking_text_is_in_no_output_of_a_whole_turn`."""
    wire.scripts["Librarian"] = [
        cw.message(cw.thinking_block("Private reasoning.", "sig-1"), cw.text_block(REPLY), usage=cw.usage(1, 1))
    ]

    assert asyncio.run(_turn()) == REPLY


# --- 6. Usage rows ------------------------------------------------------------------------------------


def test_usage_rows_of_a_claude_turn(
    wire: cw.ClaudeWire, on_claude, tools_recorded, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One row per model call, nested agents included, with the reader and the conversation, and the answering model.
    Turned round in slice 3: a runner built for Claude (`metered_runner(..., vendor="anthropic")`, as the Claude chat
    backend builds it) writes vendor `anthropic` and the route's key source. STILL A GAP (step 6, a migration): ADK
    folds cache reads and writes into the prompt count, so a row's input (1150 = 100 + 1000 read + 50 written) is every
    input token, as the spec asks, but cannot be priced alone (reads bill at a tenth, writes above the input rate). ADK
    keeps both counts on the response for a meter to read once the columns exist."""
    rows = capture_usage(monkeypatch)
    conversation = UUID("00000000-0000-4000-8000-0000000001c1")
    _script_full_turn(wire)

    async def turn() -> str:
        with as_user(USER):
            runner = metered_runner(
                services.create_agent_mesh()["librarian"],
                runtime.APP_NAME,
                InMemorySessionService(),
                vendor="anthropic",
            )
            conv = await runtime.astart_conversation(user_id=str(USER), runner=runner, session_id=conversation.hex)
            return await conv.asend("Another like that?")

    asyncio.run(turn())

    librarian, specialist = cw.LIBRARIAN_MODEL, cw.SPECIALIST_MODEL
    assert row_tuples(rows) == sorted(
        [
            ("anthropic", librarian, 1150, 10, USER, conversation, "app"),
            ("anthropic", librarian, 1300, 20, USER, conversation, "app"),
            ("anthropic", librarian, 300, 30, USER, conversation, "app"),
            ("anthropic", specialist, 11, 1, USER, conversation, "app"),  # Analyst (nested)
            ("anthropic", specialist, 21, 2, USER, conversation, "app"),  # Critic (nested)
            ("anthropic", specialist, 22, 2, USER, conversation, "app"),  # Critic (nested)
        ]
    )


def test_adk_keeps_the_cache_counts_on_a_claude_response() -> None:
    from anthropic import types as anthropic_types
    from google.adk.models.anthropic_llm import message_to_generate_content_response

    response = message_to_generate_content_response(
        anthropic_types.Message.model_validate(
            {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": cw.LIBRARIAN_MODEL,
                "content": [cw.text_block("hi")],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": cw.usage(100, 10, cache_read=1000, cache_write=50),
            }
        )
    )
    usage = response.usage_metadata
    assert (usage.prompt_token_count, usage.candidates_token_count, usage.total_token_count) == (1150, 10, 1160)
    assert usage.cached_content_token_count == 1000
    assert usage.cache_creation_input_tokens == 50
    assert response.cache_creation_token_count == 50


# --- 7. The Explorer ----------------------------------------------------------------------------------


def test_adks_explorer_agent_cannot_run_on_claude_so_the_claude_route_holds_a_function_tool(
    wire: cw.ClaudeWire, on_claude
) -> None:
    """ADK's Explorer agent searches with Google's built-in tool. On a Claude model building the mesh raises nothing,
    but when the Librarian calls it, ADK's GoogleSearchTool refuses a non-Gemini model with a ValueError before any
    request is made, and the whole turn fails. Turned round in slice 3: the Claude route never builds this agent; it
    hands the Librarian the Explorer as a function tool over Claude's own web search, and a whole turn with the
    Explorer completes (`test_claude_chat.test_a_whole_turn_runs_on_claude_with_the_explorer_as_a_function_tool`).
    This test keeps the reason on record: should ADK ever run its Explorer on Claude, it fails and can go."""
    mesh = services.create_agent_mesh()
    assert type(mesh["explorer"].model).__name__ == "AnthropicLlm"
    wire.scripts["Librarian"] = [
        cw.message(cw.tool_use_block("toolu_L1", "Explorer", {"request": "new gentle books"}), usage=cw.usage(1, 1))
    ]

    with pytest.raises(ValueError, match=f"Google search tool is not supported for model {cw.EXPLORER_MODEL}"):
        asyncio.run(_turn())

    assert [s.agent for s in wire.sent] == ["Librarian"]


# --- 8. No key in any output --------------------------------------------------------------------------


def test_an_explicit_base_url_and_key_win_over_the_environment(
    wire: cw.ClaudeWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://redirected.invalid")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-from-the-environment")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-from-the-environment")
    cw.seat_claude(monkeypatch, cw.claude_client(wire))
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]

    asyncio.run(_turn())

    (sent,) = wire.sent
    assert sent.url == f"{cw.BASE_URL}/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {cw.FAKE_KEY}"


def test_known_gap_environment_headers_reach_an_explicit_client_and_can_replace_its_key(
    wire: cw.ClaudeWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KNOWN GAP (slice 3, before any reader's key is used): `ANTHROPIC_CUSTOM_HEADERS` is merged UNDER explicit
    `default_headers`, so passing `default_headers={}` stops nothing. A header from the environment is added to every
    request, and an `Authorization` line there replaces the explicit key (anthropic 2.25.0, `_client.py` ~622-629). The
    Claude route must refuse to build a client while that variable is set, or rebuild the headers itself."""
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-From-Env: injected\nAuthorization: Bearer sk-ant-from-env")
    cw.seat_claude(monkeypatch, cw.claude_client(wire))
    wire.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(1, 1))]

    asyncio.run(_turn())

    (sent,) = wire.sent
    assert sent.headers["x-from-env"] == "injected"
    assert sent.headers["authorization"] == "Bearer sk-ant-from-env"


def _patch_adk_tracer(monkeypatch: pytest.MonkeyPatch, tracer: object) -> None:
    """Point ADK's module-level tracer at `tracer` for one test, without touching the global tracer provider (which
    can be set once per process, and which the eval's tracing tests rely on)."""
    from google.adk.flows.llm_flows.tools import _batch_executor
    from google.adk.telemetry import tracing as adk_tracing

    monkeypatch.setattr(adk_tracing, "tracer", tracer)
    monkeypatch.setattr(_batch_executor, "tracer", tracer)


def _span_text(spans: list) -> str:
    parts = []
    for span in spans:
        parts.append(f"{span.name} {dict(span.attributes or {})} {span.status.description}")
        parts.extend(f"{event.name} {dict(event.attributes or {})}" for event in span.events)
    return "\n".join(parts)


def test_no_key_in_anything_a_turn_produces(
    wire: cw.ClaudeWire, tools_recorded, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A successful turn and three failed ones (401, 429, 529), with a recognisable fake key passed explicitly. The key
    must appear in no log record at DEBUG (ours, ADK's, the SDK's, httpx2's), no repr of the model, client, agents or
    runner, no usage row, no exception text or traceback, and no span: neither ADK's (with message content captured, as
    the eval runs) nor the SDK's own (with request and response content on), nor the eval's model facts.

    The positive controls show the search would find it: the key is on the wire, in the client's fields and in the
    error's request headers. Those two are the residuals slice 3 must keep out of every log (issues.md, #190)."""
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from agentic_librarian.evals.runner import attach_model_facts

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setenv("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY")
    _patch_adk_tracer(monkeypatch, provider.get_tracer("google.adk"))
    client = cw.claude_client(
        wire, open_telemetry={"tracer_provider": provider, "traces": {"enabled": True, "content_mode": "content"}}
    )
    cw.seat_claude(monkeypatch, client)
    rows = capture_usage(monkeypatch)
    for name in ("", "anthropic", "httpx2", "google_adk", "google", "agentic_librarian"):
        caplog.set_level(logging.DEBUG, logger=name)

    outputs: dict[str, str] = {}
    _script_full_turn(wire)
    mesh = services.create_agent_mesh()
    attach_model_facts(mesh["librarian"])
    runner = metered_runner(mesh["librarian"], runtime.APP_NAME, InMemorySessionService())
    assert asyncio.run(_turn(runner=runner)) == REPLY

    failures = {
        401: cw.error(401, "authentication_error", "invalid x-api-key"),
        429: cw.error(429, "rate_limit_error", "Number of request tokens has exceeded your limit."),
        529: cw.error(529, "overloaded_error", "Overloaded"),
    }
    errors = {}
    for status, answer in failures.items():
        wire.scripts["Librarian"] = [answer]
        with pytest.raises(Exception) as caught:  # noqa: PT011 - every SDK error is under test
            asyncio.run(_turn(runner=runner))
        errors[status] = caught.value
        # As chat/stream.py logs a failed turn.
        logging.getLogger("agentic_librarian.chat.stream").warning("chat turn failed", exc_info=caught.value)
        outputs[f"error {status}"] = "\n".join(
            [str(caught.value), repr(caught.value), "".join(traceback.format_exception(caught.value))]
        )

    outputs["logs"] = caplog.text + "\n".join(str(r.args) for r in caplog.records)
    outputs["reprs"] = "\n".join(
        [repr(client), repr(mesh["librarian"].model), mesh["librarian"].model.model_dump_json(), repr(runner)]
        + [repr(agent) for agent in mesh.values()]
    )
    outputs["usage rows"] = "\n".join(repr(vars(row)) for row in rows)
    spans = exporter.get_finished_spans()
    outputs["spans"] = _span_text(spans)

    for where, text in outputs.items():
        assert cw.FAKE_KEY not in text, where
        assert "OFFLINE-PROOF-NOT-A-KEY" not in text, where
    # The captures are real: logs at DEBUG from all three layers, spans from ADK, the SDK and the eval's facts.
    assert {"anthropic._base_client", "google_adk.google.adk.models.anthropic_llm"} <= {r.name for r in caplog.records}
    assert any(s.instrumentation_scope.name == "com.anthropic.sdk.python" for s in spans)
    assert any(s.instrumentation_scope.name == "google.adk" for s in spans)
    assert "shelfwright.model_version" in outputs["spans"] and cw.LIBRARIAN_MODEL in outputs["spans"]
    # Positive controls, and the residuals: the key is on the wire, in the client's fields and on each error.
    assert all(s.headers["authorization"] == f"Bearer {cw.FAKE_KEY}" for s in wire.sent)
    assert cw.FAKE_KEY in str(vars(client))
    assert all(cw.FAKE_KEY in str(dict(exc.request.headers)) for exc in errors.values())


def test_a_traceback_rendered_with_locals_shows_no_key(wire: cw.ClaudeWire, on_claude) -> None:
    """Some error reporters render each frame's locals. Even so the key does not show: the SDK raises its status error
    `from None`, and the client, request and headers objects in the frames print without it. This rests on those reprs,
    so the Claude route should still raise its own error `from None` (ChatBackendError's rule)."""
    wire.scripts["Librarian"] = [cw.error(401, "authentication_error", "invalid x-api-key")]

    with pytest.raises(Exception) as caught:  # noqa: PT011
        asyncio.run(_turn())

    rendered = "".join(traceback.TracebackException.from_exception(caught.value, capture_locals=True).format())
    assert "AuthenticationError" in rendered
    assert cw.FAKE_KEY not in rendered


# --- 9. Errors ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind", "text", "error_class", "attempts"),
    [
        (401, "authentication_error", "invalid x-api-key", "AuthenticationError", 1),
        (429, "rate_limit_error", "Number of request tokens has exceeded your limit.", "_AnthropicRateLimitError", 3),
        (529, "overloaded_error", "Overloaded", "OverloadedError", 3),
    ],
)
def test_what_a_claude_error_looks_like_to_the_turn(
    wire: cw.ClaudeWire,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    kind: str,
    text: str,
    error_class: str,
    attempts: int,
) -> None:
    """With the SDK's default retries (2), what reaches `asend`. The SDK retries 429 and every 5xx itself (529 too, which
    our Gemini RETRY_OPTIONS list does not name), 3 attempts in all against the 5 our Gemini calls get; ADK adds no
    retry of its own, and wraps a 429 in its own subclass with a link to Anthropic's docs in front of the message. Our
    `status_code_of` reads the status; `mentions_account_problem` does NOT see the 401 (its markers say "api key" and
    "api_key", Claude says "x-api-key"), so slice 3 needs its own sorting into ChatBackendError kinds."""
    import anthropic

    cw.seat_claude(monkeypatch, cw.claude_client(wire, max_retries=anthropic.DEFAULT_MAX_RETRIES))
    # A server-sent wait of 1 ms keeps the SDK's retries from sleeping its backoff.
    wire.scripts["Librarian"] = [cw.error(status, kind, text, {"retry-after-ms": "1"})] * 3

    with pytest.raises(anthropic.APIStatusError) as caught:
        asyncio.run(_turn())

    assert type(caught.value).__name__ == error_class
    assert len(wire.sent) == attempts
    assert status_code_of(caught.value) == status
    assert caught.value.body == {"type": "error", "error": {"type": kind, "message": text}}
    assert mentions_account_problem(caught.value) is False
    if status == 429:
        assert str(caught.value).startswith("On how to mitigate this issue")


def test_known_gap_the_sdk_waits_as_long_as_the_server_says() -> None:
    """KNOWN GAP (slice 3): the SDK sleeps any `retry-after` before a retry, uncapped (anthropic 2.25.0
    `_calculate_retry_timeout`), the trap `llm_retry` documents for the Interactions API (a 120 s header slept inside a
    300 s Cloud Run deadline). The Claude route must set `max_retries` and its own cap, or its own retry."""
    import httpx2
    from anthropic._models import FinalRequestOptions

    client = cw.claude_client(cw.ClaudeWire(), max_retries=2)
    options = FinalRequestOptions.construct(method="post", url="/v1/messages")

    assert client._calculate_retry_timeout(2, options, httpx2.Headers({"retry-after": "120"})) == 120.0
