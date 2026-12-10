"""toread.service rules that need no database: argument validation happens before any
query, and the statements it issues are user-scoped and (for transitions) row-locked.
SQL is compiled with the Postgres dialect and inspected; the executed behavior is pinned
in test/integration/test_to_read_service_db.py (db_integration)."""

from __future__ import annotations

import inspect
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.toread import service


class _RecordingSession:
    """Captures statements; returns 'no row' for everything."""

    def __init__(self):
        self.statements = []

    def execute(self, statement, *args, **kwargs):
        self.statements.append(statement)
        return self

    def scalar_one_or_none(self):
        return None

    def scalars(self):
        return self

    def all(self):
        return []

    def __iter__(self):
        return iter(())

    def compiled(self, index=-1) -> str:
        return str(self.statements[index].compile(dialect=postgresql.dialect()))


class _ExplodingSession:
    def __getattr__(self, name):
        raise AssertionError(f"session.{name} touched before validation")


def test_formats_are_the_apps_four():
    assert service.VALID_FORMATS == ("ebook", "audiobook", "paperback", "hardcover")


@pytest.mark.parametrize("source", ["Chat", "", "librarian", "imported", None])
def test_save_rejects_an_unknown_source_before_any_query(source):
    with pytest.raises(ValueError, match="source must be one of"):
        service.save(_ExplodingSession(), user_id=uuid4(), work_id=uuid4(), source=source)


@pytest.mark.parametrize("fmt", ["Unknown", "unknown", "", "Ebook", "kindle", "audio"])
def test_start_rejects_an_unknown_format_before_any_query(fmt):
    with pytest.raises(ValueError, match="format must be one of"):
        service.start(_ExplodingSession(), user_id=uuid4(), entry_id=uuid4(), fmt=fmt)


@pytest.mark.parametrize(
    "call",
    [
        lambda s, e: service.start(s, user_id=uuid4(), entry_id=e, fmt="ebook"),
        lambda s, e: service.put_back(s, user_id=uuid4(), entry_id=e),
        lambda s, e: service.remove(s, user_id=uuid4(), entry_id=e),
        lambda s, e: service.restore(s, user_id=uuid4(), entry_id=e),
    ],
    ids=["start", "put_back", "remove", "restore"],
)
def test_transitions_load_the_entry_user_scoped_and_row_locked(call):
    session = _RecordingSession()
    with pytest.raises(service.EntryNotFound):
        call(session, uuid4())

    sql = session.compiled(0)
    where = sql.split("WHERE", 1)[1]
    assert "to_read.id = " in where
    assert "to_read.user_id = " in where
    assert sql.rstrip().endswith("FOR UPDATE")


@pytest.mark.parametrize(
    "call",
    [
        lambda s: service.active_entry(s, user_id=uuid4(), work_id=uuid4()),
        lambda s: service.mark_finished(s, user_id=uuid4(), work_id=uuid4()),
        lambda s: service.remove_for_work(s, user_id=uuid4(), work_id=uuid4()),
        lambda s: service.active_work_ids(s, user_id=uuid4()),
        lambda s: service.list_entries(s, user_id=uuid4()),
    ],
    ids=["active_entry", "mark_finished", "remove_for_work", "active_work_ids", "list_entries"],
)
def test_reads_are_user_scoped_and_active_only(call):
    session = _RecordingSession()
    call(session)

    where = session.compiled(0).split("WHERE", 1)[1]
    assert "to_read.user_id = " in where
    assert "to_read.state IN " in where


def test_list_entries_orders_reading_first():
    session = _RecordingSession()
    service.list_entries(session, user_id=uuid4())

    order_by = session.compiled(0).split("ORDER BY", 1)[1]
    assert order_by.index("to_read.state = ") < order_by.index("DESC") < order_by.index("to_read.id")


def test_get_entry_is_user_scoped():
    session = _RecordingSession()
    with pytest.raises(service.EntryNotFound):
        service.get_entry(session, user_id=uuid4(), entry_id=uuid4())

    where = session.compiled(0).split("WHERE", 1)[1]
    assert "to_read.id = " in where
    assert "to_read.user_id = " in where


def test_transitional_helpers_exist_by_name():
    """PR 2 (#163) deletes exactly these two; keep them findable."""
    for name in ("_transitional_mark_removed", "_transitional_unmark_removed"):
        assert "TRANSITIONAL" in inspect.getdoc(getattr(service, name))


def test_only_the_service_and_the_merge_tool_construct_to_read_rows():
    """The module invariant: every save path goes through service.save (PR 2 hooks
    dismissal-clearing into it). A `ToRead(` constructor call anywhere else in src/ is a
    path around it."""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[2] / "src" / "agentic_librarian"
    offenders = [
        str(path.relative_to(src))
        for path in src.rglob("*.py")
        if re.search(r"(?<!class )\bToRead\(", path.read_text(encoding="utf-8"))
        and path.relative_to(src).as_posix() != "toread/service.py"
    ]
    assert offenders == []
