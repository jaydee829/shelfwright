"""The agents are told today's date by code (bugs.md, 2026-12-28).

Nobody told them. In all 15 recorded eval runs of "What new science fiction has come out this
month?", made in December 2026, the Librarian or the Explorer asked the web about 2025, and "I
finished it last week" could not become a date in the reading history.

Whole turns here, from the plan to the stored reply: the real ADK mesh with scripted models, then the
command line and the one-shot backends, then the tools that take a date. The texts themselves are
pinned in `test_thread_note.py` and `test_agent_brief.py`. No model, network or database.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentic_librarian import cli
from agentic_librarian.agents import genre_list, services, style_tags
from agentic_librarian.agents.gemini_chat import GeminiChatBackend
from agentic_librarian.agents.switches import AGENT_BRIEF_SETTING
from agentic_librarian.chat import brief, transcript, turn
from agentic_librarian.chat.thread_note import build_note, date_line
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core import turn_context
from agentic_librarian.evals import review, scorers
from agentic_librarian.mcp import server
from test.unit import adk_scripted
from test.unit.chat_conformance import (
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    RENDERED,
    REPLY,
    USER,
    CallTools,
    Reply,
    full_mesh_script,
)
from test.unit.conformance_gemini import GeminiHarness

TODAY = date(2026, 12, 31)
BOOK = {"work_id": "w-1", "title": "The Quiet Orchard", "authors": ["Ada Vane"], "outcome": "saved to To Read"}
ASK_EXPLORER = CallTools((("Explorer", {"request": "new science fiction, this month"}),), 10, 1)


class Clock(date):
    """The server's clock, which the tests move."""

    now = TODAY

    @classmethod
    def today(cls) -> date:
        return cls.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> type[Clock]:
    monkeypatch.setattr(Clock, "now", TODAY)
    monkeypatch.setattr(turn_context, "date", Clock)
    return Clock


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


def _run(mesh: GeminiHarness, plan: turn.TurnPlan | None = None) -> turn.TurnResult:
    plan = plan or turn.plan_turn(USER)
    return asyncio.run(turn.run_turn(plan, MESSAGE, USER, open_conversation=mesh.backend().open))


def _parts(mesh: GeminiHarness, agent: str) -> list[str]:
    return [part for r in mesh.received() if r.agent == agent for _role, parts in r.contents for part in parts]


# --- the web chat's turn ----------------------------------------------------------------------------------


@pytest.mark.parametrize("brief_on", [False, True])
@pytest.mark.parametrize("books", [[], [BOOK]])
def test_a_turn_tells_the_librarian_and_the_explorer_the_date_once_each(monkeypatch, mesh, brief_on, books) -> None:
    if brief_on:
        monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    monkeypatch.setattr(transcript, "thread_items", lambda _conversation_id: books)
    full_mesh_script(mesh)

    result = _run(mesh)

    line = date_line(TODAY)
    for call in (r for r in mesh.received() if r.agent == "Librarian"):
        given = [(role, part) for role, parts in call.contents for part in parts if line in part]
        assert given == [("user", f"{build_note(books, TODAY)}\n\n{MESSAGE}")]
        assert given[0][1].count("2026-12-31") == 1
    (request,) = _parts(mesh, "Explorer")
    assert request.startswith("new gentle books\n\n") and request.count("2026-12-31") == 1 and line in request
    assert not [part for agent in ("Analyst", "Critic") for part in _parts(mesh, agent) if "2026-12-31" in part]
    # The Librarian reads back what it wrote, or its next request could not be served from the cache.
    assert 'function_call Explorer {"request": "new gentle books"}' in _parts(mesh, "Librarian")
    assert result.reply == REPLY
    assert [(role, content) for _id, role, content, _turn in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]


@pytest.mark.parametrize("brief_on", [False, True])
def test_the_fixed_instructions_are_the_same_bytes_on_any_day(monkeypatch, mesh, clock, brief_on) -> None:
    """They come first in every request so that the provider can cache them: a date in them would make
    each day's first turns pay for all of it again. The second turn runs in the same process, which
    must not keep yesterday's date."""
    if brief_on:
        monkeypatch.setenv(AGENT_BRIEF_SETTING, "on")
    sent = []
    for day in (TODAY, TODAY + timedelta(days=1)):
        clock.now = day
        adk_scripted.RECEIVED.clear()
        full_mesh_script(mesh)
        _run(mesh)
        sent.append(mesh.received())

    first, second = sent
    assert [(r.agent, r.system_instruction.encode()) for r in first] == [
        (r.agent, r.system_instruction.encode()) for r in second
    ]
    for call in (*first, *second):
        assert RENDERED[call.agent] in call.system_instruction
        assert not re.search(r"Today's date|202\d-\d\d-\d\d", call.system_instruction), call.agent
    for calls, day, other in ((first, "2026-12-31", "2027-01-01"), (second, "2027-01-01", "2026-12-31")):
        dated = {r.agent for r in calls if day in repr(r.contents)}
        assert dated == {"Librarian", "Explorer"}
        assert other not in repr([r.contents for r in calls])


