"""Template readers in the eval template, and a fresh copy of one for every case.

Seeding resolves a persona's books against the catalog already in the template and never
creates catalog rows or reaches the network: a book the snapshot lacks is reported, and too
many of them fail the seed. Each case then runs as its own copy of a template reader, so
pitches, saves and history writes in one case never reach another.

Dates: a persona's history is stored as days before ``seeded_on``, which is recorded in
``eval_manifest``. A run computes ``shift_days = today - seeded_on`` and every copied date
and timestamp moves forward by that much, so "finished 800 days ago" stays 800 days ago.
Timestamps move by calendar days (``make_interval(days => n)``), which equals n * 24 hours
on a server in UTC, as the local eval Postgres is.

Every entry point first checks that the session is connected to a local ``eval_`` database.

The two consenting real readers (``reader_a``, ``reader_b``) are copied from prod by
``copy_real_reader``. The repo is public, so nothing that names them or their books may
reach code, output or exceptions: their prod emails come from the environment at run time,
free-text notes are never read from prod, and only counts are reported.
"""

import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from typing import Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    bindparam,
    case,
    cast,
    func,
    literal_column,
    null,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import INTERVAL, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import StatementError
from sqlalchemy.orm import Session
from sqlalchemy.sql import Insert, Select

from agentic_librarian.db.models import (
    Edition,
    ReadingHistory,
    Suggestions,
    ToRead,
    User,
    Work,
    WorkTrope,
)

# The app's own rule for "is this book already in the catalog".
from agentic_librarian.enrichment import two_phase
from agentic_librarian.evals.constants import REAL_READERS
from agentic_librarian.evals.errors import EvalInputError
from agentic_librarian.evals.guard import EVAL_DB_PREFIX, NotAnEvalDatabaseError, assert_not_cloud_sql
from agentic_librarian.evals.personas import BookRef, HistoryEntry, Persona, template_email
from agentic_librarian.evals.snapshot import READ_ONLY_TRANSACTION

logger = logging.getLogger(__name__)

UNRESOLVED_LIMIT = 0.05
AUTHOR_ROLE = "Author"
TEMPLATE_EMAIL_PREFIX = "eval-template+"
SEEDED_ON_KEY = "seeded_on"

# Every Date/DateTime column of the copied tables (pinned by a unit test against the models,
# so a new date column fails that test until someone decides whether a clone moves it).
SHIFTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "reading_history": ("date_started", "date_completed", "rating_skipped_at"),
    "suggestions": ("suggested_at", "verdict_at"),
    "to_read": ("started_at", "resolved_at", "created_at", "updated_at"),
}

# Parents first: to_read.suggestion_id must point at a suggestion the clone already has.
_CLONED_MODELS = (ReadingHistory, Suggestions, ToRead)

_LABEL = re.compile(r"[a-z0-9_-]{1,100}")

# eval_manifest is created by snapshot.restore_template, not by the app's migrations.
_MANIFEST = Table(
    "eval_manifest",
    MetaData(),
    Column("key", Text, primary_key=True),
    Column("value", JSONB, nullable=False),
)


class UnresolvedHistoryError(RuntimeError):
    """Raised when a persona's books cannot be found in the template's catalog.

    Attributes:
        unresolved: Every ``(title, author)`` that did not resolve.
    """

    def __init__(self, persona: str, unresolved: list[tuple[str, str]], reason: str) -> None:
        self.unresolved = unresolved
        listed = "; ".join(f"{title!r} by {author!r}" for title, author in unresolved)
        super().__init__(f"persona {persona!r}: {reason}; nothing was written. Unresolved: {listed}")


@dataclass(frozen=True)
class ResolvedBook:
    """Where a (title, author) landed in the catalog.

    Attributes:
        work_id: The chosen work.
        edition_id: The edition a read is logged against, or None if the work has none
            (or none was asked for).
        candidates: How many works matched. Above one: the one with the most tropes among
            those spelled as asked won, or among all of them when none is (`resolve_book`).
    """

    work_id: UUID
    edition_id: UUID | None
    candidates: int


