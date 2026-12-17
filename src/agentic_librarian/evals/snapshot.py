"""Catalog snapshot from prod, the local template database, and per-run eval databases.

This is the only part of the eval suite that connects to production. Prod is read inside
one ``REPEATABLE READ READ ONLY`` transaction on a session that is itself read-only, and
only ``SELECT`` and ``COPY (SELECT ...) TO STDOUT`` run there; the transaction is rolled
back, never committed. Only ``CATALOG_TABLES`` are copied.

The schema is never taken from prod: the template is migrated with the repo's Alembic
chain to the revision prod was at, loaded, then migrated to head. Column lists come from
prod's catalog, not from the models, because the models describe head and prod may be
behind it (CLAUDE.md rule 11).

Every local database this module creates, loads or drops is checked by
``assert_eval_database`` or by the ``eval_run_``/``eval_base_`` name rules first, and every
server it runs DDL on is checked by ``assert_not_cloud_sql`` on the open connection, because
the prod proxy's URL looks local. URLs and passwords never appear in output or exception
messages.
"""

import json
import logging
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg2
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError

from agentic_librarian.evals.constants import READ_ONLY_SESSION, REPO_ROOT
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.guard import (
    EVAL_DB_PREFIX,
    NotAnEvalDatabaseError,
    assert_eval_database,
    assert_not_cloud_sql,
)
from agentic_librarian.evals.tables import CATALOG_TABLES

logger = logging.getLogger(__name__)

DEFAULT_SNAPSHOT_ROOT = Path.home() / ".shelfwright-eval" / "snapshots"
MANIFEST_FILE = "manifest.json"
TEMPLATE_PREFIX = "eval_base_"
RUN_PREFIX = "eval_run_"

_REPO_ROOT = REPO_ROOT
_NAME = re.compile(r"[a-z_][a-z0-9_]*")
_RUN_ID = re.compile(r"[a-z0-9_]+")
_SNAPSHOT_ID = re.compile(r"[0-9]{8}")
# Postgres truncates identifiers past 63 bytes, so a longer name would silently alias another.
_MAX_IDENTIFIER = 63

READ_ONLY_TRANSACTION = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"
_READ_ONLY_SESSION = READ_ONLY_SESSION
# Binary COPY round-trips every type exactly (vectors, JSONB, arrays, timestamptz) without
# depending on either server's DateStyle, TimeZone or float settings; both ends are at the
# same Alembic revision, so the column types match as binary COPY requires. Residual: a
# binary array embeds its element type's OID, so an array of an extension or enum type
# (none today; genres/moods are varchar[]) would fail to load, loudly, on a fresh database.
_COPY_FORMAT = "(FORMAT binary)"

# pg_catalog rather than information_schema: information_schema.columns hides tables the
# role cannot read, which would misreport a missing grant as an absent table.
_COLUMNS_SQL = (
    "SELECT c.relname, a.attname FROM pg_catalog.pg_attribute a "
    "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
    "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname = ANY(%s) "
    "AND a.attnum > 0 AND NOT a.attisdropped AND a.attgenerated = '' "
    "ORDER BY c.relname, a.attnum"
)


class DatabaseExistsError(RuntimeError):
    """Raised when the database a clone would create already exists."""


class TemplateInUseError(RuntimeError):
    """Postgres refused to copy the template because something is connected to it (SQLSTATE 55006)."""


# Postgres's "object in use": CREATE DATABASE ... TEMPLATE refuses while the template has sessions.
OBJECT_IN_USE = "55006"


class SchemaDriftError(RuntimeError):
    """Raised when the template's schema at the snapshot's revision differs from the snapshot's."""


