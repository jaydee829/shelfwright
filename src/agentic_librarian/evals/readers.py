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
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from fractions import Fraction
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Column,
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
from sqlalchemy.orm import Session
from sqlalchemy.sql import Insert, Select

from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Suggestions,
    ToRead,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)

# The app's own title/author normalisation for "is this book already in the catalog".
from agentic_librarian.enrichment.two_phase import _normalize, _normalized_col
from agentic_librarian.evals.guard import EVAL_DB_PREFIX, NotAnEvalDatabaseError, assert_not_cloud_sql
from agentic_librarian.evals.personas import BookRef, HistoryEntry, Persona, template_email

logger = logging.getLogger(__name__)

UNRESOLVED_LIMIT = 0.05
AUTHOR_ROLE = "Author"
TEMPLATE_EMAIL_PREFIX = "eval-template+"
SEEDED_ON_KEY = "seeded_on"

# Every Date/DateTime column of the copied tables (pinned by a unit test against the models,
# so a new date column fails that test until someone decides whether a clone moves it).
SHIFTED_COLUMNS: dict[str, tuple[str, ...]] = {
    "reading_history": ("date_started", "date_completed"),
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
        candidates: How many works matched; above one, the one with the most tropes won.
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
        ambiguous: Books that matched several works (the one with the most tropes was used).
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


def work_match_statement(title: str, author: str) -> Select[Any]:
    """The works a (title, author) names, best first.

    A work matches when its title equals ``title`` and one of its contributors credited as
    ``Author`` is named ``author``, both compared case-insensitively with whitespace
    collapsed (the app's own dedup rule). More trope links wins; the id breaks a tie.

    Args:
        title: The title as written in the persona.
        author: The author as written in the persona.

    Returns:
        A select of ``(work_id, trope_count)``.
    """
    trope_count = func.count(WorkTrope.trope_id.distinct())
    return (
        select(Work.id, trope_count)
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .join(Author, Author.id == WorkContributor.author_id)
        .outerjoin(WorkTrope, WorkTrope.work_id == Work.id)
        .where(
            WorkContributor.role == AUTHOR_ROLE,
            _normalized_col(Work.title) == _normalize(title),
            _normalized_col(Author.name) == _normalize(author),
        )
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
    rows = session.execute(work_match_statement(title, author)).all()
    if not rows:
        return None
    work_id = rows[0][0]
    edition_id = session.execute(edition_statement(work_id, fmt)).scalar() if fmt is not None else None
    return ResolvedBook(work_id=work_id, edition_id=edition_id, candidates=len(rows))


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
            raise ValueError(
                f"persona {persona.key!r}: {previous.title!r} and {entry.title!r} resolve to the same edition "
                f"on the same day ({completed.isoformat()})"
            )

    if _user_exists(session, email):
        raise ValueError(f"persona {persona.key!r} is already seeded in this template")
    recorded = read_seeded_on(session)
    if recorded is not None and recorded != seeded_on:
        raise ValueError(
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
        raise ValueError(f"label must match {_LABEL.pattern}; got {label!r}")
    return f"eval-case+{label}-{uuid4().hex}@example.invalid"


def _derived_id(old_id: Any, new_user: Any) -> Any:
    # Derived rather than random so to_read.suggestion_id can be mapped to the clone's copy
    # of the same pitch in a separate statement; unique per (old row, new user).
    return cast(func.md5(cast(old_id, String) + cast(new_user, String)), PG_UUID(as_uuid=True))


def clone_statements(template_user_id: UUID, new_user_id: UUID) -> tuple[tuple[str, Insert], ...]:
    """The INSERT ... SELECT statements that copy a reader's rows to a new user.

    Every column is copied; ids are new, ``user_id`` is the new user, and every column in
    ``SHIFTED_COLUMNS`` moves forward by the ``shift_days`` bind parameter.

    Args:
        template_user_id: The reader being copied.
        new_user_id: The copy's user id (the user row must already exist).

    Returns:
        ``(table name, statement)`` pairs, in the order they must run.
    """
    shift = bindparam("shift_days", type_=Integer)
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
                value = column + func.make_interval(zero, zero, zero, shift, type_=INTERVAL)
            elif column.name in shifted:
                value = column + shift
            else:
                value = column
            expressions.append(value.label(column.name))
        query = select(*expressions).where(table.c.user_id == template_user)
        statements.append((table.name, table.insert().from_select([c.name for c in table.columns], query)))
    return tuple(statements)


def clone_reader(session: Session, template_user_id: UUID, *, shift_days: int, label: str) -> UUID:
    """Copy a template reader into a new user for one case.

    The copy gets the template's reading history, To Read list and pitches, with every date
    and timestamp moved forward by ``shift_days``. Flushes but does not commit.

    Args:
        session: A session on a run database.
        template_user_id: The template user to copy.
        shift_days: Days to move every date forward (``today - seeded_on``).
        label: Names the copy in its email, e.g. the case id.

    Returns:
        The copy's user id.

    Raises:
        ValueError: If ``shift_days`` is negative, the label is malformed, or the user is
            not a template reader.
        NotAnEvalDatabaseError: If the session is not on a local eval database.
    """
    if shift_days < 0:
        raise ValueError(f"shift_days must be zero or more; got {shift_days}")
    email = clone_email(label)
    _check_eval_session(session)
    template = session.execute(select(User.email, User.display_name).where(User.id == template_user_id)).first()
    if template is None:
        raise ValueError(f"no user with id {template_user_id}")
    if not template.email.startswith(TEMPLATE_EMAIL_PREFIX):
        raise ValueError(f"user {template_user_id} is not a template reader")

    new_id = uuid4()
    session.add(User(id=new_id, email=email, display_name=template.display_name))
    session.flush()
    for _table, statement in clone_statements(template_user_id, new_id):
        session.execute(statement, {"shift_days": shift_days})
    return new_id
