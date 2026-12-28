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


# --- Fix round 1: Cloud SQL fingerprint, schema drift, cleanup, read-only option ---------

# The Cloud SQL proxy listens on 127.0.0.1, so a prod admin URL passes every URL check.
_PROXY_ADMIN_URL = f"postgresql://admin:{_PASSWORD}@127.0.0.1:5433/postgres"
_DDL = re.compile(r"\b(CREATE|DROP|ALTER|TRUNCATE|INSERT|COPY)\b", re.IGNORECASE)


class _FakeResult:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar(self) -> object:
        return self._value

    def scalar_one(self) -> object:
        return self._value


class _FakeServer:
    """A SQLAlchemy-shaped engine + connection; ``markers`` make it look like Cloud SQL."""

    def __init__(self, markers: frozenset[str] = frozenset(), current: str = "postgres") -> None:
        self.markers = markers
        self.current = current
        self.statements: list[str] = []
        self.connects = 0
        self.fail_connect_from: int | None = None

    def execute(self, statement: object, params: object = None) -> _FakeResult:
        sql = str(statement)
        self.statements.append(sql)
        if "pg_roles" in sql:
            return _FakeResult(1 if "role" in self.markers else None)
        if "pg_settings" in sql:
            return _FakeResult(1 if "setting" in self.markers else None)
        if "current_database" in sql:
            return _FakeResult(self.current)
        return _FakeResult(None)

    def connect(self) -> "_FakeServer":
        self.connects += 1
        if self.fail_connect_from is not None and self.connects >= self.fail_connect_from:
            raise RuntimeError("admin connection lost")
        return self

    def __enter__(self) -> "_FakeServer":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def dispose(self) -> None:
        pass


def _write_snapshot(directory: Path, manifest: Manifest) -> Path:
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(manifest.to_json(), encoding="utf-8")
    for table in manifest.tables:
        (directory / f"{table}.copy").write_bytes(b"PGCOPY-fake")
    return directory


def _small_manifest(columns: tuple[str, ...] = ("id", "title")) -> Manifest:
    return Manifest(
        snapshot_id="20261215",
        taken_at="2026-12-15T09:30:00+00:00",
        prod_alembic_revision=_REVISION,
        catalog_row_counts={"works": 1},
        tables=("works",),
        columns={"works": columns},
        absent_tables=tuple(sorted(CATALOG_TABLES - {"works"})),
    )


@pytest.mark.parametrize("marker", ["role", "setting"])
def test_every_admin_entry_point_refuses_a_cloud_sql_server_before_any_ddl(
    marker: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    server = _FakeServer(frozenset({marker}))
    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: server)
    from agentic_librarian.evals import guard

    monkeypatch.setattr(guard, "create_engine", lambda *args, **kwargs: server)
    directory = _write_snapshot(tmp_path / "20261215", _small_manifest())

    for call in (
        lambda: snapshot.restore_template(directory, _PROXY_ADMIN_URL),
        lambda: snapshot.create_run_database(_PROXY_ADMIN_URL, "eval_base_20261215", "run1"),
        lambda: snapshot.drop_run_database(_PROXY_ADMIN_URL, "eval_run_run1"),
    ):
        with pytest.raises(NotAnEvalDatabaseError, match="Cloud SQL") as excinfo:
            call()
        assert _PASSWORD not in str(excinfo.value)
        assert "127.0.0.1" not in str(excinfo.value)
    assert server.statements, "the fingerprint must actually be queried"
    assert not [sql for sql in server.statements if _DDL.search(sql)]


def test_a_plain_local_server_passes_the_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeServer(current="eval_run_run1")
    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: server)
    from agentic_librarian.evals import guard

    monkeypatch.setattr(guard, "create_engine", lambda *args, **kwargs: server)

    url = snapshot.create_run_database(_ADMIN_URL, "eval_base_20261215", "run1")
    snapshot.drop_run_database(_ADMIN_URL, "eval_run_run1")

    assert url.endswith("/eval_run_run1")
    ddl = [sql for sql in server.statements if _DDL.search(sql)]
    assert ddl == [
        'CREATE DATABASE "eval_run_run1" TEMPLATE "eval_base_20261215"',
        'DROP DATABASE IF EXISTS "eval_run_run1" WITH (FORCE)',
    ]
    first_ddl = server.statements.index(ddl[0])
    assert any("pg_roles" in sql for sql in server.statements[:first_ddl])
    assert any("pg_settings" in sql for sql in server.statements[:first_ddl])


