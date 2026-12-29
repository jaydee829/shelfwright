import os

import pytest
import requests
from dotenv import load_dotenv
from sqlalchemy import create_engine, text

load_dotenv()

# ADR-058: the startup migration guard is opt-in for tests. Any test that runs the app
# lifespan (TestClient used as a context manager) would otherwise probe a real DB.
# The guard's own unit tests monkeypatch MIGRATION_GUARD back on explicitly.
os.environ.setdefault("MIGRATION_GUARD", "off")


def _server_components():
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return user, password, host, port


def _test_db_name():
    """Dedicated test database, isolated from the application database (ADR-034)."""
    return os.getenv("TEST_POSTGRES_DB") or f"{os.getenv('POSTGRES_DB', 'agentic_librarian')}_test"


def _server_url(db_name="postgres"):
    user, password, host, port = _server_components()
    return f"postgresql://{user}:{password}@{host}:{port}/{db_name}"


def _test_db_url():
    override = os.getenv("TEST_DATABASE_URL")
    if override:
        return override
    return _server_url(_test_db_name())


def is_db_reachable():
    """Check whether the Postgres *server* is reachable (not a specific database)."""
    if os.getenv("SKIP_DB_TESTS"):
        return False
    try:
        engine = create_engine(_server_url())
        with engine.connect():
            return True
    except Exception:
        return False


@pytest.fixture(scope="session")
def db_url():
    """URL of the dedicated test database (never the application database)."""
    return _test_db_url()


