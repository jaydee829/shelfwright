"""The chat agents read the approved style tags from the database (GH #220), through a short-lived
per-process cache, and fall back to the seed when the database cannot answer.

The rows are built the way the migrations write them (`test_style_prompt_from_database._rows`),
so "the database holds the seed" here is the state a freshly migrated production database is in.
The same load against a real migrated database is in
test/integration/test_chat_style_tags_db.py.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
from contextlib import contextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.exc import ProgrammingError

from agentic_librarian.agents import prompts, style_tags
from agentic_librarian.agents.style_tags import ApprovedVocabularyCache
from agentic_librarian.style_vocab.service import vocabulary_from_rows
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary
from test.unit.test_style_prompt_from_database import T0, Row, _rows

# sha256 of ANALYST_INSTRUCTION as it was before #220 (captured from main at e70cc2d). The
# database holding the seed must change nothing the Analyst is told. Update this only when the
# Analyst's prompt text is changed on purpose.
ANALYST_SHA256_BEFORE_220 = "95a5dc40bcd8105b6a486a277e4fe0de7967105d366b385bbcd41284a74b0223"


def _seeded() -> Vocabulary:
    return vocabulary_from_rows(_rows())


def _changed() -> Vocabulary:
    """The database after the discriminator accepted "Wistful" and the owner removed "Grim"."""
    rows = [replace(r, status="rejected") if (r.field, r.name) == ("tone", "Grim") else r for r in _rows()]
    rows.append(Row(uuid4(), "book", "tone", "Wistful", "Gently longing.", "approved", None, None, T0))
    return vocabulary_from_rows(rows)


def _tone_line(text: str) -> str:
    return next(line.strip() for line in text.splitlines() if line.strip().startswith("tone: "))


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Loader:
    def __init__(self, *results: Vocabulary | BaseException) -> None:
        self.results = list(results)
        self.calls = 0

    def __call__(self) -> Vocabulary:
        self.calls += 1
        result = self.results[min(self.calls, len(self.results)) - 1]
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.fixture
def adk_key(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")


# --- byte-identical when the database holds the seed ---------------------------------------------


def test_the_seeded_database_renders_the_analyst_instruction_byte_for_byte_as_before():
    rendered = prompts.analyst_instruction(_seeded())
    assert rendered == prompts.ANALYST_INSTRUCTION
    assert hashlib.sha256(rendered.encode()).hexdigest() == ANALYST_SHA256_BEFORE_220


def test_the_mesh_analyst_receives_the_unchanged_text_when_the_database_holds_the_seed(monkeypatch, adk_key):
    from agentic_librarian.agents.services import create_agent_mesh

    monkeypatch.setattr(style_tags, "_CACHE", ApprovedVocabularyCache(_seeded))
    style_tags.refresh()
    instruction = create_agent_mesh()["analyst"].instruction
    assert hashlib.sha256(instruction.encode()).hexdigest() == ANALYST_SHA256_BEFORE_220


# --- an accepted tag reaches the Analyst; a removed one leaves -----------------------------------


def test_an_added_tag_appears_and_a_removed_one_disappears_for_the_adk_analyst(monkeypatch, adk_key):
    from agentic_librarian.agents.services import create_agent_mesh

    loader = _Loader(_seeded(), _changed())
    monkeypatch.setattr(style_tags, "_CACHE", ApprovedVocabularyCache(loader))
    style_tags.refresh()
    before = _tone_line(create_agent_mesh()["analyst"].instruction)
    assert "Grim" in before.split(": ")[1].split(", ")
    assert "Wistful" not in before

    style_tags.reset()
    style_tags.refresh()
    after = _tone_line(create_agent_mesh()["analyst"].instruction)
    assert "Wistful" in after.split(": ")[1].split(", ")
    assert "Grim" not in after.split(": ")[1].split(", ")
    assert after == "tone: " + ", ".join(_changed().get(Entity.WORK, "tone").approved_names)


def test_an_added_tag_reaches_the_claude_analyst_and_the_one_shot_pipeline(monkeypatch, adk_key):
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends import claude
    from agentic_librarian.agents.pipeline import create_recommendation_pipeline

    monkeypatch.setattr(style_tags, "_CACHE", ApprovedVocabularyCache(_changed))
    style_tags.refresh()
    assert "Wistful" in _tone_line(claude._conversation_options().agents["analyst"].prompt)
    analyst = next(a for a in create_recommendation_pipeline().sub_agents if a.name == "Analyst")
    assert "Wistful" in _tone_line(analyst.instruction)


def test_a_field_left_with_no_approved_tag_is_not_listed():
    rows = [replace(r, status="rejected") if r.field == "tone" else r for r in _rows()]
    text = prompts.style_tag_list(vocabulary_from_rows(rows))
    assert "tone:" not in text
    assert "pacing: Slow-Burn, Measured, Brisk, Fast-Paced" in text


# --- the cache ----------------------------------------------------------------------------------


def test_a_fresh_cache_does_not_reload_and_a_stale_one_does():
    clock, loader = _Clock(), _Loader(_seeded(), _changed())
    cache = ApprovedVocabularyCache(loader, ttl=60.0, clock=clock)

    assert cache.refresh() is loader.results[0]
    clock.now += 59.0
    assert cache.refresh() is loader.results[0]
    assert cache.is_fresh()
    assert loader.calls == 1

    clock.now += 1.0
    assert not cache.is_fresh()
    assert cache.refresh() is loader.results[1]
    assert cache.current() is loader.results[1]
    assert loader.calls == 2


def test_current_never_loads_and_is_the_seed_before_the_first_load():
    loader = _Loader(_changed())
    cache = ApprovedVocabularyCache(loader)
    assert cache.current() is SEED_VOCABULARY
    assert loader.calls == 0


def test_the_lifetime_is_a_few_minutes():
    # Short enough that an accepted tag reaches chats within minutes; long enough that the
    # vocabulary is one query per instance every few minutes rather than one per turn.
    assert 60 <= style_tags.STYLE_TAGS_TTL_SECONDS <= 600


# --- failing safe -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [
        ProgrammingError("SELECT", {}, Exception('relation "style_vocabulary" does not exist')),
        OSError("could not connect to server"),
        "empty",
    ],
    ids=["table-missing", "unreachable", "empty-result"],
)
def test_a_failed_load_falls_back_to_the_seed_and_warns_once(caplog, failure):
    empty = vocabulary_from_rows([])
    clock = _Clock()
    loader = _Loader(empty if failure == "empty" else failure)
    cache = ApprovedVocabularyCache(loader, ttl=60.0, clock=clock)

    with caplog.at_level(logging.WARNING, logger=style_tags.__name__):
        assert cache.refresh() is SEED_VOCABULARY
        clock.now += 61.0
        assert cache.refresh() is SEED_VOCABULARY
    assert loader.calls == 2
    assert prompts.analyst_instruction(cache.current()) == prompts.ANALYST_INSTRUCTION
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1


def test_a_failure_after_a_good_load_keeps_the_last_good_vocabulary_and_warns_again_after_recovery(caplog):
    clock = _Clock()
    good, later = _changed(), _changed()
    loader = _Loader(good, OSError("down"), OSError("still down"), later, OSError("down again"))
    cache = ApprovedVocabularyCache(loader, ttl=60.0, clock=clock)
    with caplog.at_level(logging.WARNING, logger=style_tags.__name__):
        got = [cache.refresh()]
        for _ in range(4):
            clock.now += 61.0
            got.append(cache.refresh())
    # The database's last answer is closer to the truth than the seed.
    assert got == [good, good, good, later, later]
    assert [r is v for r, v in zip(got, [good, good, good, later, later], strict=True)] == [True] * 5
    # One warning per outage, not per attempt: two outages, two warnings.
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 2


def test_the_database_loader_closes_its_session_and_reads_the_vocabulary(monkeypatch):
    open_sessions = 0
    seen_open_during_load = []

    class _Result:
        def all(self):
            return _rows()

    class _Session:
        def execute(self, _statement):
            seen_open_during_load.append(open_sessions)
            return _Result()

    class _Manager:
        @contextmanager
        def get_session(self):
            nonlocal open_sessions
            open_sessions += 1
            try:
                yield _Session()
            finally:
                open_sessions -= 1

    from agentic_librarian.mcp import server

    monkeypatch.setattr(server, "db_manager", _Manager())
    vocabulary = style_tags.load_from_database()
    assert seen_open_during_load == [1]
    assert open_sessions == 0
    assert prompts.analyst_instruction(vocabulary) == prompts.ANALYST_INSTRUCTION


def test_the_database_loader_raising_is_contained_by_the_cache(monkeypatch):
    class _Broken:
        @contextmanager
        def get_session(self):
            raise ProgrammingError("SELECT", {}, Exception("relation does not exist"))
            yield  # pragma: no cover

    from agentic_librarian.mcp import server

    monkeypatch.setattr(server, "db_manager", _Broken())
    assert ApprovedVocabularyCache(style_tags.load_from_database).refresh() is SEED_VOCABULARY


# --- concurrency --------------------------------------------------------------------------------


def test_concurrent_first_loads_call_the_loader_once():
    release = threading.Event()
    calls = 0
    lock = threading.Lock()

    def slow_loader() -> Vocabulary:
        nonlocal calls
        with lock:
            calls += 1
        release.wait(5)
        return _changed()

    cache = ApprovedVocabularyCache(slow_loader)
    results: list[Vocabulary] = []
    threads = [threading.Thread(target=lambda: results.append(cache.refresh())) for _ in range(8)]
    for t in threads:
        t.start()
    release.set()
    for t in threads:
        t.join(5)
    assert calls == 1
    assert len(results) == 8
    assert all(r is results[0] for r in results)


def test_a_stale_value_is_served_while_another_caller_reloads():
    clock = _Clock()
    started, release = threading.Event(), threading.Event()
    first, second = _seeded(), _changed()
    calls = 0

    def loader() -> Vocabulary:
        nonlocal calls
        calls += 1
        if calls == 1:
            return first
        started.set()
        release.wait(5)
        return second

    cache = ApprovedVocabularyCache(loader, ttl=60.0, clock=clock)
    cache.refresh()
    clock.now += 61.0
    reloader = threading.Thread(target=cache.refresh)
    reloader.start()
    assert started.wait(5)
    assert cache.refresh() is first  # does not wait on the reload in progress
    release.set()
    reloader.join(5)
    assert cache.current() is second
    assert calls == 2


# --- the turn path: off the event loop, bounded, never raising -----------------------------------


def test_awarm_loads_off_the_event_loop_and_never_waits_past_its_bound():
    release = threading.Event()

    def stuck_loader() -> Vocabulary:
        release.wait(5)
        return _changed()

    cache = ApprovedVocabularyCache(stuck_loader)
    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0.01)

    seen: list[Vocabulary] = []

    async def main():
        task = asyncio.create_task(ticker())
        await style_tags.awarm(cache, timeout=0.2)
        seen.append(cache.current())
        task.cancel()
        # asyncio.run joins the worker thread at shutdown; let the stuck load finish.
        release.set()

    try:
        asyncio.run(main())
    finally:
        release.set()
    assert ticks > 3  # the loop kept running while the load was stuck
    assert seen == [SEED_VOCABULARY] and seen[0] is SEED_VOCABULARY  # the turn went ahead with the seed
    cache.start_refresh().result(5)
    assert cache.current().get(Entity.WORK, "tone").tag("Wistful")  # and the next turn gets the load


def test_many_turns_waiting_on_a_hung_first_load_share_one_load_and_one_thread():
    release = threading.Event()
    calls = 0

    def stuck_loader() -> Vocabulary:
        nonlocal calls
        calls += 1
        release.wait(5)
        return _changed()

    cache = ApprovedVocabularyCache(stuck_loader)
    threads_before = threading.active_count()
    peak: list[int] = []

    async def main():
        turns = [asyncio.create_task(style_tags.awarm(cache, timeout=0.3)) for _ in range(20)]
        await asyncio.sleep(0.1)
        peak.append(threading.active_count() - threads_before)
        await asyncio.gather(*turns)

    try:
        asyncio.run(main())
    finally:
        release.set()
    cache.start_refresh().result(5)
    assert calls == 1
    assert peak == [1]


def test_awarm_does_not_leave_the_loop_when_the_cache_is_fresh(monkeypatch):
    cache = ApprovedVocabularyCache(_seeded)
    cache.refresh()

    def boom():
        raise AssertionError("a fresh cache must not start a load")

    monkeypatch.setattr(cache, "start_refresh", boom)
    asyncio.run(style_tags.awarm(cache))


def test_awarm_never_raises():
    def broken() -> Vocabulary:
        raise RuntimeError("anything at all")

    cache = ApprovedVocabularyCache(broken)
    asyncio.run(style_tags.awarm(cache))
    assert cache.current() is SEED_VOCABULARY


def test_opening_a_conversation_warms_the_cache_before_building_the_mesh(monkeypatch):
    from agentic_librarian.agents import runtime

    order: list[str] = []

    async def fake_awarm(*_args, **_kwargs):
        order.append("warm")

    class _Sessions:
        async def create_session(self, **_kwargs):
            return None

    class _Runner:
        session_service = _Sessions()

    def fake_build_runner():
        order.append("build")
        return _Runner()

    monkeypatch.setattr(style_tags, "awarm", fake_awarm)
    monkeypatch.setattr(runtime, "build_runner", fake_build_runner)
    asyncio.run(runtime.astart_conversation(user_id="u"))
    assert order == ["warm", "build"]


def test_the_one_shot_backends_warm_the_cache_first(monkeypatch):
    from agentic_librarian.agents.backends import adk

    order: list[str] = []

    async def fake_awarm(*_args, **_kwargs):
        order.append("warm")

    def fake_build_runner(_self):
        order.append("build")
        raise RuntimeError("stop here")

    monkeypatch.setattr(style_tags, "awarm", fake_awarm)
    monkeypatch.setattr(adk.ADKBackend, "build_runner", fake_build_runner)
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(adk.ADKBackend().arun("hi"))
    assert order == ["warm", "build"]


def test_the_claude_backend_warms_the_cache_first(monkeypatch):
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends import claude

    order: list[str] = []

    async def fake_awarm(*_args, **_kwargs):
        order.append("warm")

    def fake_build_server():
        order.append("build")
        raise RuntimeError("stop here")

    monkeypatch.setattr(style_tags, "awarm", fake_awarm)
    monkeypatch.setattr(claude, "build_librarian_mcp_server", fake_build_server)
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(claude._arun("hi"))
    assert order == ["warm", "build"]

    refreshed: list[bool] = []
    monkeypatch.setattr(style_tags, "refresh", lambda: refreshed.append(True))
    conversation = claude.ClaudeBackend().start_conversation(client_factory=lambda: _NoClient())
    conversation.close()
    assert refreshed == [True]


class _NoClient:
    async def connect(self):
        return None

    async def disconnect(self):
        return None