@dataclass(frozen=True)
class Manifest:
    """What a snapshot holds and where prod was when it was taken."""

    snapshot_id: str
    taken_at: str
    prod_alembic_revision: str
    catalog_row_counts: dict[str, int]
    tables: tuple[str, ...]
    columns: dict[str, tuple[str, ...]]
    absent_tables: tuple[str, ...]

    def to_json(self) -> str:
        """Serialise to the ``manifest.json`` form."""
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Manifest":
        """Build from a decoded ``manifest.json`` or ``eval_manifest`` mapping."""
        return cls(
            snapshot_id=str(data["snapshot_id"]),
            taken_at=str(data["taken_at"]),
            prod_alembic_revision=str(data["prod_alembic_revision"]),
            catalog_row_counts={str(k): int(v) for k, v in data["catalog_row_counts"].items()},
            tables=tuple(data["tables"]),
            columns={str(k): tuple(v) for k, v in data["columns"].items()},
            absent_tables=tuple(data["absent_tables"]),
        )

    @classmethod
    def from_json(cls, raw: str) -> "Manifest":
        """Parse the ``manifest.json`` form."""
        return cls.from_dict(json.loads(raw))


@dataclass(frozen=True)
class TableCopy:
    """How one catalog table is read from prod and loaded locally."""

    table: str
    columns: tuple[str, ...]
    select_sql: str
    load_sql: str


def _quote(name: str, *, kind: str) -> str:
    # Names are interpolated into SQL, so only plain lower-case identifiers are accepted.
    if not _NAME.fullmatch(name) or len(name) > _MAX_IDENTIFIER:
        raise EvalInputError(f"refusing {kind} name {name!r}: only [a-z0-9_] identifiers are allowed")
    return f'"{name}"'


def _load_order() -> list[str]:
    from agentic_librarian.db.models import Base

    return [table.name for table in Base.metadata.sorted_tables]


def plan_copy(
    columns_by_table: dict[str, tuple[str, ...]], tables: frozenset[str] = CATALOG_TABLES
) -> tuple[TableCopy, ...]:
    """Plan the COPY of each table, parents before children.

    Args:
        columns_by_table: Column names per table, as read from the source database.
        tables: The tables that may be planned; must be a subset of ``CATALOG_TABLES``.

    Returns:
        One ``TableCopy`` per table in ``columns_by_table``, in foreign-key load order.

    Raises:
        ValueError: If a name is not a plain identifier, a table has no columns, or a table
            is not a catalog table.
    """
    outside = tables - CATALOG_TABLES
    if outside:
        raise EvalInputError(f"refusing to plan non-catalog tables: {sorted(outside)}")
    for table, columns in columns_by_table.items():
        _quote(table, kind="table")
        if not columns:
            raise EvalInputError(f"table {table!r} has no columns to copy")
        if len(set(columns)) != len(columns):
            raise EvalInputError(f"table {table!r} lists a column twice")
        for column in columns:
            _quote(column, kind="column")
        if table not in tables:
            raise EvalInputError(f"refusing to copy {table!r}: it is not a catalog table")

    order = {name: index for index, name in enumerate(_load_order())}
    planned = sorted(columns_by_table, key=lambda name: (order.get(name, len(order)), name))
    plan = []
    for table in planned:
        columns = tuple(columns_by_table[table])
        column_list = ", ".join(_quote(column, kind="column") for column in columns)
        qualified = f'"public".{_quote(table, kind="table")}'
        plan.append(
            TableCopy(
                table=table,
                columns=columns,
                select_sql=f"SELECT {column_list} FROM {qualified}",
                load_sql=f"COPY {qualified} ({column_list}) FROM STDIN {_COPY_FORMAT}",
            )
        )
    return tuple(plan)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _redact(message: str, password: str | None) -> str:
    return message.replace(password, "***") if password else message


def _connect(url: str, **overrides: str) -> Any:
    """A raw psycopg2 connection (COPY needs ``copy_expert``); errors carry no password."""
    parsed = make_url(url)
    kwargs: dict[str, Any] = parsed.translate_connect_args(username="user", database="dbname")
    kwargs.update({key: value for key, value in parsed.query.items() if isinstance(value, str)})
    options = " ".join(part for part in (kwargs.get("options"), overrides.pop("options", None)) if part)
    if options:
        kwargs["options"] = options
    kwargs.update(overrides)
    try:
        return psycopg2.connect(**kwargs)
    except psycopg2.Error as exc:
        raise ConnectionError(_redact(f"could not connect to the database: {exc}".strip(), parsed.password)) from None


