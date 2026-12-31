"""The usage cache-and-search columns migration (d7e8f9a0b1c2, GH #190 slice 3 step 6, ADR-139), without a database.

Executed in CI by the migration chain (test/integration/test_migrations.py compares the migrated schema with the
models) and by test/integration/test_usage_cache_columns_db.py, which also takes it back down and writes rows on
the schema before it."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import FetchedValue, Integer, String, create_engine, event, inspect
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from agentic_librarian.core import usage as usage_mod
from agentic_librarian.db import models

REPO = Path(__file__).resolve().parents[2]
FILE = REPO / "alembic" / "versions" / "d7e8f9a0b1c2_usage_cache_and_search_counts.py"
COLUMNS = ("cache_read_input_tokens", "cache_creation_input_tokens", "web_search_requests")


@pytest.fixture(scope="module")
def migration():
    spec = importlib.util.spec_from_file_location("under_test_usage_cache_columns", FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _body(part: str) -> str:
    upgrade, downgrade = FILE.read_text(encoding="utf-8").split("def upgrade()")[1].split("def downgrade()")
    return {"upgrade": upgrade, "downgrade": downgrade}[part]


def test_it_sits_on_the_alternative_titles_and_under_the_messages_answered_by(migration) -> None:
    """It was the single head until GH #190 slice 7's e8f9a0b1c2d3 (who answered a reply) was put on it."""
    config = Config(str(REPO / "alembic.ini"))
    config.set_main_option("script_location", str(REPO / "alembic"))
    script = ScriptDirectory.from_config(config)
    assert script.get_revision("e8f9a0b1c2d3").down_revision == "d7e8f9a0b1c2"
    assert (migration.revision, migration.down_revision) == ("d7e8f9a0b1c2", "b4c5d6e7f8a9")
    assert getattr(migration, "POST_DEPLOY", False) is False  # migrate, then deploy (ADR-058)


def test_it_adds_three_nullable_columns_to_usage_and_nothing_else() -> None:
    upgrade = _body("upgrade")
    assert re.findall(r"op\.(\w+)\(", upgrade) == ["execute", "add_column", "add_column", "add_column"]
    assert re.findall(r'op\.add_column\(\s*"(\w+)"', upgrade) == ["usage"] * 3
    assert re.findall(r'sa\.Column\(\s*"(\w+)"', upgrade) == list(COLUMNS)
    assert upgrade.count("nullable=True") == 3 and "server_default" not in upgrade
    for forbidden in ("alter_column", "drop_column", "create_index", "UPDATE ", "INSERT ", "DELETE ", "CHECK"):
        assert forbidden not in upgrade, forbidden
    assert re.findall(r"op\.execute\((.+)\)", upgrade) == ["\"SET LOCAL lock_timeout = '5s'\""]


def test_downgrade_drops_exactly_those_columns() -> None:
    assert re.findall(r'op\.drop_column\("usage", "(\w+)"\)', _body("downgrade")) == list(reversed(COLUMNS))


def test_the_model_maps_them_nullable_and_deferred() -> None:
    """Deferred, so that an entity load of a usage row names none of them (CLAUDE.md rule 11)."""
    mapper = inspect(models.Usage)
    for name in COLUMNS:
        column = models.Usage.__table__.c[name]
        assert column.nullable and isinstance(column.server_default, FetchedValue), name  # no DDL default
        assert mapper.attrs[name].deferred, name


class _Capture:
    def __init__(self) -> None:
        self.rows: list = []

    def get_session(self):
        capture = self

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def add(self, row):
                capture.rows.append(row)

            def flush(self):
                pass

        return _Session()


def test_the_columns_are_left_out_of_an_insert_that_does_not_set_them_by_their_mapping() -> None:
    """Deferral alone controls loading only: SQLAlchemy 2.0 renders NULL for every unset nullable column in an INSERT,
    which would name the columns before the migration (the CI database test caught it). The model maps them as
    `Work.metadata_source`: FetchedValue and the mapper's eager_defaults off."""
    for name in COLUMNS:
        column = models.Usage.__table__.c[name]
        assert isinstance(column.server_default, FetchedValue) and column.server_default.__class__ is FetchedValue
    assert inspect(models.Usage).eager_defaults is False


def _inserts(model_kwargs: dict, *, fetched: bool = True) -> list[str]:
    """The INSERT the ORM writes for a throwaway table mapped exactly as `usage`'s three columns are (a test of the
    pattern; the app's models are Postgres-only, and test_usage_cache_columns_db runs the real table in CI)."""

    class Base(DeclarativeBase):
        pass

    class Row(Base):
        __tablename__ = "row"
        __mapper_args__ = {"eager_defaults": False}
        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        vendor: Mapped[str] = mapped_column(String)
        counted: Mapped[int | None] = mapped_column(
            Integer, nullable=True, deferred=True, server_default=FetchedValue() if fetched else None
        )

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    seen: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *args: seen.append(args[2]))
    with Session(engine) as session:
        session.add(Row(vendor="x", **model_kwargs))
        session.flush()
    engine.dispose()
    return [statement for statement in seen if statement.startswith("INSERT")]


def test_the_pattern_leaves_an_unset_column_out_and_names_a_set_one_with_no_returning() -> None:
    (unset,) = _inserts({})
    (given,) = _inserts({"counted": 5})

    assert "counted" not in unset and "RETURNING" not in unset.upper()
    assert "counted" in given and "RETURNING" not in given.upper()
    # The control: deferred without FetchedValue names the unset column (as NULL), the bug the CI test caught.
    (deferred_only,) = _inserts({}, fetched=False)
    assert "counted" in deferred_only


def test_a_gemini_row_hands_no_count_to_the_model(monkeypatch) -> None:
    """record_llm_call without counts constructs the row without them (so the INSERT above leaves them out)."""
    capture = _Capture()
    monkeypatch.setattr(usage_mod, "db_manager", capture)
    monkeypatch.setattr(usage_mod, "get_required_user_id", lambda: models.uuid4())

    usage_mod.record_llm_call(vendor="gemini", model="gemini-x", input_tokens=10, output_tokens=2)

    (row,) = capture.rows
    assert all(name not in inspect(row).dict for name in COLUMNS)


def test_a_row_with_the_counts_sets_them(monkeypatch) -> None:
    capture = _Capture()
    monkeypatch.setattr(usage_mod, "db_manager", capture)
    monkeypatch.setattr(usage_mod, "get_required_user_id", lambda: models.uuid4())

    usage_mod.record_llm_call(
        vendor="anthropic",
        model="claude-haiku-5-5",
        input_tokens=1150,
        output_tokens=10,
        cache_read_input_tokens=1000,
        cache_creation_input_tokens=50,
        web_search_requests=0,
    )

    (row,) = capture.rows
    assert (row.cache_read_input_tokens, row.cache_creation_input_tokens, row.web_search_requests) == (1000, 50, 0)