def test_a_turn_that_runs_past_midnight_keeps_to_one_date(mesh, clock) -> None:
    """The Explorer is asked after the Librarian was told: "this month" must be one month in a turn."""
    plan = turn.plan_turn(USER)
    clock.now = TODAY + timedelta(days=1)
    mesh.script("Librarian", [ASK_EXPLORER, Reply(REPLY, 10, 1)])
    mesh.script("Explorer", [Reply("[]", 10, 1)])

    _run(mesh, plan)

    assert date_line(TODAY) in _parts(mesh, "Librarian")[2] and date_line(TODAY) in _parts(mesh, "Explorer")[0]
    assert "2027-01-01" not in repr(mesh.received())


@pytest.mark.parametrize("continued", [False, True])
def test_the_interactions_path_gets_the_date_too(monkeypatch, mesh, continued) -> None:
    """There ADK sends only the turn's own message once a conversation is continued (GH #193). Scripted:
    the API itself is not called; what ADK would send is read with ADK's own function."""
    from google.adk.models import interactions_utils

    from agentic_librarian.chat.interactions import INTERACTIONS_API_SETTING, allow_interactions_api

    sent: list[tuple[str | None, str]] = []

    class OnInteractions(adk_scripted.ScriptedGemini):
        async def generate_content_async(self, llm_request, stream=False):
            contents = llm_request.contents
            if llm_request.previous_interaction_id:
                contents = interactions_utils._get_latest_user_contents(contents)
            texts = [part.text for content in contents for part in content.parts if part.text]
            sent.append((llm_request.previous_interaction_id, "\n".join(texts)))
            async for answer in super().generate_content_async(llm_request, stream):
                yield answer

    allow_interactions_api()
    monkeypatch.setenv(INTERACTIONS_API_SETTING, "on")
    monkeypatch.setattr(
        services, "_interactions_gemini", lambda name: OnInteractions(model=name, use_interactions_api=True)
    )
    mesh.script("Librarian", [ASK_EXPLORER, Reply(REPLY, 10, 1)])
    mesh.script("Explorer", [Reply("[]", 10, 1)])
    backend = GeminiChatBackend(previous_interaction_id="int-before" if continued else None)

    asyncio.run(turn.run_turn(turn.plan_turn(USER), MESSAGE, USER, open_conversation=backend.open))

    previous, first = sent[0]
    assert previous == ("int-before" if continued else None)
    assert first.endswith(f"{build_note([], TODAY)}\n\n{MESSAGE}") and first.count("Today's date") == 1
    assert _parts(mesh, "Explorer")[0].count(date_line(TODAY)) == 1


def test_a_date_that_cannot_be_written_for_the_explorer_does_not_break_the_turn(monkeypatch, mesh) -> None:
    """With the brief off as well: the hand-over goes through the same code in every turn now."""

    def fail(_day: date) -> str:
        raise RuntimeError("no date")

    monkeypatch.setattr(brief, "date_line", fail)
    mesh.script("Librarian", [ASK_EXPLORER, Reply(REPLY, 10, 1)])
    mesh.script("Explorer", [Reply("[]", 10, 1)])

    result = _run(mesh)

    assert result.reply == REPLY
    assert _parts(mesh, "Explorer") == ["new science fiction, this month"]
    assert [(role, content) for _id, role, content, _turn in mesh.stored] == [("user", MESSAGE), ("assistant", REPLY)]


def test_a_reply_that_repeats_the_note_is_caught_and_cut_by_the_eval() -> None:
    """The note is on every message now, a chat's first one included."""
    leaked = f"{build_note([], TODAY)}\n\nHere are three."
    step = SimpleNamespace(index=1, reply=leaked, error=None)
    assert any(marker in step.reply for marker in scorers._NOTE_LEAKS)
    assert review._without_note(leaked) == "Here are three."


# --- the command line -------------------------------------------------------------------------------------


def test_the_command_line_chat_tells_the_date_with_each_message_and_records_the_readers_words(
    monkeypatch, tmp_path, clock
) -> None:
    """One session can stay open over midnight."""
    sent: list[str] = []

    def send(message: str) -> str:
        sent.append(message)
        clock.now += timedelta(days=1)
        return "Noted."

    conversation = SimpleNamespace(send=send, close=lambda: None)
    backend = SimpleNamespace(name="fake", start_conversation=lambda **_kwargs: conversation)
    lines = iter(["I finished it today", "and this one", "/quit"])
    monkeypatch.setattr(cli, "_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "get_backend", lambda: backend)
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(lines))

    assert cli.main(["--no-mlflow", "--quiet"]) == 0

    assert sent == [
        f"{build_note([], TODAY)}\n\nI finished it today",
        f"{build_note([], date(2027, 1, 1))}\n\nand this one",
    ]
    (log,) = tmp_path.glob("*.jsonl")
    records = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [r["user"] for r in records] == ["I finished it today", "and this one"]