def _connect_source(url: str, **overrides: str) -> Any:
    return _connect(url, **overrides)


def _best_effort(action: str, step: Any) -> None:
    """Run a cleanup step without letting its failure replace the error being handled."""
    try:
        step()
    except Exception as exc:
        logger.warning("could not %s (%s); continuing", action, type(exc).__name__)


def snapshot_directory(root: Path, snapshot_id: str) -> Path:
    """The directory a snapshot with this id lives in under ``root``."""
    return Path(root) / snapshot_id


def load_manifest_file(directory: Path) -> Manifest:
    """Read ``manifest.json`` from a snapshot directory."""
    return Manifest.from_json((Path(directory) / MANIFEST_FILE).read_text(encoding="utf-8"))


def take_snapshot(prod_url: str, out_dir: Path, *, dry_run: bool) -> Manifest:
    """Copy the catalog tables from prod into ``out_dir/<snapshot_id>/``.

    Prints the table list and row counts (never the URL). With ``dry_run`` nothing is
    copied and nothing is written.

    Args:
        prod_url: SQLAlchemy URL of the source database (prod, through the proxy).
        out_dir: The snapshots root, e.g. ``DEFAULT_SNAPSHOT_ROOT``.
        dry_run: Only read the revision, columns and counts.

    Returns:
        The snapshot's manifest.

    Raises:
        FileExistsError: If a snapshot with today's id already exists under ``out_dir``.
    """
    now = _utcnow()
    snapshot_id = now.strftime("%Y%m%d")
    final_dir = snapshot_directory(out_dir, snapshot_id)
    if not dry_run and final_dir.exists():
        raise FileExistsError(f"snapshot {snapshot_id} already exists at {final_dir}")

    conn = _connect_source(prod_url, options=_READ_ONLY_SESSION)
    try:
        with conn.cursor() as cur:
            cur.execute(READ_ONLY_TRANSACTION)
            cur.execute('SELECT version_num FROM "public"."alembic_version"')
            revisions = cur.fetchall()
            if len(revisions) != 1:
                raise RuntimeError(f"expected one Alembic revision on the source, found {len(revisions)}")
            revision = str(revisions[0][0])

            cur.execute(_COLUMNS_SQL, (sorted(CATALOG_TABLES),))
            columns: dict[str, list[str]] = {}
            for table, column in cur.fetchall():
                columns.setdefault(table, []).append(column)
            plan = plan_copy({table: tuple(cols) for table, cols in columns.items()})
            absent = tuple(sorted(CATALOG_TABLES - set(columns)))

            counts: dict[str, int] = {}
            for copy in plan:
                cur.execute(f'SELECT count(*) FROM "public"."{copy.table}"')
                counts[copy.table] = int(cur.fetchone()[0])

            manifest = Manifest(
                snapshot_id=snapshot_id,
                taken_at=now.isoformat(),
                prod_alembic_revision=revision,
                catalog_row_counts=counts,
                tables=tuple(copy.table for copy in plan),
                columns={copy.table: copy.columns for copy in plan},
                absent_tables=absent,
            )
            _print_summary(manifest, dry_run=dry_run)
            if dry_run:
                return manifest

            # Written beside the final directory and renamed at the end, so a crashed run
            # never leaves a directory that looks like a complete snapshot.
            partial = Path(out_dir) / f"{snapshot_id}.partial"
            if partial.exists():
                shutil.rmtree(partial)
            partial.mkdir(parents=True)
            for copy in plan:
                with (partial / f"{copy.table}.copy").open("wb") as handle:
                    cur.copy_expert(f"COPY ({copy.select_sql}) TO STDOUT {_COPY_FORMAT}", handle)
            (partial / MANIFEST_FILE).write_text(manifest.to_json() + "\n", encoding="utf-8")
            partial.rename(final_dir)
            return manifest
    finally:
        _best_effort("roll back the source transaction", conn.rollback)
        _best_effort("close the source connection", conn.close)


