"""Who answered a stored reply (GH #190 slice 7, S4; ADR-146): stored with it and streamed, only when the turn was not
a plain Gemini turn.

Through the real endpoint, `chat.turn.run_turn` and `chat.stream`, on the harnesses of slices 1 and 2: Gemini's backend
on scripted models, the web route's Claude backend on the fake Claude API. The stored messages are captured where
`transcript.append_message` is called (`adk_scripted.capture_transcript`, which records what each reply was given);
the reading back is `transcript.messages_with_recommendations`, with its two reads faked here and run for real on
Postgres in `test/integration/test_messages_answered_by_db.py` (CI only).
"""

# ruff: noqa: F811 - the fixtures `client`, `mesh` and `opened` are imported from the slice-1 tests and taken as
# test arguments, which ruff reads as redefinitions.
from __future__ import annotations

import json
import logging
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents import services
from agentic_librarian.chat import routing, transcript
from agentic_librarian.chat.backend import ERROR_KINDS, GEMINI_APP_ROUTE
from agentic_librarian.chat.transcript import AnsweredBy, TurnContext
from agentic_librarian.core import claude_models
from test.unit import claude_wire as cw
from test.unit.chat_conformance import REPLY, USER, Reply
from test.unit.test_api_chat_claude_fallback import (
    FAILURES,
    FALLS_BACK,
    MESSAGE,
    PHRASE,
    STOPS,
    Wire,
    _tool_then,
    frames_of,
)
from test.unit.test_api_chat_claude_route import (
    KEY,
    OTHER,
    _allow,
    _post,
    claude_ready,  # noqa: F401 - a fixture, used by pytestmark
    client,  # noqa: F401 - a fixture
    mesh,  # noqa: F401 - a fixture
    opened,  # noqa: F401 - a fixture
)
from test.unit.test_gemini_wire_requests import wire_env  # noqa: F401 - a fixture, used by pytestmark

pytestmark = pytest.mark.usefixtures("wire_env", "claude_ready")

HAIKU = claude_models.PRESETS["economy"]["librarian"]
NOT_PASSED = "not passed"  # what the transcript fake records for a reply stored without `answered_by`


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    made = Wire()
    made.seat(monkeypatch)
    _allow(monkeypatch, USER)
    return made


def _answered_frames(body: str) -> list[dict]:
    return [data for event, data in frames_of(body) if event == "answered_by"]


def _assert_clean(who: AnsweredBy) -> None:
    """No key, no account id, no reader text: a provider and model name, a key source and a reason word."""
    text = json.dumps(who.as_dict())
    for leaked in (KEY, "OFFLINE-PROOF", str(USER), USER.hex, PHRASE, MESSAGE):
        assert leaked not in text
    assert who.provider in ("anthropic", "gemini") and who.key_source in ("app", "reader")
    assert who.fallback_reason is None or who.fallback_reason in ERROR_KINDS | {"no_key", "settings", "warm_failed"}


# --- 3. Each kind of turn stores exactly its four values and streams the same ------------------------------------


@pytest.mark.parametrize("preset", ["economy", "balanced"])
def test_a_claude_turn_stores_and_streams_anthropic_its_librarians_model_and_the_apps_key(
    client, mesh, wire: Wire, monkeypatch, preset: str
) -> None:
    monkeypatch.setenv(claude_models.PRESET_SETTING, preset)
    wire.claude.scripts["Librarian"] = [cw.message(cw.text_block(REPLY), usage=cw.usage(10, 1))]

    body = _post(client, MESSAGE)

    expected = AnsweredBy("anthropic", claude_models.PRESETS[preset]["librarian"], "app", None)
    assert mesh.stored.answered_by == [expected]
    assert _answered_frames(body) == [expected.as_dict()]
    events = [event for event, _ in frames_of(body)]
    assert events.index("answered_by") == events.index("text") + 1  # after the reply, before done
    _assert_clean(expected)