@dataclass(frozen=True)
class SeedReport:
    """What seeding one persona did.

    Attributes:
        user_id: The template user's id.
        resolved: History entries written.
        unresolved: History ``(title, author)`` pairs not found, and so not written.
        ambiguous: Books that matched several works (see `ResolvedBook.candidates` for which was used).
    """

    user_id: UUID
    resolved: int
    unresolved: list[tuple[str, str]]
    ambiguous: list[tuple[str, str]] = field(default_factory=list)


def _check_eval_session(session: Session) -> None:
    name = session.execute(text("SELECT current_database()")).scalar_one()
    if not str(name).startswith(EVAL_DB_PREFIX):
        raise NotAnEvalDatabaseError(f"refusing: connected database {name!r} does not start with {EVAL_DB_PREFIX!r}")
    assert_not_cloud_sql(session.connection())


def work_rank_statement(work_ids: list[UUID]) -> Select[Any]:
    """The given works, best first: more trope links wins; the id breaks a tie.

    Args:
        work_ids: The works a (title, author) names (`two_phase.find_work_matches`).

    Returns:
        A select of ``(work_id, trope_count)``.
    """
    trope_count = func.count(WorkTrope.trope_id.distinct())
    return (
        select(Work.id, trope_count)
        .outerjoin(WorkTrope, WorkTrope.work_id == Work.id)
        .where(Work.id.in_(work_ids))
        .group_by(Work.id)
        .order_by(trope_count.desc(), Work.id)
    )


def edition_statement(work_id: UUID, fmt: str) -> Select[Any]:
    """The edition a read of ``work_id`` in ``fmt`` is logged against: that format's, else any.

    Args:
        work_id: The work.
        fmt: A canonical format.

    Returns:
        A select of edition ids, best first.
    """
    return (
        select(Edition.id)
        .where(Edition.work_id == work_id)
        .order_by(case((Edition.format == fmt, 0), else_=1), Edition.id)
        .limit(1)
    )


def resolve_book(session: Session, title: str, author: str, fmt: str | None = None) -> ResolvedBook | None:
    """Find a book in the catalog without writing anything.

    Args:
        session: A session on an eval database.
        title: The title as written in the persona.
        author: The author as written in the persona.
        fmt: The format of the read, when an edition is needed.

    Returns:
        The resolution, or None when no work matches.
    """
    # The works the app itself takes for this book (GH #285), where the name is credited as
    # Author. Before, case and whitespace only: a persona's "Fourth Wing" did not find a
    # catalog work stored as "Fourth Wing (The Empyrean, #1)".
    matches = two_phase.find_work_matches(session, title, author, role=AUTHOR_ROLE)
    if not matches:
        return None
    # A re-seed must not move a reader's history: a book the old rule already found resolves
    # to the same work as before. Works spelled as asked are exactly the old rule's matches,
    # so they are ranked among themselves, as they were; a work found only by the wider rule
    # (a labelled duplicate, perhaps with more tropes) is used only when there is none.
    as_asked = [match.work_id for match in matches if match.spelled_as_asked]
    # GH #373: with none spelled as asked, a work found by its stored title goes before one found only through an
    # alternative title, as in the lookup's own order; more tropes do not reverse that.
    by_stored = [match.work_id for match in matches if not match.by_alternative]
    rows = session.execute(work_rank_statement(as_asked or by_stored or [match.work_id for match in matches])).all()
    work_id = rows[0][0]
    edition_id = session.execute(edition_statement(work_id, fmt)).scalar() if fmt is not None else None
    return ResolvedBook(work_id=work_id, edition_id=edition_id, candidates=len(matches))


def read_seeded_on(session: Session) -> date | None:
    """The date the template's personas were seeded on, or None before any seeding.

    Args:
        session: A session on an eval database.

    Returns:
        The ``seeded_on`` date recorded in ``eval_manifest``.
    """
    value = session.execute(select(_MANIFEST.c.value).where(_MANIFEST.c.key == SEEDED_ON_KEY)).scalar()
    return date.fromisoformat(value) if value is not None else None


