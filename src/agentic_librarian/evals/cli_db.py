"""``librarian-eval``'s database and reader commands, and the settings and engines they use.

``db snapshot`` / ``restore`` / ``series`` / ``clone`` / ``drop`` and ``readers seed`` / ``copy`` /
``holdout`` / ``preflight``. The parser, ``main`` and the other commands live in ``cli.py``, which imports
these back. The same rules hold here: settings come only from the environment, every engine
hides bound parameters, only counts and synthetic data are printed, and a failure is shown
through ``describe_error``.

Like ``cli.py`` this module imports neither ``google.adk``, the ``agentic_librarian.agents``
package nor MLflow at import time; ``evals.readers`` (which brings MLflow) and ``evals.holdout``
are imported inside the ``readers`` commands.
"""

from __future__ import annotations

import argparse
import os
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from agentic_librarian.db.models import User
from agentic_librarian.evals.cases import load_cases
from agentic_librarian.evals.constants import READ_ONLY_SESSION, REAL_READERS
from agentic_librarian.evals.guard import assert_eval_database, assert_not_cloud_sql
from agentic_librarian.evals.personas import load_personas, template_email
from agentic_librarian.evals.snapshot import (
    MANIFEST_FILE,
    TEMPLATE_PREFIX,
    clone_database,
    drop_eval_database,
    load_manifest_file,
    restore_template,
    snapshot_directory,
    take_snapshot,
)

PROD_URL_ENV = "EVAL_PROD_URL"
ADMIN_URL_ENV = "EVAL_ADMIN_URL"
_TEMPLATE_NAME = re.compile(r"eval_base_[a-z0-9_]+")
_CLONE_NAME = re.compile(r"eval_[a-z0-9_]+")
_MAX_IDENTIFIER = 63


class SettingError(RuntimeError):
    """A required environment variable is unset; the message names it, never a value."""


class RefusedError(RuntimeError):
    """The command will not do what was asked; the message says why."""


# --- settings, engines and errors -------------------------------------------------------------


# Not the app's "localhost": see admin_url.
DEFAULT_HOST = "127.0.0.1"


def require_env(environ: Mapping[str, str], name: str) -> str:
    """A required setting's value.

    Raises:
        SettingError: If it is unset or blank (the message names it, never a value).
    """
    value = environ.get(name, "").strip()
    if not value:
        raise SettingError(f"{name} is not set")
    return value


def admin_url(environ: Mapping[str, str] | None = None) -> str:
    """The local maintenance-database URL eval databases are created and dropped through.

    ``EVAL_ADMIN_URL`` when set; otherwise built from the app's own ``POSTGRES_USER``,
    ``POSTGRES_PASSWORD``, ``POSTGRES_HOST`` and ``POSTGRES_PORT``, on the ``postgres`` database.
    Unset, the host is ``127.0.0.1`` and the port 5432. The app's own default host is ``localhost``
    (``db/session.py``, unchanged); the eval's is not, because a host that tries IPv6 first is refused
    there and waits about 2 seconds for every new connection, and the eval opens many (GH #347). Every
    eval connection comes from this URL, the run database's included. ``DATABASE_URL`` and
    ``POSTGRES_DB`` are ignored: they name the app's database, not the maintenance one.

    Args:
        environ: Where to look; defaults to ``os.environ``.

    Returns:
        The URL (it carries a password; never print it).

    Raises:
        SettingError: If neither form is complete.
    """
    environ = os.environ if environ is None else environ
    if environ.get(ADMIN_URL_ENV, "").strip():
        return environ[ADMIN_URL_ENV].strip()
    url = URL.create(
        "postgresql",
        username=require_env(environ, "POSTGRES_USER"),
        password=require_env(environ, "POSTGRES_PASSWORD"),
        host=environ.get("POSTGRES_HOST", DEFAULT_HOST),
        port=int(environ.get("POSTGRES_PORT", "5432")),
        database="postgres",
    )
    return url.render_as_string(hide_password=False)


