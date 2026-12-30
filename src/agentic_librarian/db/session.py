import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from getpass import getpass

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# Load environment variables from .env file
load_dotenv()

# A share of the pool that the code running in this context holds while it has a session open (`ideas.finds`, GH
# #414), and whether this context holds it already: a session opened inside another takes no second share.
_pool_share: ContextVar[threading.Semaphore | None] = ContextVar("pool_share", default=None)
_holds_share: ContextVar[bool] = ContextVar("holds_share", default=False)


@contextmanager
def sessions_within(share: threading.Semaphore) -> Iterator[None]:
    """Let every session opened in this context (and in threads it starts) hold a place of ``share`` while open."""
    token = _pool_share.set(share)
    try:
        yield
    finally:
        _pool_share.reset(token)


@contextmanager
def pool_share_held() -> Iterator[None]:
    """Hold this context's share of the pool, if it has one, for the time of a session. Blocks while the share is
    taken: every session it is held for is short, and none is open while a source or a model is asked."""
    share = _pool_share.get()
    if share is None or _holds_share.get():
        yield
        return
    share.acquire()
    token = _holds_share.set(True)
    try:
        yield
    finally:
        _holds_share.reset(token)
        share.release()


def resolve_database_url(db_url: str | None = None) -> str:
    """DATABASE_URL-first resolution, shared by the app (DatabaseManager) and Alembic
    (alembic/env.py) so migrations always hit the same database the app would."""
    if db_url is None:
        db_url = os.getenv("DATABASE_URL") or None  # "" (blanked secret) falls through to component vars

    if db_url is None:
        # Check for individual environment variables
        user = os.getenv("POSTGRES_USER")
        password = os.getenv("POSTGRES_PASSWORD")

        # Prompt for missing credentials if in an interactive terminal
        if (not user or not password) and sys.stdin.isatty():
            print("\nMissing database credentials.")
            if not user:
                user = input("Enter Postgres username: ")
            if not password:
                password = getpass("Enter Postgres password: ")

        # Error if still missing and not interactive
        if not user or not password:
            raise ValueError(
                "Database credentials not found. Please set DATABASE_URL, or "
                "POSTGRES_USER and POSTGRES_PASSWORD, in your environment or .env file."
            )

        host = os.getenv("POSTGRES_HOST", "localhost")
        port = os.getenv("POSTGRES_PORT", "5432")
        db_name = os.getenv("POSTGRES_DB", "agentic_librarian")
        db_url = f"postgresql://{user}:{password}@{host}:{port}/{db_name}"
    return db_url


class DatabaseManager:
    """Manages SQLAlchemy engine and session lifecycle."""

    def __init__(self, db_url: str = None):
        self._db_url = db_url
        self._engine = None
        self._SessionFactory = None

    def _initialize(self):
        """Lazy initialization of engine and session factory."""
        if self._engine is not None:
            return

        db_url = resolve_database_url(self._db_url)

        # Prepare connect_args for SSL and other driver-specific options
        connect_args = {}
        ssl_mode = os.getenv("DB_SSL_MODE")
        if ssl_mode:
            connect_args["sslmode"] = ssl_mode

        pool_kwargs = {}
        if not db_url.startswith("sqlite"):
            # GH #102: pre_ping heals stale connections after Cloud SQL restarts/idle;
            # recycle beats server-side idle kills. 5+2 per engine × max-instances=2 = 14
            # vs db-f1-micro's ~25. Safe since #94 (no scout/LLM/Thunder calls in sessions)
            # and #123 (embeds warmed into the LRU before write sessions; search tools warm
            # before reading) — two residuals remain: a warm-FAILURE degrades to in-session
            # embeds via _safe_standardize (bounded: enrich queue is 4-concurrent; PR-D's
            # requeue sweep is the recovery), and /analysis embeds ~24 radar anchor texts
            # inside its session once per process (first call only, then module-cached).
            # sqlite (tests) uses its own pool class that rejects QueuePool kwargs.
            pool_kwargs = {"pool_pre_ping": True, "pool_recycle": 1800, "pool_size": 5, "max_overflow": 2}
        self._engine = create_engine(db_url, connect_args=connect_args, **pool_kwargs)
        self._SessionFactory = sessionmaker(bind=self._engine)

    @property
    def engine(self):
        self._initialize()
        return self._engine

    @contextmanager
    def get_session(self) -> Session:
        """Context manager for database sessions."""
        self._initialize()
        with pool_share_held():
            session = self._SessionFactory()
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()