class _FakeTemplateCursor:
    def __init__(self, conn: "_FakeTemplate") -> None:
        self._conn = conn
        self._result: list[tuple[Any, ...]] = []

    def __enter__(self) -> "_FakeTemplateCursor":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._conn.statements.append(sql)
        if "current_database" in sql:
            self._result = [("eval_base_20261215",)]
        elif "pg_roles" in sql or "pg_settings" in sql:
            self._result = [(1,)] if self._conn.cloud_sql else []
        elif "pg_attribute" in sql:
            self._result = [
                (table, column) for table, columns in sorted(self._conn.columns.items()) for column in columns
            ]
        elif "pg_tables" in sql:
            self._result = [(table,) for table in sorted(self._conn.columns)]
        elif sql.startswith("SELECT count(*)"):
            self._result = [(1,)]
        elif "pg_get_serial_sequence" in sql:
            self._result = [(None,)]
        else:
            self._result = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._result[0] if self._result else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._result)

    def copy_expert(self, sql: str, file: Any) -> None:
        self._conn.statements.append(sql)


class _FakeTemplate:
    def __init__(self, columns: dict[str, tuple[str, ...]], *, cloud_sql: bool = False) -> None:
        self.columns = columns
        self.cloud_sql = cloud_sql
        self.statements: list[str] = []

    def cursor(self) -> _FakeTemplateCursor:
        return _FakeTemplateCursor(self)

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


def _run_load(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, manifest: Manifest, template: _FakeTemplate) -> None:
    monkeypatch.setattr(snapshot, "_connect", lambda url, **kwargs: template)
    directory = _write_snapshot(tmp_path / "snap", manifest)
    snapshot._load(directory, "postgresql://u:p@localhost/eval_base_20261215", manifest, plan_copy(manifest.columns))


