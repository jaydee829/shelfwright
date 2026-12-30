"""Copying the two consenting real readers from prod into the eval template.

The models are Postgres-only, so prod and the template are fakes here: prod answers each
statement from in-memory rows (returning only the columns the statement selects), and the
template records what would be written. Statements are compiled with the Postgres dialect.
The round trip between two real databases is test/integration/test_evals_real_readers_db.py.
"""

from dataclasses import fields
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.elements import TextClause

from agentic_librarian.db.models import ReadingHistory, Suggestions, ToRead, User
from agentic_librarian.evals import readers
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.personas import template_email
from agentic_librarian.evals.readers import (
    EVAL_READER_A_EMAIL,
    EVAL_READER_B_EMAIL,
    CopyReport,
    RealReaderCopyError,
    UnknownReaderError,
    copy_real_reader,
    real_reader_email,
)
from agentic_librarian.evals.snapshot import READ_ONLY_TRANSACTION

COPIED_ON = date(2026, 12, 15)
PROD_EMAIL = "Marker-Email-Reader@Example.com"
MARKERS = (
    "marker-email-reader@example.com",
    "MARKER-NOTE",
    "MARKER-CONTEXT",
    "MARKER-JUSTIFICATION",
    "MARKER-BECAUSE-TITLE",
    "MARKER-TROPE",
)


def _sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def _params(statement: Any) -> dict[str, Any]:
    return statement.compile(dialect=postgresql.dialect()).params


class _Result:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def mappings(self) -> "_Result":
        return self

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def scalar(self) -> Any:
        return next(iter(self._rows[0].values())) if self._rows else None

    def scalars(self) -> "_Scalars":
        return _Scalars([next(iter(row.values())) for row in self._rows])


class _Scalars:
    def __init__(self, values: list[Any]) -> None:
        self._values = values

    def all(self) -> list[Any]:
        return list(self._values)


class _ProdSession:
    """Prod: one user per email, and every reader row with all its columns, free text included."""

    def __init__(self, users: dict[str, UUID], rows: dict[str, list[dict[str, Any]]]) -> None:
        self.users = users
        self.rows = rows
        self.executed: list[Any] = []
        self.rollbacks = 0
        self.commits = 0

    def execute(self, statement: Any, params: Any = None) -> _Result:
        self.executed.append(statement)
        if isinstance(statement, TextClause):
            return _Result([])
        table = statement.get_final_froms()[0].name
        if table == "users":
            (email,) = _params(statement).values()
            return _Result([{"id": self.users[email]}] if email in self.users else [])
        (user_id,) = _params(statement).values()
        selected = [column.name for column in statement.selected_columns]
        return _Result([{c: row[c] for c in selected} for row in self.rows[table] if row["user_id"] == user_id])

    def rollback(self) -> None:
        self.rollbacks += 1

    def commit(self) -> None:
        self.commits += 1


class _EvalSession:
    """The template: knows which catalog ids exist, and records every write."""

    def __init__(self, works: set[UUID], editions: set[UUID]) -> None:
        self.ids = {"works": works, "editions": editions}
        self.added: list[Any] = []
        self.executed: list[Any] = []
        self.flushes = 0
        self.flush_error: Exception | None = None

    def execute(self, statement: Any, params: Any = None) -> Any:
        if isinstance(statement, Select):
            table = statement.get_final_froms()[0].name
            return _Result([{"id": i} for i in self.ids[table]])
        self.executed.append(statement)
        return None

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def flush(self) -> None:
        self.flushes += 1
        if self.flush_error is not None:
            raise self.flush_error

    def of(self, model: type) -> list[Any]:
        return [obj for obj in self.added if isinstance(obj, model)]


PROD_USER = uuid4()
OTHER_USER = uuid4()
EDITION, MISSING_EDITION = uuid4(), uuid4()
WORK_PITCHED, WORK_READING, WORK_SAVED = uuid4(), uuid4(), uuid4()
MISSING_WORK, MISSING_WORK_2 = uuid4(), uuid4()
PITCH, MISSING_PITCH = uuid4(), uuid4()