def make_engine(url: str, **kwargs: Any) -> Engine:
    """Every engine this command creates: bound parameters stay out of errors and logs.

    Args:
        url: The database URL.
        **kwargs: Further ``create_engine`` options.

    Returns:
        An engine with ``hide_parameters`` on, no echo and no pool kept between uses.
    """
    return create_engine(url, hide_parameters=True, echo=False, poolclass=NullPool, **kwargs)


def prod_engine(url: str) -> Engine:
    """An engine on prod whose sessions are read-only at the server, under the copy's own guard."""
    return make_engine(url, connect_args={"options": READ_ONLY_SESSION})


@contextmanager
def eval_session(url: str) -> Iterator[Session]:
    """A session on a local eval database, its engine disposed afterwards."""
    engine = make_engine(url)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


@contextmanager
def prod_session(url: str) -> Iterator[Session]:
    """A session on prod with no transaction begun, its engine disposed afterwards."""
    engine = prod_engine(url)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


_EVAL_PACKAGE = "agentic_librarian.evals"
_WITHHELD = " (message withheld: it may carry data)"


def describe_error(error: BaseException) -> str:
    """An exception as it may be printed: its type, and its message only when that is safe.

    Shown in full: classes defined in ``agentic_librarian.evals`` (their messages are written
    without data; ``EvalInputError``, which the package raises in place of ``ValueError``, and
    ``CaseFileError`` are such classes). A pydantic ``ValidationError`` shows each error's
    location and type only: its message quotes the offending input. Anything else, including
    any plain ``ValueError``, shows its type with the message withheld.
    """
    name = type(error).__name__
    module = type(error).__module__
    if module == _EVAL_PACKAGE or module.startswith(_EVAL_PACKAGE + "."):
        return f"{name}: {error}"
    if isinstance(error, PydanticValidationError):
        problems = error.errors(include_input=False, include_url=False, include_context=False)
        where = "; ".join(f"{'.'.join(str(part) for part in p['loc']) or '(root)'} ({p['type']})" for p in problems)
        return f"{name}: {len(problems)} error{'' if len(problems) == 1 else 's'}: {where}"
    return name + _WITHHELD


def present_users(session: Session, emails: Sequence[str]) -> set[str]:
    """Which of these template-user emails exist in the database."""
    return set(session.execute(select(User.email).where(User.email.in_(list(emails)))).scalars())


def _database_url(admin: str, name: str) -> str:
    return make_url(admin).set(database=name).render_as_string(hide_password=False)


def list_templates(admin: str) -> list[str]:
    """The local ``eval_base_*`` databases, sorted by name (which sorts them by date)."""
    assert_eval_database(_database_url(admin, f"{TEMPLATE_PREFIX}probe"), connect=False)
    engine = make_engine(admin)
    try:
        with engine.connect() as conn:
            assert_not_cloud_sql(conn)
            rows = conn.execute(
                text(r"SELECT datname FROM pg_database WHERE datname LIKE 'eval\_base\_%' ORDER BY datname")
            )
            return [str(name) for (name,) in rows]
    finally:
        engine.dispose()


def resolve_template(admin: str, name: str | None) -> str:
    """The template a command works on: the one named, else the newest local one (announced).

    Raises:
        RefusedError: If the name is not a template's, or there is no template.
    """
    if name is not None:
        if not _TEMPLATE_NAME.fullmatch(name):
            raise RefusedError(f"refusing template {name!r}: a template is named eval_base_<id>")
        return name
    templates = list_templates(admin)
    if not templates:
        raise RefusedError("there is no eval_base_* database: run `librarian-eval db restore` first")
    print(f"Using template {templates[-1]} (the newest eval_base_* database).")
    return templates[-1]


def _template_url(admin: str, name: str | None) -> str:
    url = _database_url(admin, resolve_template(admin, name))
    assert_eval_database(url)
    return url


