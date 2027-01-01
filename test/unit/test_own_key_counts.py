"""What a turn on a reader's own key writes and what counts it (GH #192 slice 3, ADR-151), without a database.

The SQL is compiled for Postgres here and executed in `test/integration/test_own_key_turn_db.py` (CI only).
"""

from __future__ import annotations

import contextlib
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.chat import transcript
from agentic_librarian.core import budgets, usage
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.models import Message
from test.unit.adk_scripted import capture_usage

READER = UUID("11111111-2222-4333-8444-555555555555")
CONVERSATION = UUID("00000000-0000-4000-8000-0000000000c1")


def _sql(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


class Query:
    """Records the query a count builds, and answers 0."""

    def __init__(self, seen: list) -> None:
        self.seen = seen

    def query(self, *entities):
        self._q = _Q(entities, self.seen)
        return self._q


class _Q:
    def __init__(self, entities, seen) -> None:
        from sqlalchemy.orm import Query as SAQuery

        self.q = SAQuery(entities)
        self.seen = seen

    def join(self, *a, **k):
        self.q = self.q.join(*a, **k)
        return self

    def filter(self, *a):
        self.q = self.q.filter(*a)
        return self

    def count(self) -> int:
        self.seen.append(_sql(self.q.statement))
        return 0


def test_todays_count_is_unchanged_and_the_free_count_leaves_out_own_key_turns() -> None:
    seen: list[str] = []
    budgets.chat_turns_today(Query(seen), READER)
    budgets.free_chat_turns_today(Query(seen), READER)
    today, free = seen

    assert "key_source" not in today  # names no label column: works on a schema without them (ADR-146's rule 11 pin)
    assert "messages.key_source IS NULL OR messages.key_source != 'reader'" in free
    assert today.split("WHERE")[1].strip() in free.split("WHERE")[1]


def test_the_own_key_count_is_todays_distinct_turns_on_the_readers_key() -> None:
    sql = _sql(budgets.own_key_turn_ids_statement(READER))

    assert sql.startswith("SELECT DISTINCT usage.turn_id")
    assert "usage.key_source = 'reader'" in sql and "usage.turn_id IS NOT NULL" in sql
    assert str(READER) in sql or READER.hex in sql
    assert "usage.created_at >=" in sql


def test_the_free_limit_check_counts_with_the_free_count_only_when_asked(monkeypatch) -> None:
    calls: list[str] = []

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(budgets, "db_manager", type("M", (), {"get_session": lambda self: Session()})())
    monkeypatch.setattr(budgets.tiers, "effective_tier", lambda session, user_id: "free")
    monkeypatch.setattr(budgets.tiers, "chat_turns_per_day", lambda tier: 5)
    monkeypatch.setattr(budgets, "chat_turns_today", lambda session, user_id: calls.append("today") or 5)
    monkeypatch.setattr(budgets, "free_chat_turns_today", lambda session, user_id: calls.append("free") or 4)

    assert budgets.chat_turn_allowed(READER)[0] is False
    assert budgets.chat_turn_allowed(READER, leave_out_own_key_turns=True) == (True, "")
    assert calls == ["today", "free"]


def test_the_own_key_count_fails_closed(monkeypatch) -> None:
    class Broken:
        def get_session(self):
            raise RuntimeError("database down")

    monkeypatch.setattr(budgets, "db_manager", Broken())
    with pytest.raises(RuntimeError):
        budgets.own_key_turn_ids_today(READER)


@pytest.mark.parametrize(("key_source", "in_turn", "named"), [("reader", True, True), ("reader", False, False),
                                                              ("app", True, False)])  # fmt: skip
def test_only_a_row_on_a_readers_key_names_its_turn(monkeypatch, key_source: str, in_turn: bool, named: bool) -> None:
    rows = capture_usage(monkeypatch)
    turn_id = uuid4()
    with as_user(READER), as_turn(CONVERSATION, turn_id) if in_turn else contextlib.nullcontext():
        extra = {} if key_source == "app" else {"key_source": key_source}
        usage.record_llm_call(vendor="anthropic", model="claude-haiku-5-5", input_tokens=3, output_tokens=1, **extra)

    (row,) = rows
    # Unset, not None: an unset deferred FetchedValue column is left out of the INSERT, so every other row is as it was.
    assert ("turn_id" in row.__dict__) is named
    if named:
        assert row.turn_id == turn_id and row.key_source == "reader"


class FakeSession:
    def __init__(self) -> None:
        self.added: list = []

    def query(self, *_a):
        return self

    def filter(self, *_a):
        return self

    def first(self):
        return object()

    def add(self, row) -> None:
        self.added.append(row)

    def flush(self) -> None:
        pass

    @contextlib.contextmanager
    def begin_nested(self):
        yield


@pytest.mark.parametrize(("kwargs", "label"), [({}, "unset"), ({"key_source": "reader"}, "reader")])
def test_a_reader_message_is_labelled_only_when_its_turn_was_on_the_readers_key(monkeypatch, kwargs, label) -> None:
    session = FakeSession()

    @contextlib.contextmanager
    def get_session():
        yield session

    monkeypatch.setattr(transcript, "db_manager", type("M", (), {"get_session": staticmethod(get_session)})())
    with as_user(READER):
        transcript.append_message(CONVERSATION, "user", "hello", **kwargs)

    (message,) = session.added
    assert isinstance(message, Message) and message.content == "hello" and message.role == "user"
    if label == "unset":
        assert "key_source" not in message.__dict__ and "provider" not in message.__dict__
    else:
        assert message.key_source == "reader"
        assert not {"provider", "model", "fallback_reason"} & set(message.__dict__)