@pytest.fixture(scope="session", autouse=True)
def _create_test_database():
    """Create the dedicated test database, extension, and schema once per session (ADR-034)."""
    if not is_db_reachable():
        yield
        return

    # 1. Create the test database if it does not exist (CREATE DATABASE needs autocommit).
    db_name = _test_db_name()
    server_engine = create_engine(_server_url(), isolation_level="AUTOCOMMIT")
    with server_engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": db_name}).scalar()
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    server_engine.dispose()

    # 2. Build the schema via Alembic (Lift 1, ADR-048): every CI run proves the
    #    migrations construct a correct schema from scratch. (CREATE EXTENSION also
    #    lives in the baseline migration; doing it here too is harmless and keeps
    #    this fixture self-sufficient.)
    from alembic.config import Config

    from alembic import command

    engine = create_engine(_test_db_url())
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    engine.dispose()

    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", _test_db_url())
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean_db_tables(request):
    """Truncate all tables before each db_integration test for deterministic isolation (ADR-034)."""
    if "db_integration" not in request.keywords or not is_db_reachable():
        yield
        return

    from agentic_librarian.db.legacy_styles import ARCHIVE_SCHEMA, LEGACY_STYLE_TABLES
    from agentic_librarian.db.models import Base

    sorted_tables = Base.metadata.sorted_tables
    if not sorted_tables:
        yield
        return

    engine = create_engine(_test_db_url())
    tables = ", ".join(f'"{t.name}"' for t in sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        # The archived legacy style tables (7178d520873c, ADR-087) have no model, so the
        # metadata above does not list them; tests that write archived rows must not leak them.
        archived = [
            f"{ARCHIVE_SCHEMA}.{t}"
            for t in LEGACY_STYLE_TABLES
            if conn.execute(text("SELECT to_regclass(:t)"), {"t": f"{ARCHIVE_SCHEMA}.{t}"}).scalar() is not None
        ]
        if archived:
            conn.execute(text(f"TRUNCATE {', '.join(archived)} CASCADE"))
        # Reseed the default user (Migration 0002 inserts it; TRUNCATE removed it).
        from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID

        conn.execute(
            text(
                "INSERT INTO users (id, email, display_name, created_at) "
                "VALUES (:id, :email, 'Justin', timezone('utc', now()))"
            ),
            {"id": str(DEFAULT_USER_ID), "email": DEFAULT_USER_EMAIL},
        )
        # Reseed the style vocabulary (migration a7b8c9d0e1f2 inserts it; TRUNCATE removed
        # it). The migration's own insert is reused so a test database holds what that
        # migration leaves. A LATER migration that changes style_fields or style_vocabulary
        # must be added here too, or tests run against a vocabulary that is not head's.
        style_tags_migration().insert_seed(conn)
        # d0e1f2a3b4c5: four performance_type tags and Dual Narration's definition.
        performance_type_migration().apply_seed(conn)
    engine.dispose()
    yield


_MIGRATION_MODULES: dict[str, object] = {}


def _migration_module(file_name: str):
    """A migration module by file name (alembic/versions is not a package, so by path)."""
    if file_name not in _MIGRATION_MODULES:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / file_name
        spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MIGRATION_MODULES[file_name] = module
    return _MIGRATION_MODULES[file_name]


def style_tags_migration():
    """The style-tags migration module (a7b8c9d0e1f2)."""
    return _migration_module("a7b8c9d0e1f2_style_tags.py")


def performance_type_migration():
    """The performance_type tags migration module (d0e1f2a3b4c5)."""
    return _migration_module("d0e1f2a3b4c5_performance_type_tags.py")


def pytest_configure(config):
    config.addinivalue_line("markers", "db_integration: mark test as requiring a live database (e.g. Docker)")


@pytest.fixture(autouse=True)
def _default_user_context():
    """Every test runs as the default user (Lift 1, ADR-048) — mirroring the CLI/dev
    entrypoints. Isolation tests use as_user(other); fail-closed tests set None."""
    from agentic_librarian.core.user_context import DEFAULT_USER_ID, current_user_id

    token = current_user_id.set(DEFAULT_USER_ID)
    yield
    current_user_id.reset(token)


@pytest.fixture(autouse=True)
def _no_real_email(monkeypatch):
    """GH #165: no test may ever reach a real SMTP server, whatever SMTP_* happens to be in
    the developer's environment or .env. Tests that exercise sending install their own fake
    over this."""
    from agentic_librarian.access import mailer

    def _refuse(*args, **kwargs):
        raise AssertionError("tests must never open a real SMTP connection")

    monkeypatch.setattr(mailer, "_smtp_factory", _refuse)
    # The post-failure mail pause is process-global state; one test's simulated SMTP
    # failure must not silently switch mail off for the next test.
    mailer.reset_breaker()
    yield
    mailer.reset_breaker()


@pytest.fixture(autouse=True)
def _no_real_catalog_lookups(request, monkeypatch):
    """GH #201: the Open Library scout and every ISBN lookup reach the network through one seam,
    `APIScout._send`. Outside `live` / `api_dependent` tests it fails like a refused connection,
    so neither ever calls a real source. Not covered: the Hardcover and Google Books SEARCHES
    (`_make_request`), as before. A refused call reads as "source unavailable", so a test that
    leans on the network by accident passes quietly rather than failing.

    Scouts built during the test get a fresh Open Library gate (process-global state): un-paced
    for unit tests, paced as in production for live ones. A scout built at import time
    (`orchestration.definitions.defs`) keeps the module's own gate."""
    from agentic_librarian.scouts import open_library
    from agentic_librarian.scouts.metadata_scout import APIScout

    if request.node.get_closest_marker("live") or request.node.get_closest_marker("api_dependent"):
        monkeypatch.setattr(open_library, "_GATE", open_library._Gate())  # identity and pace from the env
        return
    unidentified = open_library.identity({})
    monkeypatch.setattr(open_library, "_GATE", open_library._Gate(who=unidentified, min_interval=0.0))

    def _refuse(self, method, url, **kwargs):
        raise requests.ConnectionError(f"tests must not reach {url}")

    monkeypatch.setattr(APIScout, "_send", _refuse)


@pytest.fixture(autouse=True)
def _no_style_tags_prime_at_startup(monkeypatch):
    """GH #220: the app lifespan starts loading the approved style tags in a background thread.
    A test driving the lifespan would otherwise query whatever database DATABASE_URL (or .env)
    names, and leave a thread filling the process cache after the test ends. Tests of the
    start-up wiring install their own recorder over this."""
    from agentic_librarian.agents import style_tags

    monkeypatch.setattr(style_tags, "prime", lambda *args, **kwargs: None)


@pytest.fixture(autouse=True)
def _reader_profile_switch_off_by_default(monkeypatch):
    """GH #258: every test builds the chat agents with `CHAT_READER_PROFILE` unset, as
    production does, whatever the developer's environment or .env holds. Tests of the switch
    set it themselves. The same for `CHAT_GENRE_SEARCH` (GH #334), `CHAT_AGENT_BRIEF` (GH #182),
    `CHAT_SERIES_ORDER` (GH #300), `CHAT_IDEAS` (GH #347), `CHAT_CYCLE_CRITIC` and `CHAT_FINDING_SCOUTS` (GH #360)."""
    monkeypatch.delenv("CHAT_READER_PROFILE", raising=False)
    monkeypatch.delenv("CHAT_GENRE_SEARCH", raising=False)
    monkeypatch.delenv("CHAT_AGENT_BRIEF", raising=False)
    monkeypatch.delenv("CHAT_SERIES_ORDER", raising=False)
    monkeypatch.delenv("CHAT_IDEAS", raising=False)
    monkeypatch.delenv("CHAT_CYCLE_CRITIC", raising=False)
    monkeypatch.delenv("CHAT_FINDING_SCOUTS", raising=False)


@pytest.fixture(autouse=True)
def _no_cloud_tasks_queue_by_default(monkeypatch):
    """GH #304: a logged read or a Start reading that creates an edition queues its fill, so
    most write-path tests now reach `enqueue_edition_completion`. With no queue configured
    that is a logged no-op; make it so whatever CLOUD_TASKS_QUEUE the developer's environment
    or .env holds. Tests of the enqueue itself set the variable again.

    The eval harness replaces that enqueue for a run (`evals.suite.recording_enrichment`) and,
    by design, leaves the replacement in place while a case is still in flight. Its tests of
    that put back only the seams they know of, so this one is put back here after every test:
    a recorder left behind would answer "queued" for every later test in the process."""
    from agentic_librarian.enrichment import edition_fill

    monkeypatch.delenv("CLOUD_TASKS_QUEUE", raising=False)
    monkeypatch.setattr(edition_fill, "enqueue_edition_completion", edition_fill.enqueue_edition_completion)


def pytest_collection_modifyitems(config, items):
    if is_db_reachable():
        return

    skip_db = pytest.mark.skip(reason="Database not reachable or SKIP_DB_TESTS set")
    for item in items:
        if "db_integration" in item.keywords:
            item.add_marker(skip_db)
