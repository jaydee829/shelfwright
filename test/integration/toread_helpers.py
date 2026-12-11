"""Seed helpers shared by the To Read db_integration suites."""

from __future__ import annotations

from datetime import date
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    Message,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)

OTHER_USER_EMAIL = "other-reader@example.test"


def make_user(session: Session, email: str = OTHER_USER_EMAIL) -> UUID:
    user = User(email=email)
    session.add(user)
    session.flush()
    return user.id


def make_work(
    session: Session,
    title: str,
    author: str | None = None,
    *,
    genres: list[str] | None = None,
    tropes: list[tuple[str, float, str | None]] | None = None,
) -> UUID:
    """A catalog work with one Author contributor. `tropes` = (name, relevance, justification)."""
    work = Work(title=title, genres=genres)
    session.add(work)
    session.flush()
    author_row = Author(name=author or f"{title} Author")
    session.add(author_row)
    session.flush()
    session.add(WorkContributor(work_id=work.id, author_id=author_row.id, role="Author"))
    for name, relevance, justification in tropes or []:
        trope = session.execute(select(Trope).where(Trope.name == name)).scalar_one_or_none()
        if trope is None:
            trope = Trope(name=name)
            session.add(trope)
            session.flush()
        session.add(
            WorkTrope(work_id=work.id, trope_id=trope.id, relevance_score=relevance, justification=justification)
        )
    session.flush()
    return work.id


def make_suggestion(
    session: Session,
    work_id: UUID,
    *,
    user_id: UUID = DEFAULT_USER_ID,
    status: str = "Suggested",
    context: str | None = "recommendation",
    justification: str | None = "Because it fits.",
) -> UUID:
    suggestion = Suggestions(
        work_id=work_id, user_id=user_id, status=status, context=context, justification=justification
    )
    session.add(suggestion)
    session.flush()
    return suggestion.id


def make_read(
    session: Session,
    work_id: UUID,
    completed: date,
    *,
    user_id: UUID = DEFAULT_USER_ID,
    fmt: str = "ebook",
    rating: int | None = None,
) -> UUID:
    edition = session.execute(
        select(Edition).where(Edition.work_id == work_id, Edition.format == fmt)
    ).scalar_one_or_none()
    if edition is None:
        edition = Edition(work_id=work_id, format=fmt)
        session.add(edition)
        session.flush()
    row = ReadingHistory(edition_id=edition.id, user_id=user_id, date_completed=completed, user_rating=rating)
    session.add(row)
    session.flush()
    return row.id


def snapshot(session: Session, entry_id: UUID) -> dict:
    """Every column of one to_read row, read fresh from the database."""
    session.expire_all()
    row = session.execute(select(ToRead.__table__).where(ToRead.id == entry_id)).mappings().one()
    return dict(row)


def count(session: Session, model) -> int:
    return session.execute(select(func.count()).select_from(model)).scalar_one()


def history_count(session: Session) -> int:
    return count(session, ReadingHistory)


def message_count(session: Session) -> int:
    return count(session, Message)


def suggestion_status(session: Session, suggestion_id: UUID) -> str:
    return session.execute(select(Suggestions.status).where(Suggestions.id == suggestion_id)).scalar_one()