def _user_exists(session: Session, email: str) -> bool:
    return session.execute(select(User.id).where(User.email == email)).first() is not None


def seeded_on_statement(seeded_on: date) -> Insert:
    """Record the seed date; an existing value is left alone (the caller compares first)."""
    return (
        pg_insert(_MANIFEST)
        .values(key=SEEDED_ON_KEY, value=seeded_on.isoformat())
        .on_conflict_do_nothing(index_elements=["key"])
    )


def seed_template_reader(session: Session, persona: Persona, *, seeded_on: date) -> SeedReport:
    """Create a persona's template user and its history, To Read list and dismissals.

    Every book is resolved before anything is written. Seeding fails, writing nothing, when
    more than ``UNRESOLVED_LIMIT`` of the history is unresolved or any To Read or dismissed
    book is (each of those is usually there for a case to test). Flushes but does not commit.

    Args:
        session: A session on the template database.
        persona: The persona to seed.
        seeded_on: The date ``days_ago`` counts back from; recorded in ``eval_manifest``.

    Returns:
        The template user's id and what was resolved.

    Raises:
        UnresolvedHistoryError: If too many books are missing from the catalog.
        ValueError: If the persona is already seeded, the template was seeded on another
            date, or two entries land on the same edition and day.
        NotAnEvalDatabaseError: If the session is not on a local eval database.
    """
    _check_eval_session(session)
    email = template_email(persona.key)

    reads: list[tuple[HistoryEntry, ResolvedBook]] = []
    unresolved: list[tuple[str, str]] = []
    ambiguous: list[tuple[str, str]] = []
    for entry in persona.history:
        book = resolve_book(session, entry.title, entry.author, entry.format)
        # A read needs an edition, and seeding never creates one.
        if book is None or book.edition_id is None:
            unresolved.append((entry.title, entry.author))
            continue
        reads.append((entry, book))
        if book.candidates > 1:
            ambiguous.append((entry.title, entry.author))

    listed: dict[str, list[tuple[BookRef, ResolvedBook]]] = {"to_read": [], "dismissed": []}
    unresolved_listed: list[tuple[str, str]] = []
    for kind, refs in (("to_read", persona.to_read), ("dismissed", persona.dismissed)):
        for ref in refs:
            book = resolve_book(session, ref.title, ref.author)
            if book is None:
                unresolved_listed.append((ref.title, ref.author))
                continue
            listed[kind].append((ref, book))
            if book.candidates > 1:
                ambiguous.append((ref.title, ref.author))

    too_many = bool(persona.history) and Fraction(len(unresolved), len(persona.history)) > Fraction(
        str(UNRESOLVED_LIMIT)
    )
    if too_many or unresolved_listed:
        reason = (
            f"{len(unresolved)} of {len(persona.history)} history books are not in the catalog "
            f"(limit {UNRESOLVED_LIMIT:.0%})"
            if too_many
            else "every To Read and dismissed book must be in the catalog"
        )
        raise UnresolvedHistoryError(persona.key, unresolved + unresolved_listed, reason)

    # uq_reading_history_user_edition_date: two spellings of one book on one day would
    # violate it mid-flush; refuse here, before anything is written.
    same_day: dict[tuple[UUID | None, date], HistoryEntry] = {}
    for entry, book in reads:
        completed = seeded_on - timedelta(days=entry.days_ago)
        previous = same_day.setdefault((book.edition_id, completed), entry)
        if previous is not entry:
            raise EvalInputError(
                f"persona {persona.key!r}: {previous.title!r} and {entry.title!r} resolve to the same edition "
                f"on the same day ({completed.isoformat()})"
            )

    if _user_exists(session, email):
        raise EvalInputError(f"persona {persona.key!r} is already seeded in this template")
    recorded = read_seeded_on(session)
    if recorded is not None and recorded != seeded_on:
        raise EvalInputError(
            f"this template was seeded on {recorded.isoformat()}; every persona in it must use that date, "
            f"not {seeded_on.isoformat()}"
        )

    user = User(id=uuid4(), email=email, display_name=f"Eval persona {persona.key}")
    session.add(user)
    # The user must exist before rows that reference it; there is no relationship to order them.
    session.flush()

    for entry, book in reads:
        session.add(
            ReadingHistory(
                id=uuid4(),
                edition_id=book.edition_id,
                user_id=user.id,
                date_completed=seeded_on - timedelta(days=entry.days_ago),
                user_rating=entry.rating,
            )
        )
    seeded_at = datetime.combine(seeded_on, time(), tzinfo=UTC)
    for _ref, book in listed["to_read"]:
        session.add(
            ToRead(
                id=uuid4(),
                user_id=user.id,
                work_id=book.work_id,
                source="reader",
                state="saved",
                created_at=seeded_at,
                updated_at=seeded_at,
            )
        )
    for _ref, book in listed["dismissed"]:
        session.add(
            Suggestions(
                id=uuid4(),
                user_id=user.id,
                work_id=book.work_id,
                status="Dismissed",
                suggested_at=seeded_at,
                verdict_at=seeded_at,
            )
        )
    session.execute(seeded_on_statement(seeded_on))
    session.flush()

    if unresolved:
        logger.warning("persona %s: %d history books not in the catalog were skipped", persona.key, len(unresolved))
    return SeedReport(user_id=user.id, resolved=len(reads), unresolved=unresolved, ambiguous=ambiguous)


