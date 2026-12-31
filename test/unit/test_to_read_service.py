"""toread.service rules that need no database: argument validation happens before any
query, and the statements it issues are user-scoped and (for transitions) row-locked.
SQL is compiled with the Postgres dialect and inspected; the executed behavior is pinned
in test/integration/test_to_read_service_db.py (db_integration)."""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from types import SimpleNamespace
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


@pytest.mark.parametrize("fmt", ["Unknown", "unknown", "", "vinyl", "graphic novel", 7])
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


def test_no_transitional_pick_writes_remain():
    """GH #163 deleted the two transitional writes; Remove and Undo no longer touch the
    reader's pitch except to take back a dismissal on Undo."""
    source = inspect.getsource(service)
    assert "transitional" not in source.lower()
    assert '"Removed"' not in source and "'Removed'" not in source


# Each exemption is a reason someone reviewed; a new entry needs the same scrutiny.
_TO_READ_CONSTRUCTORS = {
    "toread/service.py": "the one save path",
    # Only ever writes to a local eval database (it refuses anything else before writing),
    # loads rows in states `save` cannot produce (dismissed, finished, original timestamps),
    # and no request path imports it.
    "evals/readers.py": "eval loader: bulk-loads a local eval_ database, not a save path",
}
_SRC = Path(__file__).resolve().parents[2] / "src" / "agentic_librarian"


def test_only_the_service_and_the_eval_loader_construct_to_read_rows():
    """The module invariant: every save path goes through service.save (PR 2 hooks
    dismissal-clearing into it). A `ToRead(` constructor call anywhere else in src/ is a
    path around it. The only allowed files are the keys of _TO_READ_CONSTRUCTORS."""
    offenders = [
        path.relative_to(_SRC).as_posix()
        for path in _SRC.rglob("*.py")
        if re.search(r"(?<!class )ToRead\(", path.read_text(encoding="utf-8"))
        and path.relative_to(_SRC).as_posix() not in _TO_READ_CONSTRUCTORS
    ]
    assert offenders == []


def _called_names(node: ast.AST) -> set[str]:
    return {call.func.id for call in ast.walk(node) if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)}


def test_eval_loader_checks_it_is_on_an_eval_database_before_constructing_rows():
    """Keeps the exemption honest: every public entry point that can reach a `ToRead(`
    constructor (directly or through a private helper) calls _check_eval_session first."""
    tree = ast.parse((_SRC / "evals" / "readers.py").read_text(encoding="utf-8"))
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
    calls = {name: _called_names(fn) for name, fn in functions.items()}

    reaches = {name for name, called in calls.items() if "ToRead" in called}
    while grew := {n for n, called in calls.items() if called & reaches} - reaches:
        reaches |= grew

    entry_points = {name for name in reaches if not name.startswith("_")}
    assert entry_points == {"seed_template_reader", "copy_real_reader"}
    for name in entry_points:
        lines = {
            call.func.id: call.lineno
            for call in ast.walk(functions[name])
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
        }
        first_write = min(line for fn, line in lines.items() if fn in reaches or fn == "ToRead")
        assert lines["_check_eval_session"] < first_write, name


def test_the_app_never_imports_the_eval_reader_loader():
    """The eval loader may construct To Read rows only because no request path can reach it."""
    pattern = re.compile(r"evals\.readers|from agentic_librarian\.evals import.*readers")
    importers = [
        path.relative_to(_SRC).as_posix()
        for package in ("api", "chat", "agents", "mcp")
        for path in (_SRC / package).rglob("*.py")
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert importers == []


def test_mark_finished_row_locks_the_entry():
    """Lock order (found by the adversarial pass): Remove locks the entry and then writes the
    pick; a history write must lock the entry first too, or the two can deadlock."""
    session = _RecordingSession()
    assert service.mark_finished(session, user_id=uuid4(), work_id=uuid4()) is False
    assert session.compiled(0).rstrip().endswith("FOR UPDATE")


def test_plain_active_entry_lookup_takes_no_lock():
    session = _RecordingSession()
    service.active_entry(session, user_id=uuid4(), work_id=uuid4())
    assert "FOR UPDATE" not in session.compiled(0)


def test_add_read_event_resolves_the_entry_before_the_pick(monkeypatch):
    import contextlib

    from agentic_librarian.enrichment import two_phase

    order = []

    class _Stop:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

        def query(self, *a, **k):
            raise RuntimeError("stop after the two resolutions")

    class _Manager:
        @contextlib.contextmanager
        def get_session(self):
            yield _Stop()

    monkeypatch.setattr(two_phase, "db_manager", _Manager())
    monkeypatch.setattr(two_phase.toread, "mark_finished", lambda s, **k: order.append("entry") or False)
    monkeypatch.setattr(two_phase, "_resolve_active_pick", lambda s, **k: order.append("pick") or False)

    with pytest.raises(RuntimeError, match="stop after"):
        two_phase.add_read_event(uuid4(), completed=None, rating=None, notes=None, fmt="ebook")

    assert order == ["entry", "pick"]


@pytest.mark.parametrize(("failures", "raises"), [(1, False), (2, True)])
def test_save_retries_the_insert_once_when_the_winning_row_is_already_resolved(monkeypatch, failures, raises):
    """A save loses the insert race, but by the time it re-reads, the winner's row has been
    removed or finished: nothing active to adopt, and the slot is free. One more insert
    succeeds. A second refusal (an unknown work's foreign key) is the caller's to report."""
    from sqlalchemy.exc import IntegrityError

    calls = []
    made = object()

    def _insert_or_requery(session, instance, requery):
        calls.append(instance)
        if len(calls) <= failures:
            raise IntegrityError("insert", {}, Exception("uq_to_read_active"))
        return made, True

    monkeypatch.setattr(service, "insert_or_requery", _insert_or_requery)
    monkeypatch.setattr(service, "active_entry", lambda *a, **k: None)
    cleared = []
    monkeypatch.setattr(service, "_clear_dismissal", lambda session, **k: cleared.append(k))
    args = {"user_id": uuid4(), "work_id": uuid4(), "source": "reader"}

    if raises:
        with pytest.raises(IntegrityError):
            service.save(object(), **args)
    else:
        assert service.save(object(), **args) == (made, True)
        # the dismissal is taken back once, after the entry exists, for this user and work
        assert cleared == [{"user_id": args["user_id"], "work_id": args["work_id"]}]
    assert len(calls) == 2
    assert calls[0] is not calls[1]  # a fresh row each attempt; the first was expunged
