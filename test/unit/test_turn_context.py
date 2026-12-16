"""The per-turn context (GH #163) must reach a tool body the same way the user id does:
through make_async_tool's asyncio.to_thread, which copies the calling context."""

from __future__ import annotations

import asyncio
from uuid import uuid4

from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn, get_turn


def test_get_turn_outside_a_turn_is_none_and_never_raises():
    assert get_turn() == (None, None)


def test_as_turn_sets_and_restores():
    conversation, turn = uuid4(), uuid4()
    with as_turn(conversation, turn):
        assert get_turn() == (conversation, turn)
        inner = uuid4()
        with as_turn(conversation, inner):
            assert get_turn() == (conversation, inner)
        assert get_turn() == (conversation, turn)
    assert get_turn() == (None, None)


def test_as_turn_restores_after_an_exception():
    try:
        with as_turn(uuid4(), uuid4()):
            raise ValueError("boom")
    except ValueError:
        pass
    assert get_turn() == (None, None)


def test_turn_context_reaches_to_thread():
    conversation, turn = uuid4(), uuid4()
    tool = make_async_tool(turn_context.get_turn)

    async def _inside():
        with as_turn(conversation, turn):
            return await tool()

    assert asyncio.run(_inside()) == (conversation, turn)
    assert asyncio.run(tool()) == (None, None)


def test_concurrent_turns_do_not_see_each_other():
    """Two chat turns on one event loop: each task's tools see only its own turn."""
    tool = make_async_tool(turn_context.get_turn)
    turns = [(uuid4(), uuid4()) for _ in range(5)]

    async def _one(conversation, turn):
        with as_turn(conversation, turn):
            await asyncio.sleep(0)
            return await tool()

    async def _all():
        return await asyncio.gather(*(_one(c, t) for c, t in turns))

    assert asyncio.run(_all()) == turns


# GH #282: the reader's own text of the running turn, for the reader_asked check. It is not
# stored until after the reply, so the tools cannot read it from the transcript.


def test_reader_message_outside_a_turn_is_none():
    assert turn_context.get_reader_message() is None


def test_as_turn_carries_the_readers_message_and_restores_it():
    with as_turn(uuid4(), uuid4(), reader_message="Tell me about Brass Meridian again"):
        assert turn_context.get_reader_message() == "Tell me about Brass Meridian again"
        with as_turn(uuid4(), uuid4()):
            assert turn_context.get_reader_message() is None
        assert turn_context.get_reader_message() == "Tell me about Brass Meridian again"
    assert turn_context.get_reader_message() is None


def test_reader_message_reaches_to_thread():
    tool = make_async_tool(turn_context.get_reader_message)

    async def _inside():
        with as_turn(uuid4(), uuid4(), reader_message="the one with the clockwork city"):
            return await tool()

    assert asyncio.run(_inside()) == "the one with the clockwork city"