def clone_email(label: str) -> str:
    """A unique email for one case's copy of a reader.

    Args:
        label: The case's label, ``[a-z0-9_-]``.

    Returns:
        ``eval-case+<label>-<uuid4 hex>@example.invalid``.
    """
    if not _LABEL.fullmatch(label):
        raise EvalInputError(f"label must match {_LABEL.pattern}; got {label!r}")
    return f"eval-case+{label}-{uuid4().hex}@example.invalid"


def _derived_id(old_id: Any, new_user: Any) -> Any:
    # Derived rather than random so to_read.suggestion_id can be mapped to the clone's copy
    # of the same pitch in a separate statement; unique per (old row, new user).
    return cast(func.md5(cast(old_id, String) + cast(new_user, String)), PG_UUID(as_uuid=True))


def clone_statements(template_user_id: UUID, new_user_id: UUID) -> tuple[tuple[str, Insert], ...]:
    """The INSERT ... SELECT statements that copy a reader's rows to a new user.

    Every column is copied; ids are new, ``user_id`` is the new user, and every column in
    ``SHIFTED_COLUMNS`` moves forward by the ``shift_days`` bind parameter, but never past the
    ``now`` (timestamps) or ``today`` (dates) bind parameters: a real reader's row copied at a
    later hour of its day would otherwise land in the future on a later run. NULL stays NULL.

    Args:
        template_user_id: The reader being copied.
        new_user_id: The copy's user id (the user row must already exist).

    Returns:
        ``(table name, statement)`` pairs, in the order they must run.
    """
    shift = bindparam("shift_days", type_=Integer)
    now = bindparam("now", type_=DateTime(timezone=True))
    today = bindparam("today", type_=Date)
    new_user = bindparam("new_user_id", new_user_id, type_=PG_UUID(as_uuid=True))
    template_user = bindparam("template_user_id", template_user_id, type_=PG_UUID(as_uuid=True))
    # make_interval(years, months, weeks, days): calendar days, as the module docstring says.
    zero = literal_column("0")
    statements = []
    for model in _CLONED_MODELS:
        table = model.__table__
        shifted = SHIFTED_COLUMNS[table.name]
        expressions = []
        for column in table.columns:
            if column.name == "id":
                value = _derived_id(column, new_user)
            elif column.name == "user_id":
                value = new_user
            elif column.name == "suggestion_id":
                value = case((column.is_(None), null()), else_=_derived_id(column, new_user))
            elif column.name in shifted and isinstance(column.type, DateTime):
                moved = column + func.make_interval(zero, zero, zero, shift, type_=INTERVAL)
                value = case((column.is_(None), null()), else_=func.least(moved, now))
            elif column.name in shifted:
                value = case((column.is_(None), null()), else_=func.least(column + shift, today))
            else:
                value = column
            expressions.append(value.label(column.name))
        query = select(*expressions).where(table.c.user_id == template_user)
        statements.append((table.name, table.insert().from_select([c.name for c in table.columns], query)))
    return tuple(statements)