# --- db ---------------------------------------------------------------------------------------


def cmd_db_snapshot(args: argparse.Namespace) -> int:
    """Read prod's catalog: always the dry run's summary, then the copy when ``--yes``."""
    if not args.dry_run and not args.yes:
        raise RefusedError(
            "db snapshot reads prod: run it with --dry-run, or with --yes once the owner has approved this snapshot"
        )
    prod = require_env(os.environ, PROD_URL_ENV)
    if not args.dry_run:
        # Checked before prod is read: take_snapshot would only refuse after the dry run.
        today = snapshot_directory(args.snapshot_root, datetime.now(UTC).strftime("%Y%m%d"))
        if today.exists():
            raise RefusedError(f"today's snapshot already exists at {today}; move it aside to take another")
    take_snapshot(prod, args.snapshot_root, dry_run=True)
    if args.dry_run:
        return 0
    manifest = take_snapshot(prod, args.snapshot_root, dry_run=False)
    print(f"Snapshot {manifest.snapshot_id} written. Next: librarian-eval db restore")
    return 0


def _snapshot_dir(root: Path, snapshot_id: str | None) -> Path:
    if snapshot_id is not None:
        return Path(root) / snapshot_id
    complete = sorted(
        d for d in Path(root).glob("*") if re.fullmatch(r"[0-9]{8}", d.name) and (d / MANIFEST_FILE).is_file()
    )
    if not complete:
        raise RefusedError("no complete snapshot under the snapshot root: run `librarian-eval db snapshot` first")
    return complete[-1]


def cmd_db_restore(args: argparse.Namespace) -> int:
    """Build the template database from a snapshot (the newest unless one is named)."""
    directory = _snapshot_dir(args.snapshot_root, args.snapshot)
    template = restore_template(directory, admin_url())
    manifest = load_manifest_file(directory)
    print(f"Restored snapshot {manifest.snapshot_id} into {template} (Alembic head).")
    for table in manifest.tables:
        print(f"  {table:<32} {manifest.catalog_row_counts[table]:>10} rows")
    print("Next: librarian-eval readers copy --yes, then librarian-eval readers seed")
    return 0


def cmd_db_series(args: argparse.Namespace) -> int:
    """Show whether a template can serve a run about the order of series, and whether its links are right.

    Reads the local template's catalog only; calls no model. Exits 1 when a run would be refused, or when a
    volume of the list made by hand is not linked at its place (``series_data.check_lines``).
    """
    from agentic_librarian.evals import series_data

    admin = admin_url()
    template = resolve_template(admin, args.template)
    with eval_session(_template_url(admin, template)) as session:
        links, decided = series_data.template_counts(session)
        print(f"{template}: {links} books linked to a series, {decided} series whose order was decided")
        if not links or not decided:
            print("PROBLEM: no run about the order of series can start on this template; it needs a newer snapshot")
            return 1
        lines, ok = series_data.check_lines(series_data.read_held_books(session))
    for line in lines:
        print(line)
    return 0 if ok else 1


def cmd_db_clone(args: argparse.Namespace) -> int:
    """Copy the template under a new ``eval_`` name, for inspection or a hand-run check."""
    name = args.as_name
    if not _CLONE_NAME.fullmatch(name) or len(name) > _MAX_IDENTIFIER or name.startswith(TEMPLATE_PREFIX):
        raise RefusedError(
            f"refusing database name {name!r}: it must be eval_<[a-z0-9_]>, at most {_MAX_IDENTIFIER} characters,"
            f" and not start {TEMPLATE_PREFIX}"
        )
    admin = admin_url()
    template = resolve_template(admin, args.template)
    clone_database(admin, template, name)
    print(f"Created {name} from {template}. Drop it with `librarian-eval db drop {name}` when done.")
    return 0


