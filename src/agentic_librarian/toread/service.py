"""Every state transition of a To Read entry (GH #160, #129).

INVARIANT: this module is the only writer of `to_read`. Every path that puts a book on
the list — the API (by work id, by title and author), the import worker, and the
Librarian's `log_suggestion` — calls `save`; nothing else constructs a `ToRead` row. The
Save-from-chat PR (#163) hooks dismissal-clearing into `save`, which only works if no
caller goes around it. (The one other writer is the operator's works-merge tool,
etl/dedup_backfill.py, which repoints or drops rows when two catalog works are merged.)

Functions take an open Session and never commit: the caller owns the transaction, so a
transition and whatever accompanies it (a history write, a suggestion write) land
together or not at all.

None of these writes `reading_history`. Finishing a book is `two_phase.add_read_event`,
which calls `mark_finished` here in the same transaction as the history row.

Every lookup is scoped to the user: another reader's entry id is EntryNotFound.

Every transition that changes a row bumps `updated_at`.

TRANSITIONAL (removed by the Save-from-chat PR, #163): until the Librarian stops filing
every book it recommends, `suggestions.status = 'Suggested'` still excludes a work from
candidate search. `_transitional_mark_removed` / `_transitional_unmark_removed` keep
Remove freeing the book for search, as "Not right now" did on the Picks tab.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from agentic_librarian.db.get_or_create import insert_or_requery
from agentic_librarian.db.models import (
    TO_READ_ACTIVE_STATES,
    TO_READ_SOURCES,
    Suggestions,
    ToRead,
    Work,
    WorkContributor,
    WorkTrope,
)

VALID_FORMATS = ("ebook", "audiobook", "paperback", "hardcover")
VALID_SOURCES = TO_READ_SOURCES
ACTIVE_STATES = TO_READ_ACTIVE_STATES


class EntryNotFound(Exception):  # noqa: N818 - name fixed by the plan; PR 2 imports it
    """No entry with that id belongs to this user."""


class InvalidTransition(Exception):  # noqa: N818 - as above
    """The entry is not in a state that allows the requested move."""


def _now() -> datetime:
    return datetime.now(UTC)


def _get(session: Session, *, user_id: UUID, entry_id: UUID) -> ToRead:
    """The user's entry, row-locked so two transitions on one entry cannot interleave
    (a double-tapped Start, Remove racing Finished): the second waits, then sees the
    first one's state."""
    entry = session.execute(
        select(ToRead)
        .where(ToRead.id == entry_id, ToRead.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if entry is None:
        raise EntryNotFound(str(entry_id))
    return entry


def _require(entry: ToRead, *allowed: str, action: str) -> None:
    if entry.state not in allowed:
        raise InvalidTransition(f"cannot {action} an entry that is {entry.state}")


def active_entry(session: Session, *, user_id: UUID, work_id: UUID, for_update: bool = False) -> ToRead | None:
    """The user's active ('saved' or 'reading') entry for a work, if any.
    uq_to_read_active guarantees at most one. `for_update` row-locks it."""
    stmt = select(ToRead).where(
        ToRead.user_id == user_id,
        ToRead.work_id == work_id,
        ToRead.state.in_(ACTIVE_STATES),
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return session.execute(stmt).scalar_one_or_none()


def save(
    session: Session,
    *,
    user_id: UUID,
    work_id: UUID,
    source: str,
    suggestion_id: UUID | None = None,
) -> tuple[ToRead, bool]:
    """Put a work on the user's list, or return the entry already there.

    Get-or-create on the active entry. Two requests saving the same work (a double tap)
    both succeed with the same row: uq_to_read_active refuses the second insert and the
    loser re-reads the winner's row.

    An existing entry keeps its `source` (the first origin wins) and its state; it gains
    `suggestion_id` only if it had none.

    Args:
        session: Open session; not committed here.
        user_id: The reader.
        work_id: Must be an existing catalog work (callers check; the FK backstops).
        source: 'chat', 'reader' or 'import'.
        suggestion_id: The pitch this save came from, if any.

    Returns:
        (entry, created).

    Raises:
        ValueError: `source` is not one of the three.
    """
    if source not in VALID_SOURCES:
        raise ValueError(f"source must be one of {', '.join(VALID_SOURCES)}; got {source!r}")

    def _requery() -> ToRead | None:
        return active_entry(session, user_id=user_id, work_id=work_id)

    def _insert() -> tuple[ToRead, bool]:
        now = _now()
        return insert_or_requery(
            session,
            ToRead(
                user_id=user_id,
                work_id=work_id,
                source=source,
                state="saved",
                suggestion_id=suggestion_id,
                created_at=now,
                updated_at=now,
            ),
            _requery,
        )

    existing = _requery()
    created = False
    if existing is None:
        try:
            existing, created = _insert()
        except IntegrityError:
            # The insert lost to a concurrent save whose row was then resolved (removed,
            # finished) before the requery could see it as active: the slot is free again,
            # so one more insert succeeds. Anything else (an unknown work's foreign key)
            # fails the second time too and is the caller's to report.
            existing, created = _insert()
    if not created and suggestion_id is not None and existing.suggestion_id is None:
        existing.suggestion_id = suggestion_id
        existing.updated_at = _now()
        session.flush()
    return existing, created


def start(session: Session, *, user_id: UUID, entry_id: UUID, fmt: str | None) -> ToRead:
    """'saved' -> 'reading'. Sets `format` and `started_at`.

    `fmt` is None only for an imported currently-reading book, whose format the reader is
    asked for when they finish it. Any other value must be one of VALID_FORMATS.

    Raises:
        EntryNotFound: Not this user's entry.
        InvalidTransition: The entry is not 'saved'.
        ValueError: `fmt` is not a known format.
    """
    if fmt is not None and fmt not in VALID_FORMATS:
        raise ValueError(f"format must be one of: {', '.join(VALID_FORMATS)}")
    entry = _get(session, user_id=user_id, entry_id=entry_id)
    _require(entry, "saved", action="start")
    now = _now()
    entry.state = "reading"
    entry.format = fmt
    entry.started_at = now
    entry.updated_at = now
    session.flush()
    return entry


def put_back(session: Session, *, user_id: UUID, entry_id: UUID) -> ToRead:
    """'reading' -> 'saved'. Clears `started_at`; keeps `format` as the reader's last choice.

    Raises:
        EntryNotFound: Not this user's entry.
        InvalidTransition: The entry is not 'reading'.
    """
    entry = _get(session, user_id=user_id, entry_id=entry_id)
    _require(entry, "reading", action="put back")
    entry.state = "saved"
    entry.started_at = None
    entry.updated_at = _now()
    session.flush()
    return entry


def _transitional_mark_removed(session: Session, entry: ToRead) -> None:
    """TRANSITIONAL (#163 removes it): free the removed book for candidate search by
    resolving the reader's active pick for the work to 'Removed' — what "Not right now"
    did on the Picks tab.

    The pick is found by (user, work), not only through `entry.suggestion_id`: entries the
    migration copied from an import carry no link, yet their original 'Suggested' row is
    still there and would otherwise keep the book excluded. The link is recorded when
    absent so `_transitional_unmark_removed` can reverse exactly this write."""
    pick = session.execute(
        select(Suggestions).where(
            Suggestions.user_id == entry.user_id,
            Suggestions.work_id == entry.work_id,
            Suggestions.status == "Suggested",
        )
    ).scalar_one_or_none()
    if pick is None:
        return
    pick.status = "Removed"
    if entry.suggestion_id is None:
        entry.suggestion_id = pick.id


def _transitional_unmark_removed(session: Session, entry: ToRead) -> None:
    """TRANSITIONAL (#163 removes it): reverse `_transitional_mark_removed` on Undo.

    Only a 'Removed' linked pick is put back, and only when the reader has no other
    'Suggested' row for the work (uq_suggestions_active allows one). The savepoint keeps a
    concurrent insert of such a row from failing the restore itself: the list entry is
    what the reader asked for; the pick status is bookkeeping."""
    if entry.suggestion_id is None:
        return
    pick = session.get(Suggestions, entry.suggestion_id)
    if pick is None or pick.status != "Removed" or pick.user_id != entry.user_id:
        return
    other = session.execute(
        select(Suggestions.id).where(
            Suggestions.user_id == entry.user_id,
            Suggestions.work_id == pick.work_id,
            Suggestions.status == "Suggested",
        )
    ).first()
    if other is not None:
        return
    try:
        with session.begin_nested():
            pick.status = "Suggested"
            session.flush()
    except IntegrityError:
        session.refresh(pick)


def _resolve_removed(entry: ToRead) -> None:
    now = _now()
    entry.state = "removed"
    entry.resolved_at = now
    entry.updated_at = now


def remove(session: Session, *, user_id: UUID, entry_id: UUID) -> ToRead:
    """Active -> 'removed'. Sets `resolved_at`; keeps `started_at` so `restore` knows
    which state to return to. Neutral: writes no history and records no dislike.

    Raises:
        EntryNotFound: Not this user's entry.
        InvalidTransition: The entry is not active.
    """
    entry = _get(session, user_id=user_id, entry_id=entry_id)
    _require(entry, *ACTIVE_STATES, action="remove")
    _resolve_removed(entry)
    _transitional_mark_removed(session, entry)
    session.flush()
    return entry


def remove_for_work(session: Session, *, user_id: UUID, work_id: UUID) -> bool:
    """Remove the user's active entry for a work, if there is one. For callers that write
    the pick's status themselves (the Librarian's `update_suggestion_status`), so this
    does NOT apply the transitional pick write.

    Returns:
        Whether an entry was removed.
    """
    entry = active_entry(session, user_id=user_id, work_id=work_id)
    if entry is None:
        return False
    _resolve_removed(entry)
    session.flush()
    return True


def restore(session: Session, *, user_id: UUID, entry_id: UUID) -> ToRead:
    """Undo a remove: 'removed' -> 'reading' if it had been started, else 'saved'.

    Raises:
        EntryNotFound: Not this user's entry.
        InvalidTransition: The entry is not 'removed', or the work is on the list again
            through another entry (saved again since the remove).
    """
    entry = _get(session, user_id=user_id, entry_id=entry_id)
    _require(entry, "removed", action="restore")
    if active_entry(session, user_id=user_id, work_id=entry.work_id) is not None:
        raise InvalidTransition("this book is already on the list again")
    try:
        # Savepoint: a save landing between the check above and this flush trips
        # uq_to_read_active, which must surface as a refusal rather than a 500.
        with session.begin_nested():
            entry.state = "reading" if entry.started_at is not None else "saved"
            entry.resolved_at = None
            entry.updated_at = _now()
            session.flush()
    except IntegrityError as e:
        session.refresh(entry)
        raise InvalidTransition("this book is already on the list again") from e
    _transitional_unmark_removed(session, entry)
    session.flush()
    return entry


def mark_finished(session: Session, *, user_id: UUID, work_id: UUID) -> bool:
    """Resolve the user's active entry for a work to 'finished'. Called by
    `two_phase.add_read_event` in the same transaction as the history row.

    LOCK ORDER: the entry row is locked here, and callers that also write the reader's
    pick must call this BEFORE touching the pick. `remove` locks the entry and then writes
    the pick (the transitional write); the opposite order in a history write would let the
    two deadlock on each other.

    Returns:
        Whether an entry was resolved (False when the work was not on the list).
    """
    entry = active_entry(session, user_id=user_id, work_id=work_id, for_update=True)
    if entry is None:
        return False
    now = _now()
    entry.state = "finished"
    entry.resolved_at = now
    entry.updated_at = now
    session.flush()
    return True


def entry_options() -> list:
    """Eager loads for everything a serialized entry reads, so serializing a list is a
    fixed number of queries."""
    return [
        joinedload(ToRead.work).selectinload(Work.contributors).joinedload(WorkContributor.author),
        joinedload(ToRead.work).selectinload(Work.tropes).joinedload(WorkTrope.trope),
        joinedload(ToRead.suggestion),
    ]


def get_entry(session: Session, *, user_id: UUID, entry_id: UUID) -> ToRead:
    """The user's entry with everything a serialized entry reads loaded.

    Raises:
        EntryNotFound: Not this user's entry.
    """
    entry = session.execute(
        select(ToRead)
        .where(ToRead.id == entry_id, ToRead.user_id == user_id)
        .options(*entry_options())
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if entry is None:
        raise EntryNotFound(str(entry_id))
    return entry


def list_entries(session: Session, *, user_id: UUID, states: tuple[str, ...] = ACTIVE_STATES) -> list[ToRead]:
    """The user's entries in `states`: 'reading' first (most recently started first), then
    the rest newest first."""
    return list(
        session.execute(
            select(ToRead)
            .where(ToRead.user_id == user_id, ToRead.state.in_(states))
            .options(*entry_options())
            .order_by(
                case((ToRead.state == "reading", 0), else_=1),
                case((ToRead.state == "reading", ToRead.started_at), else_=ToRead.created_at).desc(),
                ToRead.id,
            )
        )
        .scalars()
        .all()
    )


def active_work_ids(session: Session, *, user_id: UUID) -> set[UUID]:
    """Work ids on the user's list right now. Candidate search excludes these."""
    return set(
        session.execute(
            select(ToRead.work_id).where(ToRead.user_id == user_id, ToRead.state.in_(ACTIVE_STATES))
        ).scalars()
    )