def clone_reader(
    session: Session, template_user_id: UUID, *, shift_days: int, label: str, now: datetime | None = None
) -> UUID:
    """Copy a template reader into a new user for one case.

    The copy gets the template's reading history, To Read list and pitches, with every date
    and timestamp moved forward by ``shift_days`` and clamped to ``now`` (``clone_statements``).
    Flushes but does not commit.

    Args:
        session: A session on a run database.
        template_user_id: The template user to copy.
        shift_days: Days to move every date forward (``today - seeded_on``).
        label: Names the copy in its email, e.g. the case id.
        now: The run's clock, no shifted value may pass it; defaults to the current UTC time.

    Returns:
        The copy's user id.

    Raises:
        ValueError: If ``shift_days`` is negative, the label is malformed, or the user is
            not a template reader.
        NotAnEvalDatabaseError: If the session is not on a local eval database.
    """
    if shift_days < 0:
        raise EvalInputError(f"shift_days must be zero or more; got {shift_days}")
    email = clone_email(label)
    _check_eval_session(session)
    template = session.execute(select(User.email, User.display_name).where(User.id == template_user_id)).first()
    if template is None:
        raise EvalInputError(f"no user with id {template_user_id}")
    if not template.email.startswith(TEMPLATE_EMAIL_PREFIX):
        raise EvalInputError(f"user {template_user_id} is not a template reader")

    new_id = uuid4()
    session.add(User(id=new_id, email=email, display_name=template.display_name))
    session.flush()
    now = now or datetime.now(UTC)
    for _table, statement in clone_statements(template_user_id, new_id):
        session.execute(statement, {"shift_days": shift_days, "now": now, "today": now.date()})
    return new_id


EVAL_READER_A_EMAIL = "EVAL_READER_A_EMAIL"
EVAL_READER_B_EMAIL = "EVAL_READER_B_EMAIL"
RealReaderKey = Literal["reader_a", "reader_b"]
READER_EMAIL_ENV: dict[str, str] = dict(zip(REAL_READERS, (EVAL_READER_A_EMAIL, EVAL_READER_B_EMAIL), strict=True))

# What is read from prod, by name (CLAUDE.md rule 11: never entity-load a prod row). Left
# out on purpose: ids and user_id (the copy gets new ones), the free text user_notes and
# context, and conversation_id/turn_id, which point at prod conversations the template
# does not have; and rating_skipped_at, which only the rating screen reads (GH #334).
_PROD_COLUMNS: dict[type, tuple[Any, ...]] = {
    ReadingHistory: (
        ReadingHistory.edition_id,
        ReadingHistory.date_started,
        ReadingHistory.date_completed,
        ReadingHistory.user_rating,
    ),
    Suggestions: (
        Suggestions.id,
        Suggestions.work_id,
        Suggestions.suggested_at,
        Suggestions.justification,
        Suggestions.status,
        Suggestions.because_tropes,
        Suggestions.because_title,
        Suggestions.verdict_at,
        Suggestions.turn_position,
    ),
    ToRead: (
        ToRead.work_id,
        ToRead.source,
        ToRead.state,
        ToRead.suggestion_id,
        ToRead.format,
        ToRead.started_at,
        ToRead.resolved_at,
        ToRead.created_at,
        ToRead.updated_at,
    ),
}


@dataclass(frozen=True)
class CopyReport:
    """What copying one real reader did: counts only, so it is safe to print.

    Attributes:
        key: ``reader_a`` or ``reader_b``.
        history: Reading-history rows copied.
        to_read: To Read rows copied.
        suggestions: Pitches (including dismissals) copied.
        skipped_missing_work: Rows not copied because their book was added to prod after
            the snapshot.
    """

    key: str
    history: int
    to_read: int
    suggestions: int
    skipped_missing_work: int