def test_the_command_lines_explorer_is_told_the_date_outside_any_turn(mesh) -> None:
    mesh.script("Librarian", [ASK_EXPLORER, Reply(REPLY, 10, 1)])
    mesh.script("Explorer", [Reply("[]", 10, 1)])
    from agentic_librarian.agents.runtime import astart_conversation

    async def chat() -> str:
        return await (await astart_conversation(user_id="local")).asend("hi")

    assert asyncio.run(chat()) == REPLY
    assert _parts(mesh, "Explorer")[0].count(date_line(TODAY)) == 1


# --- the one-shot recommendation --------------------------------------------------------------------------


def test_the_one_shot_pipeline_tells_its_explorer_the_date(monkeypatch, mesh) -> None:
    from agentic_librarian.agents import pipeline
    from agentic_librarian.agents.backends.adk import ADKBackend

    async def warm(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(style_tags, "awarm", warm)
    monkeypatch.setattr(genre_list, "awarm", warm)
    monkeypatch.setattr(pipeline, "extract_candidate_ids", lambda _state: [])
    mesh.script("Analyst", [Reply('{"tropes": ["heist"]}', 10, 1)])
    mesh.script("Explorer", [Reply("[]", 10, 1)])
    mesh.script("Critic", [Reply('{"recommendation": "Read this.", "picks": []}', 10, 1)])

    assert ADKBackend().run_recommendation("a new heist") == "Read this."

    assert "\n".join(_parts(mesh, "Explorer")).count(date_line(TODAY)) == 1
    assert _parts(mesh, "Explorer")[0].startswith("a new heist\n\n")


def test_the_claude_one_shot_tells_its_explorer_the_date(monkeypatch) -> None:
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends import claude

    answers = iter(['{"tropes": ["heist"]}', '{"books": []}', "Read this."])
    prompts: list[str] = []

    async def query(prompt: str, options: object):
        prompts.append(prompt)
        yield SimpleNamespace(result=next(answers))

    monkeypatch.setattr(claude, "query", query)
    monkeypatch.setattr(claude, "extract_candidate_ids", lambda _state: [])

    assert claude.ClaudeBackend().run_recommendation("a new heist") == "Read this."

    assert [date_line(TODAY) in prompt for prompt in prompts] == [False, True, False]
    assert prompts[1].startswith("a new heist\nTarget vibes: ") and prompts[1].count("Today's date") == 1


# --- the tools that take a date ---------------------------------------------------------------------------


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[date]:
    """The day each read was logged on. The tools' clock is the one the agents' date comes from."""
    days: list[date] = []

    def add_read_event(_work_id: object, *, completed: date, **_rest: object) -> dict:
        days.append(completed)
        return {"read_number": 1, "already_logged": False, "title": "Emberwing"}

    monkeypatch.setattr(server, "date", Clock)
    monkeypatch.setattr(server, "get_required_user_id", lambda: USER)
    monkeypatch.setattr(server.two_phase, "enrich_fast", lambda *_args: ("work-1", False))
    monkeypatch.setattr(server.two_phase, "find_existing_work", lambda *_args: "work-1")
    monkeypatch.setattr(server.two_phase, "add_read_event", add_read_event)
    return days


def _log(tool: str, when: str) -> str:
    if tool == "add_book_to_history":
        return server.add_book_to_history("Emberwing", "Jamie Carrow", date_completed=when)
    with patch.object(server, "db_manager") as manager, patch.object(server.toread, "active_entry", return_value=None):
        session = manager.get_session.return_value.__enter__.return_value
        session.get.return_value.title = "Emberwing"
        return server.update_reading_status(
            "Emberwing", "Jamie Carrow", "read", date_completed=when, format="paperback"
        )


@pytest.mark.parametrize("tool", ["add_book_to_history", "update_reading_status"])
def test_a_day_counted_back_from_the_told_date_is_the_day_that_is_logged(logged, tool) -> None:
    """The date as told goes straight into the tools: today is not "in the future", and last week,
    in the year before by then, is that day and not a day of the current year."""
    Clock.now = date(2027, 1, 4)
    told = date.fromisoformat(re.search(r"\((.+)\)", date_line(turn_context.get_today())).group(1))

    replies = [_log(tool, (told - timedelta(days=back)).isoformat()) for back in (0, 7)]

    assert logged == [date(2027, 1, 4), date(2026, 12, 28)]
    assert not [reply for reply in replies if "Error" in reply or "assumed" in reply]


@pytest.mark.parametrize("tool", ["add_book_to_history", "update_reading_status"])
def test_a_day_after_the_told_date_is_still_refused_and_logs_nothing(logged, tool) -> None:
    assert _log(tool, "2027-01-01") == "Error: date_completed 2027-01-01 is in the future."
    assert logged == []
