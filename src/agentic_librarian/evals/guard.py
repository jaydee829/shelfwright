"""Refuse to run eval tooling against anything but a local, throwaway eval database."""

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

EVAL_DB_PREFIX = "eval_"
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "db"})


# libpq lets these override the URL's host or database, so a URL that passes the
# host/name checks could still connect elsewhere; a local eval URL never needs them.
_REDIRECTING_PARAMS = ("host", "hostaddr", "service", "dbname")


class NotAnEvalDatabaseError(RuntimeError):
    """Raised when a database URL is not a local database named ``eval_...``."""


def assert_eval_database(url: str, *, connect: bool = True) -> None:
    """Raise unless ``url`` is a local database whose name starts with ``eval_``.

    The URL is checked first; with ``connect=True`` the server is then asked which
    database the connection actually landed on, so a redirecting URL cannot slip past.
    Error messages never include the URL's password.

    Args:
        url: SQLAlchemy database URL.
        connect: Also verify ``current_database()`` over a real connection.

    Raises:
        NotAnEvalDatabaseError: If any check fails.
    """
    if not url or not url.strip():
        raise NotAnEvalDatabaseError("refusing: empty database URL")
    try:
        parsed = make_url(url)
    except Exception as exc:
        raise NotAnEvalDatabaseError("refusing: database URL could not be parsed") from exc

    for param in _REDIRECTING_PARAMS:
        if param in parsed.query:
            raise NotAnEvalDatabaseError(f"refusing: URL query parameter {param!r} can redirect the connection")
    host = parsed.host
    if not host:
        raise NotAnEvalDatabaseError("refusing: URL names no host (not a local TCP host)")
    if host not in LOCAL_HOSTS:
        raise NotAnEvalDatabaseError(f"refusing: host {host!r} is not a local host")
    name = parsed.database or ""
    if not name.startswith(EVAL_DB_PREFIX):
        raise NotAnEvalDatabaseError(f"refusing: database name {name!r} does not start with {EVAL_DB_PREFIX!r}")

    if not connect:
        return
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            connected = connection.execute(text("SELECT current_database()")).scalar_one()
    finally:
        engine.dispose()
    if not str(connected).startswith(EVAL_DB_PREFIX):
        raise NotAnEvalDatabaseError(
            f"refusing: connected database {connected!r} does not start with {EVAL_DB_PREFIX!r}"
        )
