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
    sql = _sql(budgets.own_key_turns_statement(READER))

    assert sql.startswith("SELECT count(DISTINCT usage.turn_id)")
    assert "usage.key_source = 'reader'" in sql and "usage.turn_id IS NOT NULL" in sql
    assert str(READER) in sql or READER.hex in sql
    assert "usage.created_at >=" in sql
    # Only placeholders: a turn counts once, on the day its place was taken, whatever its calls' own timestamps.
    assert f"usage.vendor = '{budgets.PLACEHOLDER_VENDOR}'" in sql


def test_the_readers_lock_is_a_transaction_scoped_advisory_lock_on_a_key_derived_from_the_reader() -> None:
    import hashlib

    expected = int.from_bytes(
        hashlib.sha256(b"shelfwright/own_key_turns/v1/" + READER.bytes).digest()[:8], "big", signed=True
    )
    assert budgets.own_key_lock_id(READER) == expected
    assert -(2**63) <= expected < 2**63
    assert budgets.own_key_lock_id(uuid4()) != expected
    assert (
        _sql(budgets.own_key_lock_statement(READER))
        == f"SELECT pg_advisory_xact_lock({expected}) AS pg_advisory_xact_lock_1"
    )


def test_giving_back_deletes_the_turns_placeholder_and_never_a_real_row() -> None:
    turn = uuid4()
    sql = _sql(budgets.drop_statement(READER, turn))
    assert sql.startswith("DELETE FROM usage WHERE")
    assert f"usage.vendor = '{budgets.PLACEHOLDER_VENDOR}'" in sql
    assert (str(turn) in sql or turn.hex in sql) and (str(READER) in sql or READER.hex in sql)


class Recording:
    """A session as `DatabaseManager.get_session` yields it: records statements, rows added, commit and rollback."""

    def __init__(self, dialect: str, counted: int, fail_on: str | None = None) -> None:
        self.dialect, self.counted, self.fail_on = dialect, counted, fail_on
        self.log: list[str] = []
        self.added: list = []

    def get_bind(self):
        return type("Bind", (), {"dialect": type("D", (), {"name": self.dialect})()})()

    def execute(self, statement):
        text = _sql(statement)
        kind = (
            "timeout"
            if "lock_timeout" in text
            else "lock"
            if "pg_advisory_xact_lock" in text
            else "count"
            if "count(DISTINCT" in text
            else "delete"
        )
        self.log.append(kind)
        if kind == self.fail_on:
            raise RuntimeError("database down")
        return type("R", (), {"scalar_one": lambda _self: self.counted})()

    def add(self, row) -> None:
        self.log.append("add")
        self.added.append(row)

    def flush(self) -> None:
        self.log.append("flush")


def _manager(session: Recording):
    @contextlib.contextmanager
    def get_session():
        try:
            yield session
            session.log.append("commit")
        except Exception:
            session.log.append("rollback")
            raise

    return type("M", (), {"get_session": staticmethod(get_session)})()


@pytest.mark.parametrize(("counted", "placed"), [(0, True), (2, True), (3, False), (7, False)])
def test_holding_a_turn_locks_counts_and_writes_the_placeholder_in_one_transaction(
    monkeypatch, counted, placed
) -> None:
    session = Recording("postgresql", counted)
    monkeypatch.setattr(budgets, "db_manager", _manager(session))
    turn = uuid4()

    assert budgets.hold_own_key_turn(READER, turn, 3) is placed

    if placed:
        assert session.log == ["timeout", "lock", "count", "add", "flush", "commit"]
        (row,) = session.added
        assert (row.user_id, row.turn_id, row.key_source) == (READER, turn, "reader")
        assert (row.vendor, row.model, row.input_tokens, row.output_tokens) == (
            budgets.PLACEHOLDER_VENDOR, budgets.PLACEHOLDER_MODEL, 0, 0
        )  # fmt: skip
        assert row.conversation_id is None and "cache_read_input_tokens" not in row.__dict__
    else:
        assert session.log == ["timeout", "lock", "count", "commit"] and session.added == []  # at the limit, nothing


@pytest.mark.parametrize("fail_on", ["lock", "count"])
def test_a_failed_hold_rolls_back_so_the_lock_ends_with_the_transaction(monkeypatch, fail_on: str) -> None:
    session = Recording("postgresql", 0, fail_on=fail_on)
    monkeypatch.setattr(budgets, "db_manager", _manager(session))
    with pytest.raises(RuntimeError):
        budgets.hold_own_key_turn(READER, uuid4(), 3)
    assert session.log[-1] == "rollback" and session.added == []


def test_the_lock_timeout_is_set_for_the_transaction_alone_before_the_lock() -> None:
    assert _sql(budgets.own_key_lock_timeout_statement()) == "SET LOCAL lock_timeout = '5000ms'"
    assert budgets.LOCK_TIMEOUT_MS == 5000


def test_a_lock_timeout_is_the_fail_closed_stop_and_writes_nothing(monkeypatch) -> None:
    from agentic_librarian.chat import routing

    session = Recording("postgresql", 0, fail_on="lock")  # what Postgres does when the lock timeout passes
    monkeypatch.setattr(budgets, "db_manager", _manager(session))
    hold = routing.TurnHold(user_id=READER, turn_id=uuid4(), limit=3)

    assert routing.take_place(hold) == ("key_state", "unavailable")
    assert session.log == ["timeout", "lock", "rollback"] and session.added == [] and not hold.placed


def test_the_advisory_lock_is_asked_only_of_postgres(monkeypatch) -> None:
    session = Recording("sqlite", 0)
    monkeypatch.setattr(budgets, "db_manager", _manager(session))
    assert budgets.hold_own_key_turn(READER, uuid4(), 3) is True
    assert session.log == ["count", "add", "flush", "commit"]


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


def test_the_own_key_hold_fails_closed(monkeypatch) -> None:
    class Broken:
        def get_session(self):
            raise RuntimeError("database down")

    monkeypatch.setattr(budgets, "db_manager", Broken())
    with pytest.raises(RuntimeError):
        budgets.hold_own_key_turn(READER, uuid4(), 3)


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