def test_load_refuses_a_cloud_sql_template_server(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    template = _FakeTemplate({"works": ("id", "title")}, cloud_sql=True)

    with pytest.raises(NotAnEvalDatabaseError, match="Cloud SQL"):
        _run_load(monkeypatch, tmp_path, _small_manifest(), template)
    assert not [sql for sql in template.statements if _DDL.search(sql)]


def test_load_refuses_a_table_the_manifest_lists_as_absent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    template = _FakeTemplate({"works": ("id", "title"), "trope_decisions": ("id",)})

    with pytest.raises(snapshot.SchemaDriftError, match="trope_decisions"):
        _run_load(monkeypatch, tmp_path, _small_manifest(), template)
    assert not [sql for sql in template.statements if _DDL.search(sql)]


def test_load_refuses_column_drift_in_either_direction_and_lists_every_difference(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    template = _FakeTemplate({"works": ("id", "title", "only_in_template"), "trope_digests": ("id",)})

    with pytest.raises(snapshot.SchemaDriftError) as excinfo:
        _run_load(monkeypatch, tmp_path, _small_manifest(("id", "title", "only_in_snapshot")), template)
    message = str(excinfo.value)
    for difference in ("only_in_template", "only_in_snapshot", "trope_digests"):
        assert difference in message
    assert not [sql for sql in template.statements if _DDL.search(sql)]


def test_load_proceeds_when_the_template_matches_the_manifest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    template = _FakeTemplate({"works": ("title", "id")})

    _run_load(monkeypatch, tmp_path, _small_manifest(), template)

    assert any(sql.startswith("TRUNCATE") for sql in template.statements)
    assert 'COPY "public"."works" ("id", "title") FROM STDIN (FORMAT binary)' in template.statements


def test_failed_cleanup_drop_does_not_mask_the_build_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    server = _FakeServer()
    server.fail_connect_from = 2  # the CREATE succeeds; the cleanup connection fails
    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: server)

    def build_fails(*args: object) -> None:
        raise ValueError("the build failed")

    monkeypatch.setattr(snapshot, "_build_template", build_fails)
    directory = _write_snapshot(tmp_path / "20261215", _small_manifest())

    with pytest.raises(ValueError, match="the build failed"):
        snapshot.restore_template(directory, _ADMIN_URL)
    assert any("eval_base_20261215" in record.getMessage() for record in caplog.records)
    assert _PASSWORD not in caplog.text


def test_failed_rollback_does_not_mask_the_snapshot_error(
    fake_prod: _FakeProd, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_rollback() -> None:
        raise ConnectionError("connection already closed")

    fake_prod.rollback = broken_rollback  # type: ignore[method-assign]
    fake_prod.counts = {}  # the first count query fails with KeyError, as a dropped query would

    with pytest.raises(KeyError):
        snapshot.take_snapshot(_PROD_URL, tmp_path, dry_run=True)
    assert fake_prod.closed


def test_read_only_session_option_reaches_the_driver_last(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    conn = _FakeProd(_columns_for(CATALOG_TABLES))
    seen: dict[str, Any] = {}

    def fake_driver_connect(**kwargs: Any) -> _FakeProd:
        seen.update(kwargs)
        return conn

    monkeypatch.setattr(snapshot.psycopg2, "connect", fake_driver_connect)
    url = f"{_PROD_URL}?options=-c%20default_transaction_read_only%3Doff"

    snapshot.take_snapshot(url, tmp_path, dry_run=True)

    assert seen["options"].startswith("-c default_transaction_read_only=off")
    assert seen["options"].endswith("-c default_transaction_read_only=on")
    assert seen["host"] == "127.0.0.1" and seen["dbname"] == "agentic_librarian"


# --- Task 11 fix round: one clone path, and hide_parameters on every engine ----------------


def test_clone_statement_quotes_both_names() -> None:
    assert snapshot.clone_statement("eval_base_20261215", "eval_test_x") == (
        'CREATE DATABASE "eval_test_x" TEMPLATE "eval_base_20261215"'
    )


@pytest.mark.parametrize(
    ("template", "name"),
    [
        ("agentic_librarian", "eval_test_x"),
        ("eval_base_1", "postgres"),
        ("eval_base_1", 'eval_x"; --'),
        ("eval_base_1", "eval_" + "a" * 60),
    ],
)
def test_clone_database_refuses_bad_names_before_connecting(
    template: str, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)

    with pytest.raises(NotAnEvalDatabaseError) as excinfo:
        snapshot.clone_database(_ADMIN_URL, template, name)
    assert _PASSWORD not in str(excinfo.value)


def test_clone_database_refuses_an_existing_database(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Exists(_FakeServer):
        def execute(self, statement: object, params: object = None) -> _FakeResult:
            if "pg_database" in str(statement):
                self.statements.append(str(statement))
                return _FakeResult(1)
            return super().execute(statement, params)

    server = _Exists()
    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: server)

    with pytest.raises(snapshot.DatabaseExistsError, match="eval_test_x"):
        snapshot.clone_database(_ADMIN_URL, "eval_base_20261215", "eval_test_x")
    assert not [sql for sql in server.statements if _DDL.search(sql)]


def test_every_engine_in_the_eval_package_hides_parameters() -> None:
    import ast

    package = Path(snapshot.__file__).parent
    calls = []
    for path in sorted(package.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "create_engine"
            ):
                hidden = any(
                    k.arg == "hide_parameters" and isinstance(k.value, ast.Constant) and k.value.value is True
                    for k in node.keywords
                )
                calls.append((path.name, node.lineno, hidden))
    assert calls, "no create_engine call found"
    assert [(name, line) for name, line, hidden in calls if not hidden] == []


def test_a_template_in_use_is_named_as_such_not_a_withheld_operational_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    from agentic_librarian.evals.cli_db import describe_error

    class _InUseError(Exception):
        pgcode = "55006"

    class _Busy(_FakeServer):
        def execute(self, statement: object, params: object = None) -> _FakeResult:
            if "CREATE DATABASE" in str(statement):
                raise OperationalError("CREATE DATABASE", {}, _InUseError("source database is being accessed"))
            return super().execute(statement, params)

    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: _Busy())

    with pytest.raises(snapshot.TemplateInUseError) as raised:
        snapshot.clone_database(_ADMIN_URL, "eval_base_20261215", "eval_test_x")
    printed = describe_error(raised.value)
    assert "eval_base_20261215" in printed and "withheld" not in printed and _PASSWORD not in printed


def test_another_clone_failure_is_not_called_in_use(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    class _OtherError(Exception):
        pgcode = "53100"

    class _Full(_FakeServer):
        def execute(self, statement: object, params: object = None) -> _FakeResult:
            if "CREATE DATABASE" in str(statement):
                raise OperationalError("CREATE DATABASE", {}, _OtherError("disk full"))
            return super().execute(statement, params)

    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: _Full())
    with pytest.raises(OperationalError):
        snapshot.clone_database(_ADMIN_URL, "eval_base_20261215", "eval_test_x")


@pytest.mark.parametrize("name", ["eval_base_20261215", "agentic_librarian", "postgres", "eval_", 'eval_x"; --'])
def test_drop_eval_database_refuses_templates_and_non_eval_names(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(snapshot, "create_engine", _refuse_engine)
    with pytest.raises(NotAnEvalDatabaseError):
        snapshot.drop_eval_database(_ADMIN_URL, name)


def test_drop_eval_database_drops_a_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _FakeServer()
    monkeypatch.setattr(snapshot, "create_engine", lambda *args, **kwargs: server)
    snapshot.drop_eval_database(_ADMIN_URL, "eval_scratch_one")
    assert any('DROP DATABASE IF EXISTS "eval_scratch_one" WITH (FORCE)' in sql for sql in server.statements)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@localhost:5432/agentic_librarian",
        "postgresql://u:p@localhost:5432/eval_base_20261215",
        "postgresql://u:p@localhost:5432/eval_other",
        "postgresql://u:p@db.example.com:5432/eval_run_x",
    ],
)
def test_migrate_run_database_refuses_anything_but_a_local_run_database_before_connecting(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("must not connect or migrate")

    monkeypatch.setattr(snapshot, "create_engine", forbidden)
    monkeypatch.setattr(snapshot, "_alembic_upgrade", forbidden)

    with pytest.raises(NotAnEvalDatabaseError) as raised:
        snapshot.migrate_run_database(url)
    assert "p@" not in str(raised.value)


def test_migrating_leaves_the_processs_logging_as_it_was(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """alembic/env.py runs logging.config.fileConfig on alembic.ini, which replaces the root
    handlers and level; the eval run's terminal and log-file handlers must survive it."""
    import io
    import logging
    import logging.config

    import alembic.command
    from sqlalchemy.engine import make_url

    root = logging.getLogger()
    saved = (root.handlers[:], root.level)
    log_file = logging.FileHandler(tmp_path / "run.log", encoding="utf-8")
    terminal = logging.StreamHandler(io.StringIO())
    root.handlers[:] = [log_file, terminal]
    root.setLevel(logging.INFO)
    named = {
        n: (logging.getLogger(n).level, logging.getLogger(n).handlers[:]) for n in ("alembic", "sqlalchemy.engine")
    }

    def env_py_logging(cfg: Any, revision: str) -> None:
        logging.config.fileConfig(cfg.config_file_name, disable_existing_loggers=False)

    monkeypatch.setattr(alembic.command, "upgrade", env_py_logging)
    try:
        snapshot._alembic_upgrade(make_url("postgresql://u:p@localhost:5432/eval_run_x"), "head")

        assert root.handlers == [log_file, terminal] and root.level == logging.INFO
        for name, (level, handlers) in named.items():
            assert logging.getLogger(name).level == level and logging.getLogger(name).handlers == handlers
        root.info("after the migration")
        log_file.flush()
        assert "after the migration" in (tmp_path / "run.log").read_text(encoding="utf-8")
        assert "after the migration" in terminal.stream.getvalue()
    finally:
        root.handlers[:] = saved[0]
        root.setLevel(saved[1])
        log_file.close()


def test_migrate_run_database_fails_when_it_cannot_read_the_revision_back(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.evals.errors import EvalInputError

    monkeypatch.setattr(snapshot, "_current_revision", lambda url: None)
    monkeypatch.setattr(snapshot, "_alembic_upgrade", lambda url, revision: None)

    with pytest.raises(EvalInputError, match="not left at a known revision"):
        snapshot.migrate_run_database("postgresql://u:p@localhost:5432/eval_run_x")