def _print_summary(manifest: Manifest, *, dry_run: bool) -> None:
    heading = "Dry run: nothing copied" if dry_run else f"Snapshot {manifest.snapshot_id}"
    print(f"{heading}. Source Alembic revision: {manifest.prod_alembic_revision}")
    for table in manifest.tables:
        print(f"  {table:<32} {manifest.catalog_row_counts[table]:>10} rows")
    if manifest.absent_tables:
        print(f"  Absent on the source (skipped): {', '.join(manifest.absent_tables)}")


def _local_eval_url(admin_url: str, name: str) -> URL:
    """``admin_url`` pointed at database ``name``, refused unless local and ``eval_``-named."""
    try:
        url = make_url(admin_url).set(database=name)
    except Exception as exc:
        raise NotAnEvalDatabaseError("refusing: admin URL could not be parsed") from exc
    assert_eval_database(url.render_as_string(hide_password=False), connect=False)
    return url


def _check_identifier(name: str, pattern: re.Pattern[str], prefix: str) -> None:
    suffix = name[len(prefix) :] if name.startswith(prefix) else None
    if suffix is None or not pattern.fullmatch(suffix) or len(name) > _MAX_IDENTIFIER:
        raise NotAnEvalDatabaseError(f"refusing database name {name!r}: expected {prefix}<{pattern.pattern}>")


def _alembic_config(url: URL) -> Any:
    from alembic.config import Config

    ini = _REPO_ROOT / "alembic.ini"
    if not ini.exists():
        raise FileNotFoundError(f"alembic.ini not found at {ini}; run from a repo checkout")
    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(_REPO_ROOT / "alembic"))
    # Config values go through configparser interpolation, so a literal % must be doubled.
    cfg.set_main_option("sqlalchemy.url", url.render_as_string(hide_password=False).replace("%", "%%"))
    return cfg


# The loggers alembic.ini configures; alembic/env.py applies it with logging.config.fileConfig.
_ALEMBIC_INI_LOGGERS = ("", "sqlalchemy.engine", "alembic")


@contextmanager
def _logging_kept() -> Iterator[None]:
    """Put the root and alembic.ini's loggers back as they were.

    ``fileConfig`` replaces the root handlers (closing the old ones) and drops root to
    WARNING, which would silence an eval run's terminal lines and log file. Closed handlers
    are reinstated as they were: a file handler reopens on its next record.
    """
    kept = []
    for name in _ALEMBIC_INI_LOGGERS:
        log = logging.getLogger(name)
        kept.append((log, log.level, log.handlers[:], log.propagate, log.disabled))
    try:
        yield
    finally:
        for log, level, handlers, propagate, disabled in kept:
            log.handlers[:] = handlers
            log.setLevel(level)
            log.propagate = propagate
            log.disabled = disabled


def _alembic_upgrade(url: URL, revision: str) -> None:
    from alembic import command

    with _logging_kept():
        command.upgrade(_alembic_config(url), revision)


def _current_revision(url: URL) -> str | None:
    """The revision a database's ``alembic_version`` holds; None when it has no such table or row."""
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            exists = conn.execute(text("SELECT to_regclass('public.alembic_version')")).scalar()
            if exists is None:
                return None
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    finally:
        engine.dispose()


def migrate_run_database(url: str) -> str:
    """Upgrade a run database to this tree's Alembic head.

    The template is built at the revision prod was at, so a run database cloned from it may
    be behind the models the run's code uses. A database whose revision this tree does not
    know (the template is ahead of the tree, for instance after a branch switch) is refused
    before anything is changed. Only the given URL is touched; ``DATABASE_URL`` and the
    process environment are not read or set.

    Args:
        url: The run database's URL (it carries credentials; never print it).

    Returns:
        The revision the database is at afterwards (the tree's head).

    Raises:
        NotAnEvalDatabaseError: If the name does not start ``eval_run_`` or the host is not
            local; raised before any connection.
        EvalInputError: If the database's revision is not one this tree's migrations know.
    """
    from alembic.script import ScriptDirectory
    from alembic.util import CommandError

    try:
        parsed = make_url(url)
    except Exception as exc:
        raise NotAnEvalDatabaseError("refusing: database URL could not be parsed") from exc
    _check_identifier(parsed.database or "", _RUN_ID, RUN_PREFIX)
    assert_eval_database(url, connect=False)

    scripts = ScriptDirectory.from_config(_alembic_config(parsed))
    head = scripts.get_current_head()
    current = _current_revision(parsed)
    if current is not None:
        try:
            scripts.get_revision(current)
        except CommandError as exc:
            raise EvalInputError(
                f"the run database is at Alembic revision {current}, which this tree does not know"
                f" (its head is {head}); the template is ahead of this checkout. Switch to the branch that has"
                " that migration or rebuild the template; nothing was changed"
            ) from exc
    _alembic_upgrade(parsed, "head")
    reached = _current_revision(parsed)
    if reached is None:
        raise EvalInputError(
            f"the run database was not left at a known revision after the upgrade (the tree's head is {head})"
        )
    return reached