@pytest.mark.parametrize("name", FALLS_BACK)
def test_a_fallback_turn_stores_and_streams_geminis_model_and_the_kind(client, mesh, wire: Wire, name: str) -> None:
    failure, kind = FAILURES[name]
    wire.claude.scripts["Librarian"] = list(failure)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])

    body = _post(client, MESSAGE)

    expected = AnsweredBy("gemini", services.model_for("librarian"), "app", kind)
    assert expected.model == "gemini-3.5-flash-lite"  # production's Librarian model, as `_allow` sets it
    assert mesh.stored.answered_by == [expected]
    assert _answered_frames(body) == [expected.as_dict()]
    _assert_clean(expected)


def test_a_turn_that_could_not_start_on_claude_stores_unavailable(client, mesh, wire: Wire, monkeypatch) -> None:
    from agentic_librarian.agents import claude_client

    async def refused(*_args, **_kwargs):
        raise ValueError("refused")

    monkeypatch.setattr(claude_client, "make_async_client", refused)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])

    body = _post(client, MESSAGE)

    expected = AnsweredBy("gemini", services.model_for("librarian"), "app", "unavailable")
    assert mesh.stored.answered_by == [expected] and _answered_frames(body) == [expected.as_dict()]


@pytest.mark.parametrize(
    ("setting", "reason"),
    [({routing.KEY_SETTING: ""}, "no_key"), ({claude_models.PRESET_SETTING: "Best"}, "settings")],
    ids=["no_key", "settings"],
)
def test_a_listed_accounts_turn_with_claude_not_set_up_stores_geminis_model_and_the_reason(
    client, mesh, opened, monkeypatch, setting: dict, reason: str
) -> None:
    _allow(monkeypatch, USER)
    for name, value in setting.items():
        monkeypatch.setenv(name, value)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])

    body = _post(client, MESSAGE)

    assert opened.routes == [GEMINI_APP_ROUTE] and opened.plans[-1].unavailable == reason
    expected = AnsweredBy("gemini", services.model_for("librarian"), "app", reason)
    assert mesh.stored.answered_by == [expected] and _answered_frames(body) == [expected.as_dict()]
    _assert_clean(expected)


@pytest.mark.parametrize("name", STOPS)
def test_a_turn_that_stops_stores_no_reply_so_no_values(client, mesh, wire: Wire, name: str) -> None:
    failure, _kind = FAILURES[name]
    _tool_then(wire, failure)

    body = _post(client, MESSAGE)

    assert mesh.stored == [] and mesh.stored.answered_by == []
    assert _answered_frames(body) == []


# --- 2. A plain Gemini turn: nothing new, for any reader not on a valid list --------------------------------------


@pytest.mark.parametrize(
    "allowed", [None, "", f"{USER},not-an-account", str(OTHER)], ids=["unset", "blank", "malformed", "another_account"]
)
def test_a_plain_gemini_turn_stores_its_reply_as_before_and_streams_no_answered_by(
    client, mesh, opened, monkeypatch, allowed: str | None
) -> None:
    monkeypatch.setenv(routing.KEY_SETTING, KEY)
    if allowed is not None:
        monkeypatch.setenv(routing.ALLOW_SETTING, allowed)
    mesh.script("Librarian", [Reply(REPLY, 12, 2)])

    body = _post(client, MESSAGE)

    assert opened.plans[-1].route == GEMINI_APP_ROUTE and opened.plans[-1].unavailable is None
    assert mesh.stored.answered_by == [NOT_PASSED]  # `append_message` called exactly as before: no new argument
    assert "answered_by" not in body


# --- The reading back: `answered_by` on the messages a conversation returns ----------------------------------------


TURN_A, TURN_B = UUID("00000000-0000-4000-8000-00000000a001"), UUID("00000000-0000-4000-8000-00000000a002")
CTX = TurnContext(
    conversation_id=uuid4(),
    history=[
        {"role": "user", "content": "q1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
    ],
    message_turn_ids=(None, TURN_A, None, TURN_B),
)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> dict:
    """The two reads of `messages_with_recommendations` faked: no book rows, and who answered as the test says."""
    said: dict = {}

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Manager:
        def get_session(self):
            return _Session()

    monkeypatch.setattr(transcript, "db_manager", _Manager())
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: USER)
    monkeypatch.setattr(transcript, "_book_rows", lambda session, user_id, turn_ids: {})
    monkeypatch.setattr(transcript, "_answered_by", lambda conversation_id, turn_ids: dict(said))
    monkeypatch.setattr(routing, "claude_in_use", lambda settings=None: True)
    return said