class UnknownReaderError(LookupError):
    """Raised when no prod user has the email given for a real reader."""


class RealReaderCopyError(RuntimeError):
    """Raised in place of a database error, whose message would carry the reader's data."""


def real_reader_email(key: str, environ: Mapping[str, str] | None = None) -> str:
    """The prod email of a consenting reader, from its environment variable.

    Args:
        key: ``reader_a`` or ``reader_b``.
        environ: Where to look; defaults to ``os.environ``.

    Returns:
        The address, stripped of surrounding whitespace.

    Raises:
        ValueError: If the key is unknown or its variable is unset or blank (the message
            names the variable, never a value).
    """
    variable = READER_EMAIL_ENV.get(key)
    if variable is None:
        raise EvalInputError(f"unknown eval reader {key!r}; expected one of {sorted(READER_EMAIL_ENV)}")
    value = (os.environ if environ is None else environ).get(variable, "").strip()
    if not value:
        raise EvalInputError(f"{variable} is not set; it must hold the prod email of eval reader {key}")
    return value


def prod_user_statement(email: str) -> Select[Any]:
    """The prod user id for an email (stored lower-cased)."""
    return select(User.id).where(User.email == email.strip().lower())


def prod_reader_statements(user_id: UUID) -> dict[str, Select[Any]]:
    """The column-explicit selects of one prod reader's rows, keyed by table, in read order.

    Args:
        user_id: The reader's prod user id.

    Returns:
        ``{"reading_history": ..., "suggestions": ..., "to_read": ...}``.
    """
    return {
        model.__table__.name: select(*columns).where(model.user_id == user_id)
        for model, columns in _PROD_COLUMNS.items()
    }


def _read_prod_reader(prod_session: Session, prod_email: str, key: str) -> dict[str, list[Any]]:
    # SET TRANSACTION must be the transaction's first statement, so a session that already
    # ran a query fails here rather than reading outside a read-only snapshot.
    prod_session.execute(text(READ_ONLY_TRANSACTION))
    user_id = prod_session.execute(prod_user_statement(prod_email)).scalar()
    if user_id is None:
        raise UnknownReaderError(f"no prod user has the email given for eval reader {key!r}")
    return {
        table: list(prod_session.execute(statement).mappings().all())
        for table, statement in prod_reader_statements(user_id).items()
    }


def _existing_ids(session: Session, column: Any, ids: set[Any]) -> set[Any]:
    if not ids:
        return set()
    return set(session.execute(select(column).where(column.in_(sorted(ids, key=str)))).scalars().all())


def _shifted(value: Any, delta: timedelta) -> Any:
    return None if value is None else value + delta


def _write_reader(
    session: Session, key: str, rows: dict[str, list[Any]], delta: timedelta, record_seeded_on: date | None
) -> CopyReport:
    works = _existing_ids(session, Work.id, {r["work_id"] for r in rows["suggestions"] + rows["to_read"]})
    editions = _existing_ids(session, Edition.id, {r["edition_id"] for r in rows["reading_history"]})
    skipped = 0

    user = User(id=uuid4(), email=template_email(key), display_name=f"Eval reader {key}")
    session.add(user)
    # The user must exist before rows that reference it; there is no relationship to order them.
    session.flush()

    pitch_ids: dict[UUID, UUID] = {}
    for row in rows["suggestions"]:
        if row["work_id"] not in works:
            skipped += 1
            continue
        pitch_ids[row["id"]] = uuid4()
        session.add(
            Suggestions(
                id=pitch_ids[row["id"]],
                user_id=user.id,
                work_id=row["work_id"],
                suggested_at=_shifted(row["suggested_at"], delta),
                justification=row["justification"],
                status=row["status"],
                because_tropes=row["because_tropes"],
                because_title=row["because_title"],
                verdict_at=_shifted(row["verdict_at"], delta),
                turn_position=row["turn_position"],
            )
        )
    # To Read rows point at these pitches.
    session.flush()

    to_read = 0
    for row in rows["to_read"]:
        if row["work_id"] not in works:
            skipped += 1
            continue
        to_read += 1
        session.add(
            ToRead(
                id=uuid4(),
                user_id=user.id,
                work_id=row["work_id"],
                source=row["source"],
                state=row["state"],
                # A pitch whose book was skipped is gone; the entry itself still stands.
                suggestion_id=pitch_ids.get(row["suggestion_id"]),
                format=row["format"],
                started_at=_shifted(row["started_at"], delta),
                resolved_at=_shifted(row["resolved_at"], delta),
                created_at=_shifted(row["created_at"], delta),
                updated_at=_shifted(row["updated_at"], delta),
            )
        )

    history = 0
    for row in rows["reading_history"]:
        if row["edition_id"] not in editions:
            skipped += 1
            continue
        history += 1
        session.add(
            ReadingHistory(
                id=uuid4(),
                edition_id=row["edition_id"],
                user_id=user.id,
                date_started=_shifted(row["date_started"], delta),
                date_completed=_shifted(row["date_completed"], delta),
                user_rating=row["user_rating"],
            )
        )

    if record_seeded_on is not None:
        session.execute(seeded_on_statement(record_seeded_on))
    session.flush()
    return CopyReport(
        key=key, history=history, to_read=to_read, suggestions=len(pitch_ids), skipped_missing_work=skipped
    )