def restore_template(snapshot_dir: Path, admin_url: str) -> str:
    """Build the template database ``eval_base_<snapshot_id>`` from a snapshot.

    Migrates an empty database to the revision prod was at, loads the catalog rows, migrates
    to head, and records the manifest in ``eval_manifest``. On any failure the half-built
    template is dropped.

    Args:
        snapshot_dir: The snapshot's directory (holding ``manifest.json`` and the data files).
        admin_url: URL of a local maintenance database (e.g. ``postgres``) with CREATEDB.

    Returns:
        The template database's name.

    Raises:
        NotAnEvalDatabaseError: If the admin URL is not local, the server is Cloud SQL, or the
            snapshot id is malformed.
        SchemaDriftError: If the template's columns at the snapshot's revision differ from it.
        FileExistsError: If the template already exists.
    """
    _local_eval_url(admin_url, f"{TEMPLATE_PREFIX}00000000")
    manifest = load_manifest_file(snapshot_dir)
    template = f"{TEMPLATE_PREFIX}{manifest.snapshot_id}"
    _check_identifier(template, _SNAPSHOT_ID, TEMPLATE_PREFIX)
    template_url = _local_eval_url(admin_url, template)
    plan = plan_copy(manifest.columns)
    if tuple(copy.table for copy in plan) != manifest.tables:
        raise EvalInputError("manifest tables do not match its column lists")
    for copy in plan:
        if not (Path(snapshot_dir) / f"{copy.table}.copy").is_file():
            raise FileNotFoundError(f"snapshot is missing {copy.table}.copy")

    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with admin.connect() as conn:
            assert_not_cloud_sql(conn)
            if conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": template}).scalar():
                raise FileExistsError(f"template database {template} already exists; drop it to rebuild")
            conn.execute(text(f'CREATE DATABASE "{template}"'))
        try:
            _build_template(Path(snapshot_dir), template_url, manifest, plan)
        except BaseException:

            def drop_half_built() -> None:
                with admin.connect() as conn:
                    conn.execute(text(f'DROP DATABASE IF EXISTS "{template}" WITH (FORCE)'))

            _best_effort(f"drop the half-built template {template}; drop it by hand", drop_half_built)
            raise
    finally:
        admin.dispose()
    return template


def _build_template(directory: Path, url: URL, manifest: Manifest, plan: tuple[TableCopy, ...]) -> None:
    rendered = url.render_as_string(hide_password=False)
    assert_eval_database(rendered)
    engine = create_engine(rendered, hide_parameters=True)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    finally:
        engine.dispose()

    _alembic_upgrade(url, manifest.prod_alembic_revision)
    _load(directory, rendered, manifest, plan)
    _alembic_upgrade(url, "head")

    engine = create_engine(rendered, hide_parameters=True)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE eval_manifest (key text PRIMARY KEY, value jsonb NOT NULL)"))
            for key, value in asdict(manifest).items():
                conn.execute(
                    text("INSERT INTO eval_manifest (key, value) VALUES (:k, CAST(:v AS jsonb))"),
                    {"k": key, "v": json.dumps(value)},
                )
    finally:
        engine.dispose()