def cmd_db_drop(args: argparse.Namespace) -> int:
    """Drop a local eval database: a run's (``eval_run_*``) or a ``db clone`` copy; never a template."""
    name = args.name
    if name.startswith(TEMPLATE_PREFIX):
        raise RefusedError(f"refusing to drop {name}: it is a template")
    if not _CLONE_NAME.fullmatch(name) or len(name) > _MAX_IDENTIFIER:
        raise RefusedError(f"refusing to drop {name}: only eval_<[a-z0-9_]> databases are dropped here")
    drop_eval_database(admin_url(), name)
    print(f"Dropped {name} (if it existed).")
    return 0


# --- readers ----------------------------------------------------------------------------------


def cmd_readers_seed(args: argparse.Namespace) -> int:
    """Seed every persona not yet in the template, on the template's recorded seed date."""
    from agentic_librarian.evals import readers

    personas = load_personas(args.personas_dir)
    reserved = sorted(set(personas) & set(REAL_READERS))
    if reserved:
        raise RefusedError(f"refusing: persona keys {', '.join(reserved)} belong to the real readers")
    url = _template_url(admin_url(), args.template)
    with eval_session(url) as session:
        recorded = readers.read_seeded_on(session)
        present = present_users(session, [template_email(key) for key in personas])
    seeded_on = recorded or date.today()
    print(f"Seeding on {seeded_on.isoformat()} ({'recorded in the template' if recorded else 'today'}).")
    failures = 0
    for key, persona in personas.items():
        if template_email(key) in present:
            print(f"{key}: already in the template, skipped")
            continue
        with eval_session(url) as session:
            try:
                report = readers.seed_template_reader(session, persona, seeded_on=seeded_on)
                session.commit()
            except Exception as error:
                session.rollback()
                failures += 1
                print(f"{key}: failed: {describe_error(error)}")
                continue
        print(f"{key}: {report.resolved} history books seeded, {len(report.unresolved)} not in the catalog")
        for title, author in report.unresolved:
            print(f"    not in the catalog: {title!r} by {author!r}")
        for title, author in report.ambiguous:
            print(f"    several works matched (the one with most tropes used): {title!r} by {author!r}")
    return 1 if failures else 0


HOLDOUT_TAG = "holdout"


def _holdout_readers(args: argparse.Namespace) -> list[str]:
    """The readers ``readers holdout`` works on: those named, else every reader of a hold-out case."""
    if args.readers:
        return list(dict.fromkeys(key.strip() for key in args.readers.split(",") if key.strip()))
    cases = load_cases(args.cases_dir, [*load_personas(args.personas_dir), *REAL_READERS])
    keys = sorted({case.reader for case in cases if case.holdout or HOLDOUT_TAG in case.tags})
    if not keys:
        raise RefusedError("no case is a hold-out case (holdout = true or tagged holdout); name readers with --readers")
    return keys


def cmd_readers_holdout(args: argparse.Namespace) -> int:
    """Make the hold-out variant of each reader in the template, each in its own transaction; counts only."""
    from agentic_librarian.evals import holdout

    keys = _holdout_readers(args)
    url = _template_url(admin_url(), args.template)
    failures = 0
    for key in keys:
        with eval_session(url) as session:
            try:
                report = holdout.make_holdout_reader(session, key)
                session.commit()
            except Exception as error:
                session.rollback()
                failures += 1
                print(f"{key}: failed: {describe_error(error)}")
                continue
        print(
            f"{key}: {report.held_out} works held out; {report.history_left} history rows left in the variant"
            f" ({report.history_removed} removed); {report.to_read_removed} To Read and {report.pitches_removed}"
            " pitch rows removed"
        )
        if report.held_out < holdout.HOLDOUT_COUNT:
            print(
                f"    fewer than {holdout.HOLDOUT_COUNT} works whose latest rating is {holdout.HOLDOUT_MIN_RATING} or more:"
                f" all {report.held_out} held out"
            )
    return 1 if failures else 0