def copy_real_reader(
    prod_session: Session,
    eval_session: Session,
    *,
    prod_email: str,
    key: RealReaderKey,
    copied_on: date,
) -> CopyReport:
    """Copy one consenting reader's history, To Read list and pitches into the template.

    The reader becomes the template user ``template_email(key)`` with a new id; nothing of
    the prod ``users`` row but its id is read. Prod is read in one read-only transaction
    that is rolled back, by named columns and only for that user. Notes (``user_notes``,
    ``context``) are not copied. A row whose book is not in the snapshot is skipped and
    counted. Dates are true as of ``copied_on``; they are moved by ``seeded_on - copied_on``
    so a run's ``today - seeded_on`` shift keeps their age, and ``copied_on`` becomes
    ``seeded_on`` if none is recorded. Flushes the template session but does not commit.

    Args:
        prod_session: A session on prod with no transaction begun yet.
        eval_session: A session on the eval template.
        prod_email: The reader's prod email (from ``real_reader_email``); never echoed.
        key: ``reader_a`` or ``reader_b``.
        copied_on: The day prod is read, normally today.

    Returns:
        Counts of what was copied and skipped.

    Raises:
        ValueError: If the key is unknown or that reader is already in the template.
        UnknownReaderError: If no prod user has the email.
        RealReaderCopyError: In place of any database error (its message would carry data).
        NotAnEvalDatabaseError: If ``eval_session`` is not on a local eval database.
    """
    if key not in READER_EMAIL_ENV:
        raise EvalInputError(f"unknown eval reader {key!r}; expected one of {sorted(READER_EMAIL_ENV)}")
    _check_eval_session(eval_session)
    if _user_exists(eval_session, template_email(key)):
        raise EvalInputError(f"eval reader {key!r} is already in this template")
    recorded = read_seeded_on(eval_session)
    delta = recorded - copied_on if recorded is not None else timedelta(0)

    step = "reading prod"
    try:
        try:
            rows = _read_prod_reader(prod_session, prod_email, key)
        finally:
            prod_session.rollback()
        step = "writing the template"
        report = _write_reader(eval_session, key, rows, delta, copied_on if recorded is None else None)
    except StatementError as exc:
        # SQLAlchemy puts the bound parameters (the email, titles, justifications) in the
        # message, so only the error's type and SQLSTATE are kept.
        code = getattr(exc.orig, "pgcode", None)
        raise RealReaderCopyError(
            f"copying eval reader {key!r} failed while {step}: {type(exc.orig).__name__}"
            + (f" (SQLSTATE {code})" if code else "")
        ) from None

    logger.info(
        "eval reader %s: copied %d history, %d To Read and %d pitches; skipped %d not in the snapshot",
        key,
        report.history,
        report.to_read,
        report.suggestions,
        report.skipped_missing_work,
    )
    return report