def _prod_rows() -> dict[str, list[dict[str, Any]]]:
    history = [
        {
            "id": uuid4(),
            "user_id": PROD_USER,
            "edition_id": EDITION,
            "date_started": date(2026, 11, 1),
            "date_completed": date(2026, 11, 20),
            "user_rating": 5,
            "user_notes": "MARKER-NOTE loved it",
        },
        {
            "id": uuid4(),
            "user_id": PROD_USER,
            "edition_id": MISSING_EDITION,
            "date_started": None,
            "date_completed": date(2025, 1, 1),
            "user_rating": None,
            "user_notes": None,
        },
        # Another reader's row: never selected.
        {
            "id": uuid4(),
            "user_id": OTHER_USER,
            "edition_id": EDITION,
            "date_started": None,
            "date_completed": date(2026, 1, 1),
            "user_rating": 1,
            "user_notes": "MARKER-NOTE other reader",
        },
    ]
    suggestions = [
        {
            "id": PITCH,
            "user_id": PROD_USER,
            "work_id": WORK_PITCHED,
            "suggested_at": datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
            "context": "MARKER-CONTEXT the reader asked for",
            "justification": "MARKER-JUSTIFICATION because",
            "status": "Suggested",
            "conversation_id": uuid4(),
            "turn_id": uuid4(),
            "because_tropes": ["MARKER-TROPE"],
            "because_title": "MARKER-BECAUSE-TITLE",
            "verdict_at": None,
            "turn_position": 2,
        },
        {
            "id": MISSING_PITCH,
            "user_id": PROD_USER,
            "work_id": MISSING_WORK,
            "suggested_at": datetime(2026, 6, 1, tzinfo=UTC),
            "context": None,
            "justification": None,
            "status": "Dismissed",
            "conversation_id": None,
            "turn_id": None,
            "because_tropes": None,
            "because_title": None,
            "verdict_at": datetime(2026, 6, 2, tzinfo=UTC),
            "turn_position": None,
        },
    ]
    to_read = [
        {
            "id": uuid4(),
            "user_id": PROD_USER,
            "work_id": WORK_READING,
            "source": "chat",
            "state": "reading",
            "suggestion_id": PITCH,
            "format": "ebook",
            "started_at": datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
            "resolved_at": None,
            "created_at": datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
            "updated_at": datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
        },
        # Its pitch's book is not in the snapshot, its own book is: kept, unlinked.
        {
            "id": uuid4(),
            "user_id": PROD_USER,
            "work_id": WORK_SAVED,
            "source": "chat",
            "state": "saved",
            "suggestion_id": MISSING_PITCH,
            "format": None,
            "started_at": None,
            "resolved_at": None,
            "created_at": datetime(2026, 6, 1, tzinfo=UTC),
            "updated_at": datetime(2026, 6, 1, tzinfo=UTC),
        },
        {
            "id": uuid4(),
            "user_id": PROD_USER,
            "work_id": MISSING_WORK_2,
            "source": "reader",
            "state": "finished",
            "suggestion_id": None,
            "format": "audiobook",
            "started_at": datetime(2025, 3, 1, tzinfo=UTC),
            "resolved_at": datetime(2025, 3, 20, tzinfo=UTC),
            "created_at": datetime(2025, 2, 1, tzinfo=UTC),
            "updated_at": datetime(2025, 3, 20, tzinfo=UTC),
        },
    ]
    return {"reading_history": history, "suggestions": suggestions, "to_read": to_read}


