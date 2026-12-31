"""The messages answered-by migration (e8f9a0b1c2d3, GH #190 slice 7 S4, ADR-146), without a database.

Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_messages_answered_by_db.py, which also takes it back down and runs a plain
Gemini turn's writes and reads on the schema before it."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import FetchedValue, inspect

from agentic_librarian.chat import transcript
from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "e8f9a0b1c2d3_messages_answered_by.py"
COLUMNS = ("provider", "model", "key_source", "fallback_reason")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_messages_answered_by", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_top_of_the_usage_cache_counts_under_the_own_key_store(migration) -> None:
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    later = [r.revision for r in ScriptDirectory.from_config(config).walk_revisions("e8f9a0b1c2d3", "heads")][:-1]
    assert later == ["f9a0b1c2d3e4"]  # the own-key store (GH #192, ADR-149)
    assert (migration.revision, migration.down_revision) == ("e8f9a0b1c2d3", "d7e8f9a0b1c2")
    assert getattr(migration, "POST_DEPLOY", False) is False  # migrate, then deploy (ADR-058)


def test_it_adds_four_nullable_columns_to_messages_and_nothing_else() -> None:
    """Nullable, no default, no index, no backfill: ADD COLUMN is then a catalog change on Postgres 16, no rewrite."""
    upgrade = _body("upgrade")
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column", "add_column", "add_column", "add_column"]
    assert re.findall(r'op\.add_column\(\s*"(\w+)"', upgrade) == ["messages"] * 4
    assert re.findall(r'sa\.Column\(\s*"(\w+)"', upgrade) == list(COLUMNS)
    assert upgrade.count("nullable=True") == 4 and "server_default" not in upgrade and "default=" not in upgrade
    for forbidden in ("alter_column", "drop_column", "create_index", "UPDATE ", "INSERT ", "DELETE ", "CHECK", "False"):
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_downgrade_drops_exactly_those_columns() -> None:
    assert re.findall(r'op\.drop_column\("messages", "(\w+)"\)', _body("downgrade")) == list(reversed(COLUMNS))


def test_the_model_maps_them_nullable_deferred_and_fetched() -> None:
    """Deferred, so that an entity load of a message names none of them; FetchedValue and no eager defaults, so an
    INSERT that does not set them names none of them (CLAUDE.md rule 11; the pattern of d7e8f9a0b1c2, whose
    throwaway-table test shows the INSERT it writes)."""
    mapper = inspect(models.Message)
    for name in COLUMNS:
        column = models.Message.__table__.c[name]
        assert column.nullable and column.server_default.__class__ is FetchedValue, name
        assert mapper.attrs[name].deferred, name
    assert mapper.eager_defaults is False


class _Capture:
    """A database manager whose session finds the reader's conversation and keeps what is added."""

    def __init__(self) -> None:
        self.rows: list = []

    def get_session(self):
        capture = self

        class _Query:
            def filter(self, *args):
                return self

            def first(self):
                return object()

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def query(self, *args):
                return _Query()

            def begin_nested(self):
                import contextlib

                return contextlib.nullcontext()

            def add(self, row):
                capture.rows.append(row)

            def flush(self):
                pass

        return _Session()


@pytest.fixture
def capture(monkeypatch) -> _Capture:
    made = _Capture()
    monkeypatch.setattr(transcript, "db_manager", made)
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: uuid4())
    return made


def test_a_plain_turns_messages_hand_the_model_none_of_the_columns(capture) -> None:
    """Without `answered_by` the row is constructed without them, so its INSERT leaves them out (before the migration
    too) and the row is what it always was."""
    conversation = uuid4()
    transcript.append_message(conversation, "user", "hello")
    transcript.append_message(conversation, "assistant", "hi", turn_id=uuid4())

    for row in capture.rows:
        assert not set(COLUMNS) & set(inspect(row).dict), row.role


