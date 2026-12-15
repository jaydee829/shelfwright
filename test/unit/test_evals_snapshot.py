"""The catalog snapshot must read prod read-only, copy only catalog tables, and the per-run
database helpers must never touch a database that is not a local eval database."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agentic_librarian.evals import snapshot
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.snapshot import Manifest, TableCopy, plan_copy
from agentic_librarian.evals.tables import CATALOG_TABLES, NOT_COPIED_TABLES, READER_TABLES

_PASSWORD = "s3cretpw"
_PROD_URL = f"postgresql://reader:{_PASSWORD}@127.0.0.1:5433/agentic_librarian"
_ADMIN_URL = f"postgresql://admin:{_PASSWORD}@localhost:5432/postgres"
_REVISION = "abc123def456"
_READ_ONLY = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"


def _columns_for(tables: frozenset[str]) -> dict[str, tuple[str, ...]]:
    return dict.fromkeys(tables, ("id", "name"))


class _FakeCursor:
    def __init__(self, conn: "_FakeProd") -> None:
        self._conn = conn
        self._result: list[tuple[Any, ...]] = []

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._conn.statements.append(sql)
        if "alembic_version" in sql:
            self._result = [(_REVISION,)]
        elif "pg_attribute" in sql:
            requested = set(params[0])
            self._result = [
                (table, column)
                for table, columns in sorted(self._conn.columns.items())
                if table in requested
                for column in columns
            ]
        elif sql.startswith("SELECT count(*)"):
            table = re.search(r'"public"\."(\w+)"', sql).group(1)
            self._result = [(self._conn.counts[table],)]
        else:
            self._result = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._result[0] if self._result else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._result)

    def copy_expert(self, sql: str, file: Any) -> None:
        self._conn.statements.append(sql)
        self._conn.copies.append(sql)
        file.write(b"PGCOPY-fake")


class _FakeProd:
    def __init__(self, columns: dict[str, tuple[str, ...]]) -> None:
        self.columns = columns
        self.counts = {table: index + 1 for index, table in enumerate(sorted(columns))}
        self.statements: list[str] = []
        self.copies: list[str] = []
        self.committed = False
        self.closed = False

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


@pytest.fixture()
def fake_prod(monkeypatch: pytest.MonkeyPatch) -> _FakeProd:
    conn = _FakeProd(_columns_for(CATALOG_TABLES))
    seen: dict[str, Any] = {}

    def fake_connect(url: str, **kwargs: Any) -> _FakeProd:
        seen["url"] = url
        seen["kwargs"] = kwargs
        return conn

    monkeypatch.setattr(snapshot, "_connect_source", fake_connect)
    monkeypatch.setattr(snapshot, "_utcnow", lambda: datetime(2026, 12, 15, 9, 30, tzinfo=UTC))
    conn.seen = seen  # type: ignore[attr-defined]
    return conn


def test_copy_plan_names_only_catalog_tables() -> None:
    plan = plan_copy(_columns_for(CATALOG_TABLES))

    assert {copy.table for copy in plan} == CATALOG_TABLES
    for copy in plan:
        assert isinstance(copy, TableCopy)
        assert copy.table in CATALOG_TABLES
        assert "*" not in copy.select_sql
        assert '"id", "name"' in copy.select_sql
        assert copy.select_sql.startswith("SELECT ")
        assert ";" not in copy.select_sql
        for forbidden in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not re.search(rf"\b{forbidden}\b", copy.select_sql.upper())
        assert copy.load_sql.startswith(f'COPY "public"."{copy.table}" ("id", "name") FROM STDIN')

    for table in READER_TABLES | NOT_COPIED_TABLES:
        with pytest.raises(ValueError, match=table):
            plan_copy({**_columns_for(CATALOG_TABLES), table: ("id",)})
        with pytest.raises(ValueError):
            plan_copy({table: ("id",)}, tables=frozenset({table}))


def test_copy_plan_loads_parents_before_children() -> None:
    order = [copy.table for copy in plan_copy(_columns_for(CATALOG_TABLES))]

    assert order.index("works") < order.index("editions") < order.index("edition_narrators")
    assert order.index("narrators") < order.index("edition_narrators")
    assert order.index("tropes") < order.index("work_tropes")
    assert order.index("style_vocabulary") < order.index("work_style_tags")


@pytest.mark.parametrize(
    "columns_by_table",
    [
        {'works"; DROP TABLE users; --': ("id",)},
        {"works": ('id", (SELECT password FROM users) AS "x',)},
        {"works": ("Id",)},
        {"works": ("id name",)},
        {"works": ()},
    ],
)
def test_table_and_column_names_are_quoted_and_validated(columns_by_table: dict[str, tuple[str, ...]]) -> None:
    with pytest.raises(ValueError):
        plan_copy(columns_by_table, tables=frozenset(columns_by_table) | CATALOG_TABLES)


def test_snapshot_reads_inside_a_read_only_transaction(fake_prod: _FakeProd, tmp_path: Path) -> None:
    snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=False)

    statements = fake_prod.statements
    assert statements[0] == _READ_ONLY
    for sql in statements[1:]:
        assert sql.startswith("SELECT ") or re.fullmatch(r"COPY \(SELECT .+\) TO STDOUT \(FORMAT binary\)", sql), sql
        assert ";" not in sql
        for forbidden in ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "FROM STDIN", "CREATE", "ALTER", "DROP", "SET"):
            assert not re.search(rf"\b{forbidden}\b", sql.upper()), sql
    assert len(fake_prod.copies) == len(CATALOG_TABLES)
    assert not fake_prod.committed
    assert fake_prod.closed
    # Belt and braces: the session itself is read-only before any statement runs.
    assert "default_transaction_read_only=on" in fake_prod.seen["kwargs"]["options"]


def test_dry_run_prints_tables_and_counts_and_copies_nothing(
    fake_prod: _FakeProd, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=True)

    assert fake_prod.copies == []
    assert list(tmp_path.iterdir()) == []
    count_statements = [sql for sql in fake_prod.statements if sql.startswith("SELECT count(*)")]
    assert len(count_statements) == len(CATALOG_TABLES)
    assert manifest.catalog_row_counts == fake_prod.counts
    assert manifest.prod_alembic_revision == _REVISION
    assert manifest.snapshot_id == "20261215"
    assert set(manifest.tables) == CATALOG_TABLES
    out = capsys.readouterr().out
    for table, count in fake_prod.counts.items():
        assert re.search(rf"\b{table}\b.*\b{count}\b", out)
    assert _REVISION in out
    assert _PASSWORD not in out
    assert "127.0.0.1" not in out


def test_absent_prod_table_is_skipped_and_recorded(fake_prod: _FakeProd, tmp_path: Path) -> None:
    del fake_prod.columns["style_scout_records"]
    del fake_prod.counts["style_scout_records"]

    manifest = snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=False)

    assert manifest.absent_tables == ("style_scout_records",)
    assert "style_scout_records" not in manifest.tables
    assert "style_scout_records" not in manifest.columns
    assert "style_scout_records" not in manifest.catalog_row_counts
    assert not any("style_scout_records" in sql for sql in fake_prod.copies)
    assert not (tmp_path / "20261215" / "style_scout_records.copy").exists()


def test_snapshot_writes_one_file_per_table_and_the_manifest(fake_prod: _FakeProd, tmp_path: Path) -> None:
    manifest = snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=False)

    directory = tmp_path / "20261215"
    assert sorted(path.name for path in directory.iterdir()) == sorted(
        [f"{table}.copy" for table in CATALOG_TABLES] + ["manifest.json"]
    )
    assert not (tmp_path / "20261215.partial").exists()
    on_disk = snapshot.load_manifest_file(directory)
    assert on_disk == manifest
    assert manifest.taken_at == "2026-12-15T09:30:00+00:00"
    assert manifest.columns == _columns_for(CATALOG_TABLES)
    assert [copy.table for copy in plan_copy(manifest.columns)] == list(manifest.tables)
    raw = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert _PASSWORD not in json.dumps(raw)


def test_snapshot_refuses_to_overwrite_an_existing_snapshot(fake_prod: _FakeProd, tmp_path: Path) -> None:
    (tmp_path / "20261215").mkdir()

    with pytest.raises(FileExistsError):
        snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=False)
    assert fake_prod.copies == []


def test_manifest_round_trips_through_json() -> None:
    manifest = Manifest(
        snapshot_id="20261215",
        taken_at="2026-12-15T09:30:00+00:00",
        prod_alembic_revision=_REVISION,
        catalog_row_counts={"works": 2},
        tables=("works",),
        columns={"works": ("id", "title")},
        absent_tables=("style_scout_records",),
    )

    assert Manifest.from_json(manifest.to_json()) == manifest


def _refuse_engine(*args: object, **kwargs: object) -> None:
    raise AssertionError("no connection may be opened for a refused name")


@pytest.mark.parametrize(
    "name", ["eval_base_20261215", "agentic_librarian", "postgres", "eval_run_", 'eval_run_x"; --']
)
def test_drop_refuses_non_run_names(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)

    with pytest.raises(NotAnEvalDatabaseError) as excinfo:
        snapshot.drop_run_database(_ADMIN_URL, name)
    assert _PASSWORD not in str(excinfo.value)


@pytest.mark.parametrize("run_id", ["Run1", "run-1", "run 1", 'x"; DROP DATABASE postgres; --', "", "a" * 60])
def test_run_database_name_is_sanitised(run_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)

    with pytest.raises(NotAnEvalDatabaseError) as excinfo:
        snapshot.create_run_database(_ADMIN_URL, "eval_base_20261215", run_id)
    assert _PASSWORD not in str(excinfo.value)


@pytest.mark.parametrize("template", ["agentic_librarian", "eval_run_other", 'eval_base_1"; --', "template1"])
def test_run_database_template_must_be_an_eval_base(template: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)

    with pytest.raises(NotAnEvalDatabaseError):
        snapshot.create_run_database(_ADMIN_URL, template, "run1")


def test_run_database_helpers_refuse_a_remote_admin_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)
    remote = f"postgresql://admin:{_PASSWORD}@prod.example.com:5432/postgres"

    for call in (
        lambda: snapshot.create_run_database(remote, "eval_base_20261215", "run1"),
        lambda: snapshot.drop_run_database(remote, "eval_run_run1"),
        lambda: snapshot.restore_template(Path("unused"), remote),
    ):
        with pytest.raises(NotAnEvalDatabaseError) as excinfo:
            call()
        assert _PASSWORD not in str(excinfo.value)