@pytest.fixture()
def template(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Stub the template's own checks; tests change ``state`` to vary them."""
    state: dict[str, Any] = {"seeded_on": None, "user_exists": False, "eval_checked": 0}

    def check(session: Any) -> None:
        state["eval_checked"] += 1

    monkeypatch.setattr(readers, "_check_eval_session", check)
    monkeypatch.setattr(readers, "read_seeded_on", lambda session: state["seeded_on"])
    monkeypatch.setattr(readers, "_user_exists", lambda session, email: state["user_exists"])
    return state


def _sessions() -> tuple[_ProdSession, _EvalSession]:
    prod = _ProdSession({"marker-email-reader@example.com": PROD_USER}, _prod_rows())
    evaldb = _EvalSession(works={WORK_PITCHED, WORK_READING, WORK_SAVED}, editions={EDITION})
    return prod, evaldb


def _copy(prod: _ProdSession, evaldb: _EvalSession, key: str = "reader_a") -> CopyReport:
    return copy_real_reader(prod, evaldb, prod_email=PROD_EMAIL, key=key, copied_on=COPIED_ON)  # type: ignore[arg-type]


def test_copy_selects_only_the_named_reader(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()

    _copy(prod, evaldb)

    first, lookup, *reads = prod.executed
    assert isinstance(first, TextClause) and first.text == READ_ONLY_TRANSACTION
    assert READ_ONLY_TRANSACTION == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert _sql(lookup) == "SELECT users.id \nFROM users \nWHERE users.email = %(email_1)s"
    assert _params(lookup) == {"email_1": "marker-email-reader@example.com"}

    assert [stmt.get_final_froms()[0].name for stmt in reads] == ["reading_history", "suggestions", "to_read"]
    selected = {stmt.get_final_froms()[0].name: [c.name for c in stmt.selected_columns] for stmt in reads}
    assert selected == {
        "reading_history": ["edition_id", "date_started", "date_completed", "user_rating"],
        "suggestions": [
            "id",
            "work_id",
            "suggested_at",
            "justification",
            "status",
            "because_tropes",
            "because_title",
            "verdict_at",
            "turn_position",
        ],
        "to_read": [
            "work_id",
            "source",
            "state",
            "suggestion_id",
            "format",
            "started_at",
            "resolved_at",
            "created_at",
            "updated_at",
        ],
    }
    for stmt in reads:
        table = stmt.get_final_froms()[0].name
        assert len(stmt.get_final_froms()) == 1
        assert _sql(stmt).endswith(f"\nFROM {table} \nWHERE {table}.user_id = %(user_id_1)s::UUID"), table
        assert _params(stmt) == {"user_id_1": PROD_USER}
    # The read-only transaction is ended, never committed.
    assert (prod.rollbacks, prod.commits) == (1, 0)
    assert template["eval_checked"] == 1


def test_every_reader_column_is_copied_or_deliberately_left_out() -> None:
    # A new column on these tables fails here until someone decides whether prod's value
    # may be copied into the template.
    left_out = {
        "reading_history": {"id", "user_id", "user_notes", "rating_skipped_at"},
        "suggestions": {"user_id", "context", "conversation_id", "turn_id", "dismiss_reason", "dismiss_about"},
        "to_read": {"id", "user_id"},
    }
    for model in (ReadingHistory, Suggestions, ToRead):
        table = model.__table__.name
        statement = readers.prod_reader_statements(uuid4())[table]
        selected = {column.name for column in statement.selected_columns}
        assert selected | left_out[table] == {column.name for column in model.__table__.columns}, table
        assert not selected & left_out[table], table


def test_copy_reports_counts_only(
    template: dict[str, Any], capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    prod, evaldb = _sessions()

    report = _copy(prod, evaldb)

    assert [f.name for f in fields(CopyReport)] == ["key", "history", "to_read", "suggestions", "skipped_missing_work"]
    assert repr(report) == "CopyReport(key='reader_a', history=1, to_read=2, suggestions=1, skipped_missing_work=3)"
    captured = capsys.readouterr()
    seen = "\n".join([repr(report), str(report), captured.out, captured.err, caplog.text])
    for marker in MARKERS:
        assert marker.lower() not in seen.lower(), marker
    assert "reader_a" in caplog.text


def test_rows_for_works_missing_from_the_snapshot_are_counted_and_skipped(template: dict[str, Any]) -> None:
    template["seeded_on"] = COPIED_ON
    prod, evaldb = _sessions()

    report = _copy(prod, evaldb)

    assert report == CopyReport(key="reader_a", history=1, to_read=2, suggestions=1, skipped_missing_work=3)
    (user,) = evaldb.of(User)
    assert user.email == template_email("reader_a")
    assert user.id != PROD_USER
    assert user.display_name == "Eval reader reader_a"
    assert (user.firebase_uid, user.subscriber_until) == (None, None)

    (read,) = evaldb.of(ReadingHistory)
    assert (read.user_id, read.edition_id, read.date_started, read.date_completed, read.user_rating) == (
        user.id,
        EDITION,
        date(2026, 11, 1),
        date(2026, 11, 20),
        5,
    )
    assert read.id is not None

    (pitch,) = evaldb.of(Suggestions)
    assert (pitch.user_id, pitch.work_id, pitch.status, pitch.suggested_at, pitch.verdict_at) == (
        user.id,
        WORK_PITCHED,
        "Suggested",
        datetime(2026, 12, 10, 9, 30, tzinfo=UTC),
        None,
    )
    assert pitch.id not in {PITCH, MISSING_PITCH}
    assert pitch.turn_position == 2

    reading, saved = evaldb.of(ToRead)
    assert (reading.user_id, reading.work_id, reading.state, reading.source, reading.format) == (
        user.id,
        WORK_READING,
        "reading",
        "chat",
        "ebook",
    )
    # Points at the template's copy of the pitch, not prod's id.
    assert reading.suggestion_id == pitch.id
    assert (reading.started_at, reading.resolved_at, reading.created_at, reading.updated_at) == (
        datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
        None,
        datetime(2026, 12, 10, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
    )
    assert (saved.work_id, saved.state, saved.suggestion_id, saved.format) == (WORK_SAVED, "saved", None, None)
    assert len({reading.id, saved.id}) == 2 and None not in {reading.id, saved.id}

    # Only the user and the copied rows; seeded_on already recorded, so no manifest write.
    assert len(evaldb.added) == 5
    assert evaldb.executed == []


def test_free_text_fields_are_not_copied(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()

    _copy(prod, evaldb)

    (read,) = evaldb.of(ReadingHistory)
    assert read.user_notes is None
    (pitch,) = evaldb.of(Suggestions)
    assert pitch.context is None
    # Prod conversations are not copied, so links to them are left out too.
    assert (pitch.conversation_id, pitch.turn_id) == (None, None)
    # The scorers and the app's "why this rec" note read these.
    assert pitch.justification == "MARKER-JUSTIFICATION because"
    assert pitch.because_tropes == ["MARKER-TROPE"]
    assert pitch.because_title == "MARKER-BECAUSE-TITLE"
    # Free text is never even read from prod.
    for stmt in prod.executed[2:]:
        assert not {"user_notes", "context"} & {c.name for c in stmt.selected_columns}


def test_copy_shifts_dates_onto_the_template_seed_date(template: dict[str, Any]) -> None:
    # Runs move every date by today - seeded_on; a row true on copied_on must land relative
    # to seeded_on so it keeps its age.
    template["seeded_on"] = date(2026, 12, 1)
    prod, evaldb = _sessions()

    _copy(prod, evaldb)

    back = timedelta(days=-14)
    (read,) = evaldb.of(ReadingHistory)
    assert (read.date_started, read.date_completed) == (date(2026, 10, 18), date(2026, 11, 6))
    (pitch,) = evaldb.of(Suggestions)
    assert pitch.suggested_at == datetime(2026, 12, 10, 9, 30, tzinfo=UTC) + back
    assert pitch.verdict_at is None
    reading, saved = evaldb.of(ToRead)
    assert (reading.started_at, reading.resolved_at, reading.created_at, reading.updated_at) == (
        datetime(2026, 12, 11, 8, 0, tzinfo=UTC) + back,
        None,
        datetime(2026, 12, 10, 10, 0, tzinfo=UTC) + back,
        datetime(2026, 12, 11, 8, 0, tzinfo=UTC) + back,
    )
    assert (saved.started_at, saved.created_at) == (None, datetime(2026, 6, 1, tzinfo=UTC) + back)
    assert evaldb.executed == []


def test_copy_records_seeded_on_when_none_is_recorded(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()

    _copy(prod, evaldb)

    (manifest_write,) = evaldb.executed
    assert _sql(manifest_write) == (
        "INSERT INTO eval_manifest (key, value) VALUES (%(key)s, %(value)s::JSONB) ON CONFLICT (key) DO NOTHING"
    )
    assert _params(manifest_write) == {"key": "seeded_on", "value": "2026-12-15"}
    (read,) = evaldb.of(ReadingHistory)
    assert read.date_completed == date(2026, 11, 20)


def test_unknown_email_fails_without_echoing_it(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()
    prod.users = {}

    with pytest.raises(UnknownReaderError) as caught:
        _copy(prod, evaldb, key="reader_b")

    message = str(caught.value)
    assert "reader_b" in message
    assert "marker-email" not in message.lower()
    assert len(prod.executed) == 2
    assert (prod.rollbacks, prod.commits) == (1, 0)
    assert evaldb.added == [] and evaldb.executed == [] and evaldb.flushes == 0


def test_a_database_error_is_reraised_without_its_parameters(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()
    evaldb.flush_error = IntegrityError(
        "INSERT INTO suggestions ...", {"because_title": "MARKER-BECAUSE-TITLE"}, Exception("duplicate key")
    )

    with pytest.raises(RealReaderCopyError) as caught:
        _copy(prod, evaldb)

    assert "reader_a" in str(caught.value)
    assert "MARKER" not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_copy_refuses_an_existing_template_reader_before_reading_prod(template: dict[str, Any]) -> None:
    template["user_exists"] = True
    prod, evaldb = _sessions()

    with pytest.raises(ValueError, match="reader_a") as caught:
        _copy(prod, evaldb)

    assert "already" in str(caught.value)
    assert prod.executed == [] and evaldb.added == [] and evaldb.executed == []


def test_copy_refuses_a_database_that_is_not_an_eval_database(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(session: Any) -> None:
        raise NotAnEvalDatabaseError("refusing")

    monkeypatch.setattr(readers, "_check_eval_session", refuse)
    prod, evaldb = _sessions()

    with pytest.raises(NotAnEvalDatabaseError):
        _copy(prod, evaldb)
    assert prod.executed == [] and evaldb.added == []


def test_copy_refuses_an_unknown_key(template: dict[str, Any]) -> None:
    prod, evaldb = _sessions()

    with pytest.raises(ValueError, match="reader_c"):
        _copy(prod, evaldb, key="reader_c")
    assert prod.executed == [] and evaldb.added == [] and template["eval_checked"] == 0


def test_reader_email_comes_from_the_keys_variable() -> None:
    environ = {EVAL_READER_A_EMAIL: " a@example.org ", EVAL_READER_B_EMAIL: "b@example.org"}

    assert (EVAL_READER_A_EMAIL, EVAL_READER_B_EMAIL) == ("EVAL_READER_A_EMAIL", "EVAL_READER_B_EMAIL")
    assert real_reader_email("reader_a", environ) == "a@example.org"
    assert real_reader_email("reader_b", environ) == "b@example.org"


@pytest.mark.parametrize("environ", [{}, {"EVAL_READER_B_EMAIL": "  "}])
def test_an_unset_reader_email_names_the_variable_not_a_value(environ: dict[str, str]) -> None:
    environ = {**environ, EVAL_READER_A_EMAIL: "marker-a@example.org"}

    with pytest.raises(ValueError, match="EVAL_READER_B_EMAIL") as caught:
        real_reader_email("reader_b", environ)
    assert "marker-a" not in str(caught.value)