def cmd_readers_preflight(args: argparse.Namespace) -> int:
    """Show what the Analyst's taste tools return for a made-up reader and its hold-out variant,
    the genres the Analyst may name, and how the picks checks of the reader's cases sort the
    reader's own books.

    Reads the local template only, on read-only sessions for the tools; calls no model. Exits 1
    when a result is one a comparison could not use (``preflight.taste_lines``,
    ``preflight.genre_list_lines``) or the hold-out variant is missing, after printing
    everything else.
    """
    from agentic_librarian.evals import preflight
    from agentic_librarian.evals.holdout import HOLDOUT_COMMAND, HOLDOUT_SUFFIX

    key = args.reader
    personas = load_personas(args.personas_dir)
    if key not in personas:
        # Before any database setting is read. It prints trope names, genres and titles.
        raise RefusedError(
            f"refusing {key.removesuffix(HOLDOUT_SUFFIX)!r}: readers preflight prints a reader's tropes, genres and"
            f" book titles, so it is for made-up readers only; name one of {', '.join(personas)}"
        )
    cases = load_cases(args.cases_dir, [*personas, *REAL_READERS])
    variant = key + HOLDOUT_SUFFIX
    url = _template_url(admin_url(), args.template)
    with eval_session(url) as session:
        users = preflight.template_user_ids(session, [key, variant])
    if key not in users:
        raise RefusedError(f"the template has no reader {key!r}: run `librarian-eval readers seed` first")

    checks = preflight.picks_checks(cases, key)
    wanted = tuple(dict.fromkeys(fragment for check in checks for fragment in check.wanted))
    ok = True
    for template_key in (key, variant):
        if template_key not in users:
            ok = False
            print(f"{template_key}:")
            print(f"  PROBLEM: {template_key} is not in the template; make it with `{HOLDOUT_COMMAND} --readers {key}`")
            continue
        results = preflight.taste_tool_results(url, users[template_key])
        lines, usable = preflight.taste_lines(template_key, *results, wanted=wanted)
        ok = ok and usable
        for line in lines:
            print(line)

    with eval_session(url) as session:
        books, level = preflight.read_shelf(session, users[key])
        approved = preflight.approved_trope_names(session)
        genres = preflight.analyst_genres(session)
    lines, usable = preflight.genre_list_lines(genres, wanted)
    ok = ok and usable
    for line in lines:
        print(line)
    if not checks:
        print(f"No case of {key} names a genre, trope or style to check: nothing to try on their {len(books)} books.")
    for check in checks:
        for line in preflight.shelf_lines(books, level=level, check=check, approved_tropes=approved):
            print(line)
    return 0 if ok else 1


def cmd_readers_copy(args: argparse.Namespace) -> int:
    """Copy whichever real reader is not yet in the template from prod, each in its own transaction."""
    if not args.yes:
        raise RefusedError("readers copy reads prod: pass --yes once the owner has approved this copy")
    from agentic_librarian.evals import readers

    prod = require_env(os.environ, PROD_URL_ENV)
    url = _template_url(admin_url(), args.template)
    with eval_session(url) as session:
        present = present_users(session, [template_email(key) for key in REAL_READERS])
    todo = []
    for key in REAL_READERS:
        if template_email(key) in present:
            print(f"{key}: already in the template, skipped")
        else:
            todo.append(key)
    emails = {key: readers.real_reader_email(key) for key in todo}
    failures = 0
    for key in todo:
        with prod_session(prod) as source, eval_session(url) as session:
            try:
                report = readers.copy_real_reader(
                    source, session, prod_email=emails[key], key=key, copied_on=date.today()
                )
                session.commit()
            except Exception as error:
                session.rollback()
                failures += 1
                print(f"{key}: failed: {describe_error(error)}")
                continue
        print(
            f"{key}: {report.history} history, {report.to_read} To Read, {report.suggestions} pitches,"
            f" {report.skipped_missing_work} skipped (not in the snapshot)"
        )
    return 1 if failures else 0