def _load(directory: Path, url: str, manifest: Manifest, plan: tuple[TableCopy, ...]) -> None:
    conn = _connect(url)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            if not str(cur.fetchone()[0]).startswith(TEMPLATE_PREFIX):
                raise NotAnEvalDatabaseError("refusing to load into a database not named eval_base_")
            assert_not_cloud_sql(cur)
            _refuse_schema_drift(cur, manifest)
            # Migrations seed rows (the style vocabulary, the default user); the snapshot
            # carries prod's own copy of every catalog row, and reader tables stay empty.
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )
            existing = sorted(row[0] for row in cur.fetchall())
            if existing:
                cur.execute(
                    "TRUNCATE " + ", ".join(f'"public".{_quote(name, kind="table")}' for name in existing) + " CASCADE"
                )
            for copy in plan:
                with (directory / f"{copy.table}.copy").open("rb") as handle:
                    cur.copy_expert(copy.load_sql, handle)
                cur.execute(f'SELECT count(*) FROM "public"."{copy.table}"')
                loaded = int(cur.fetchone()[0])
                expected = manifest.catalog_row_counts[copy.table]
                if loaded != expected:
                    raise RuntimeError(f"{copy.table}: loaded {loaded} rows, snapshot recorded {expected}")
                _reset_sequences(cur, copy)
        conn.commit()
    except BaseException:
        _best_effort("roll back the template load", conn.rollback)
        raise
    finally:
        _best_effort("close the template connection", conn.close)


def _refuse_schema_drift(cur: Any, manifest: Manifest) -> None:
    """Refuse to load unless the template, at the snapshot's revision, has the snapshot's columns.

    Data is copied by explicit column list, so drift would otherwise load a different catalog
    silently: an extra template column gets its default, and a table prod lacked stays empty.
    """
    cur.execute(_COLUMNS_SQL, (sorted(CATALOG_TABLES),))
    template: dict[str, set[str]] = {}
    for table, column in cur.fetchall():
        template.setdefault(table, set()).add(column)

    differences = [
        f"{table}: in the template but absent on the source" for table in manifest.absent_tables if table in template
    ]
    for table in manifest.tables:
        expected = set(manifest.columns[table])
        found = template.get(table)
        if found is None:
            differences.append(f"{table}: on the source but missing from the template")
            continue
        if found - expected:
            differences.append(f"{table}: columns only in the template: {sorted(found - expected)}")
        if expected - found:
            differences.append(f"{table}: columns only in the snapshot: {sorted(expected - found)}")
    if differences:
        raise SchemaDriftError(
            f"template at revision {manifest.prod_alembic_revision} does not match the snapshot: "
            + "; ".join(differences)
        )


def _reset_sequences(cur: Any, copy: TableCopy) -> None:
    # COPY bypasses column defaults, so a sequence would otherwise hand out ids already loaded.
    qualified = f'"public"."{copy.table}"'
    for column in copy.columns:
        cur.execute("SELECT pg_get_serial_sequence(%s, %s)", (qualified, column))
        sequence = cur.fetchone()[0]
        if sequence:
            cur.execute(
                f'SELECT setval(%s, COALESCE((SELECT max("{column}") FROM {qualified}), 0) + 1, false)',
                (sequence,),
            )


def clone_statement(template: str, name: str) -> str:
    """The DDL that copies ``template`` as ``name``; both must be plain identifiers.

    Raises:
        ValueError: If a name is not a plain lower-case identifier.
    """
    return f"CREATE DATABASE {_quote(name, kind='database')} TEMPLATE {_quote(template, kind='database')}"