def test_a_reply_that_says_who_answered_sets_exactly_the_four(capture) -> None:
    who = transcript.AnsweredBy("anthropic", "claude-haiku-5-5", "app")

    transcript.append_message(uuid4(), "assistant", "hi", turn_id=uuid4(), answered_by=who)

    (row,) = capture.rows
    assert (row.provider, row.model, row.key_source, row.fallback_reason) == (
        "anthropic",
        "claude-haiku-5-5",
        "app",
        None,
    )


class _UndefinedColumnError(Exception):
    pgcode = "42703"


class _UniqueViolationError(Exception):
    pgcode = "23505"


class _Savepointing:
    """A database manager whose session raises, on a labelled INSERT, the error Postgres raises for a missing column
    (or another one), inside the savepoint it opens; and keeps every row that was flushed."""

    def __init__(self, raised: type[Exception]) -> None:
        self.raised = raised
        self.flushed: list = []
        self.savepoints = 0

    def get_session(self):
        manager = self

        class _Query:
            def filter(self, *args):
                return self

            def first(self):
                return object()

        class _Nested:
            def __enter__(self):
                manager.savepoints += 1
                return self

            def __exit__(self, *exc):
                if exc[0] is not None:
                    session.pending.clear()  # a rolled-back savepoint takes its rows with it
                return False

        class _Session:
            def __init__(self):
                self.pending: list = []

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def query(self, *args):
                return _Query()

            def begin_nested(self):
                return _Nested()

            def add(self, row):
                self.pending.append(row)

            def flush(self):
                from sqlalchemy.exc import ProgrammingError

                for row in self.pending:
                    if set(COLUMNS) & set(inspect(row).dict):
                        raise ProgrammingError("INSERT INTO messages ...", {}, manager.raised())
                manager.flushed.extend(self.pending)
                self.pending.clear()

        session = _Session()
        return session


def test_a_labelled_reply_on_a_schema_without_the_columns_is_stored_plain_with_one_warning(monkeypatch, caplog) -> None:
    """Only if this code ever meets the schema before the migration (the start-up guard skipped): the paid reply is not
    lost. The labelled INSERT fails in its savepoint; the plain one, exactly a Gemini turn's, is stored."""
    import logging

    made = _Savepointing(_UndefinedColumnError)
    monkeypatch.setattr(transcript, "db_manager", made)
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: uuid4())
    caplog.set_level(logging.DEBUG)
    turn = uuid4()

    transcript.append_message(
        uuid4(),
        "assistant",
        "a reply about my divorce",
        turn_id=turn,
        answered_by=transcript.AnsweredBy("anthropic", "claude-haiku-5-5", "app"),
    )

    (row,) = made.flushed
    assert (row.role, row.content, row.turn_id) == ("assistant", "a reply about my divorce", turn)
    assert not set(COLUMNS) & set(inspect(row).dict)  # exactly the plain INSERT
    assert made.savepoints == 1
    warnings = [r for r in caplog.records if r.name == transcript.__name__ and r.levelname == "WARNING"]
    assert len(warnings) == 1 and "divorce" not in caplog.text and str(turn) not in caplog.text


def test_any_other_database_error_on_a_labelled_reply_is_raised_as_before(monkeypatch) -> None:
    from sqlalchemy.exc import ProgrammingError

    made = _Savepointing(_UniqueViolationError)
    monkeypatch.setattr(transcript, "db_manager", made)
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: uuid4())

    with pytest.raises(ProgrammingError):
        transcript.append_message(
            uuid4(), "assistant", "hi", turn_id=uuid4(), answered_by=transcript.AnsweredBy("gemini", "g", "app", "x")
        )
    assert made.flushed == []


def test_a_plain_reply_opens_no_savepoint(monkeypatch) -> None:
    made = _Savepointing(_UndefinedColumnError)
    monkeypatch.setattr(transcript, "db_manager", made)
    monkeypatch.setattr(transcript, "get_required_user_id", lambda: uuid4())

    transcript.append_message(uuid4(), "assistant", "hi", turn_id=uuid4())

    assert made.savepoints == 0 and len(made.flushed) == 1