def test_messages_without_anyone_saying_who_answered_are_byte_for_byte_as_before(reads: dict) -> None:
    messages = transcript.messages_with_recommendations(CTX)

    assert json.dumps(messages) == json.dumps(
        [
            {"role": "user", "content": "q1"},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": "q2"},
            {"role": "assistant", "content": "a2"},
        ]
    )


def test_a_reply_that_says_who_answered_gains_answered_by_and_only_it(reads: dict) -> None:
    reads[TURN_B] = AnsweredBy("anthropic", HAIKU, "app", None)

    messages = transcript.messages_with_recommendations(CTX)

    assert "answered_by" not in messages[1]
    assert messages[3] == {
        "role": "assistant",
        "content": "a2",
        "answered_by": {"provider": "anthropic", "model": HAIKU, "key_source": "app", "fallback_reason": None},
    }


def test_with_the_allow_list_empty_who_answered_is_not_even_read(monkeypatch) -> None:
    """A conversation loads with the statements it always did (`test_chat_rows_series.py` counts them): the read of
    who answered runs only while an account can be on Claude."""
    asked: list = []
    monkeypatch.setattr(transcript, "_answered_by", lambda conversation_id, turn_ids: asked.append(turn_ids) or {})
    monkeypatch.setattr(transcript, "_book_rows", lambda session, user_id, turn_ids: {})
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: USER)

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Manager:
        def get_session(self):
            return _Session()

    monkeypatch.setattr(transcript, "db_manager", _Manager())
    for name in (routing.ALLOW_SETTING, routing.KEY_SETTING):
        monkeypatch.delenv(name, raising=False)

    messages = transcript.messages_with_recommendations(CTX)

    assert asked == [] and all("answered_by" not in m for m in messages)
    monkeypatch.setenv(routing.ALLOW_SETTING, str(USER))
    monkeypatch.setenv(routing.KEY_SETTING, KEY)
    transcript.messages_with_recommendations(CTX)
    assert asked == [[TURN_A, TURN_B]]


def test_the_read_of_who_answered_gives_up_quietly_when_it_cannot(monkeypatch, caplog) -> None:
    """Before migration e8f9a0b1c2d3 the columns are missing (rule 11): the read fails, the labels are left out, the
    conversation still loads, and the warning names the error's class alone."""

    class _Broken:
        def get_session(self):
            raise RuntimeError(f"UndefinedColumn: messages.provider for {USER}")

    monkeypatch.setattr(transcript, "db_manager", _Broken())
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: USER)
    caplog.set_level(logging.DEBUG)

    assert transcript._answered_by(uuid4(), [TURN_A]) == {}
    assert "RuntimeError" in caplog.text and str(USER) not in caplog.text and "UndefinedColumn" not in caplog.text


@pytest.mark.parametrize(("setting", "expected"), [(None, HAIKU), ("claude-sonnet-5-5", "claude-sonnet-5-5")])
def test_an_eval_claude_turn_stores_the_model_its_backend_chose_never_an_empty_name(
    monkeypatch, setting: str | None, expected: str
) -> None:
    """The eval's route names no models: its backend picks them by `core.claude_models.resolve` over the environment,
    and the stored reply names that same Librarian model."""
    from agentic_librarian.agents.claude_chat import CLAUDE_APP_ROUTE, models
    from agentic_librarian.chat import turn as chat_turn

    monkeypatch.delenv("LIBRARIAN_MODEL", raising=False)
    monkeypatch.delenv(claude_models.DEFAULT_MODEL_SETTING, raising=False)
    if setting is not None:
        monkeypatch.setenv("LIBRARIAN_MODEL", setting)
    plan = chat_turn.TurnPlan(ctx=TurnContext(conversation_id=uuid4(), history=[]), note="", turn_id=uuid4())
    plan = chat_turn.TurnPlan(ctx=plan.ctx, note="", turn_id=plan.turn_id, route=CLAUDE_APP_ROUTE)

    who = chat_turn.answered_by(plan, None)

    assert who == AnsweredBy("anthropic", expected, "app", None)
    assert who.model == models()["librarian"] and who.model != ""