def clone_database(admin_url: str, template: str, name: str) -> str:
    """Create database ``name`` as a copy of ``template`` on the local server.

    The one place an eval database is cloned (run databases and ``librarian-eval db clone``).
    Both names must be plain ``eval_`` identifiers; the server is fingerprinted for Cloud SQL
    before the DDL runs. Postgres refuses the copy while anything is connected to the template.

    Args:
        admin_url: URL of a local maintenance database with CREATEDB.
        template: The database to copy (``eval_...``).
        name: The new database (``eval_...``).

    Returns:
        The new database's URL (it carries the admin credentials; never print it).

    Raises:
        NotAnEvalDatabaseError: If a name is not an ``eval_`` identifier, the admin URL is not
            local, or the server is Cloud SQL.
        DatabaseExistsError: If ``name`` already exists.
        TemplateInUseError: If anything is connected to the template.
    """
    for database in (template, name):
        if not (_NAME.fullmatch(database) and database.startswith(EVAL_DB_PREFIX)) or len(database) > _MAX_IDENTIFIER:
            raise NotAnEvalDatabaseError(f"refusing database name {database!r}: expected eval_<[a-z0-9_]>")
    _local_eval_url(admin_url, template)
    url = _local_eval_url(admin_url, name)

    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with admin.connect() as conn:
            assert_not_cloud_sql(conn)
            if conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}).scalar():
                raise DatabaseExistsError(f"database {name} already exists")
            try:
                conn.execute(text(clone_statement(template, name)))
            except OperationalError as error:
                if getattr(error.orig, "pgcode", None) != OBJECT_IN_USE:
                    raise
                raise TemplateInUseError(
                    f"cannot copy {template}: another session is connected to it (another eval run, or an open"
                    " psql or GUI); close it and run again"
                ) from None
    finally:
        admin.dispose()
    rendered = url.render_as_string(hide_password=False)
    assert_eval_database(rendered)
    return rendered


def create_run_database(admin_url: str, template: str, run_id: str) -> str:
    """Clone the template into a throwaway ``eval_run_<run_id>`` database.

    Args:
        admin_url: URL of a local maintenance database with CREATEDB.
        template: The template's name (``eval_base_...``).
        run_id: Lower-case ``[a-z0-9_]`` run identifier.

    Returns:
        The run database's URL (it carries the admin credentials; never print it).

    Raises:
        NotAnEvalDatabaseError: If a name is malformed, the admin URL is not local, or the
            server is Cloud SQL.
        DatabaseExistsError: If the run database already exists.
    """
    _check_identifier(template, _RUN_ID, TEMPLATE_PREFIX)
    name = f"{RUN_PREFIX}{run_id}"
    _check_identifier(name, _RUN_ID, RUN_PREFIX)
    return clone_database(admin_url, template, name)


def drop_run_database(admin_url: str, name: str) -> None:
    """Drop a run database; refuses any name not starting ``eval_run_``.

    Args:
        admin_url: URL of a local maintenance database with CREATEDB.
        name: The run database's name.

    Raises:
        NotAnEvalDatabaseError: If the name is not a run database's, the admin URL is not
            local, or the server is Cloud SQL.
    """
    _check_identifier(name, _RUN_ID, RUN_PREFIX)
    _drop(admin_url, name)


def drop_eval_database(admin_url: str, name: str) -> None:
    """Drop any local ``eval_`` database that is not a template: run databases and ``db clone`` copies.

    Args:
        admin_url: URL of a local maintenance database with CREATEDB.
        name: ``eval_<[a-z0-9_]>``, not ``eval_base_*``.

    Raises:
        NotAnEvalDatabaseError: If the name is a template's or not an ``eval_`` identifier,
            the admin URL is not local, or the server is Cloud SQL.
    """
    if name.startswith(TEMPLATE_PREFIX):
        raise NotAnEvalDatabaseError(f"refusing to drop {name}: it is a template")
    _check_identifier(name, _RUN_ID, EVAL_DB_PREFIX)
    _drop(admin_url, name)


def _drop(admin_url: str, name: str) -> None:
    _local_eval_url(admin_url, name)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    try:
        with admin.connect() as conn:
            assert_not_cloud_sql(conn)
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        admin.dispose()


def read_manifest(url: str) -> Manifest:
    """Read the manifest ``restore_template`` recorded in an eval database.

    Args:
        url: URL of a local eval database cloned from a template.

    Returns:
        The snapshot's manifest.
    """
    assert_eval_database(url)
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT key, value FROM eval_manifest")).all()
    finally:
        engine.dispose()
    return Manifest.from_dict(dict(rows))
