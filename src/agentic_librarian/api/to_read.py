"""To Read list API (GH #160, #129): the list, add a book, and the reading-state moves.

Thin handlers over toread/service.py, which owns every transition. Identity comes from
the auth context and every lookup is scoped to user.id (ADR-048): another reader's entry
id is a 404.

None of these routes calls a model or writes a `messages` row, so a tap never costs a chat
turn. Only /finish writes reading history, through two_phase.add_read_event. /start makes
sure the work has an edition in the chosen format (GH #304, enrichment/edition_fill.py).

Error bodies carry a plain-string `detail` the frontend shows as-is."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError

from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.api.tropes import ranked_tropes
from agentic_librarian.core.formats import canonical_format
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.models import Edition, ReadingHistory, ToRead, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import edition_fill, two_phase
from agentic_librarian.enrichment.tasks import enqueue_enrichment
from agentic_librarian.pitches import service as pitches
from agentic_librarian.series.display import BookOnScreen, read_books_on_screen
from agentic_librarian.toread import service

logger = logging.getLogger(__name__)
router = APIRouter()
db_manager = DatabaseManager()

TROPES_PER_ENTRY = 5
EARLIEST_YEAR = 1900
NOT_FOUND_DETAIL = "We couldn't find that book. Check the title and author."
NEED_A_DATE_DETAIL = "A year is enough — add one, or pick the exact date."
FORMAT_DETAIL = f"Choose a format: {', '.join(service.VALID_FORMATS)}."


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (tests / the shared-pool lifespan) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


# --- serialization ----------------------------------------------------------------------------


def _latest_reads(session, user_id: UUID, work_ids: list[UUID]) -> dict[UUID, ReadingHistory]:
    """The user's most recent read per work, in one query."""
    latest: dict[UUID, ReadingHistory] = {}
    if not work_ids:
        return latest
    rows = (
        session.query(ReadingHistory, Edition.work_id)
        .join(Edition)
        .filter(Edition.work_id.in_(work_ids), ReadingHistory.user_id == user_id)
        .order_by(ReadingHistory.date_completed.desc(), ReadingHistory.id)
        .all()
    )
    for read, work_id in rows:
        latest.setdefault(work_id, read)
    return latest


def _display_tropes(work_tropes, because_tropes: Any) -> tuple[list[str], list[str] | None]:
    """(the entry's chips in display order, the highlighted ones among them).

    The tropes the pitch named (GH #68) come first, in ranked order, even when they rank
    below the top five; the rest of the ranking fills the remaining places. A stored name
    that is no longer a trope of the work (later enrichment, a works-merge) is not
    highlighted and not shown. Names are compared ignoring case and spacing and returned as
    the catalog spells them now. No highlight is None, never an empty list."""
    ranked = [wt.trope.name for wt in ranked_tropes(work_tropes)]
    named = because_tropes if isinstance(because_tropes, list) else []
    wanted = {two_phase._normalize(name) for name in named if isinstance(name, str)}
    highlighted = [name for name in ranked if two_phase._normalize(name) in wanted][: pitches.MAX_BECAUSE_TROPES]
    rest = [name for name in ranked if name not in highlighted]
    return (highlighted + rest)[:TROPES_PER_ENTRY], highlighted or None


def _read_titles(session, user_id: UUID, entries: list[ToRead]) -> dict[str, pitches.HistoryTitle]:
    """The reader's history as it bears on these entries' "because" lines, in one query
    (none when no entry has a because_title)."""
    titles = [e.suggestion.because_title for e in entries if e.suggestion and e.suggestion.because_title]
    return pitches.history_titles(session, user_id=user_id, titles=titles)


def _entry_payload(
    entry: ToRead,
    last_read: ReadingHistory | None,
    read_titles: dict[str, pitches.HistoryTitle] | None = None,
    book: BookOnScreen | None = None,
) -> dict:
    """One entry as the frontend's `Entry`. `entry` must come from service.get_entry /
    list_entries (work, contributors, tropes and suggestion eager-loaded). `tropes` is in
    display order; the client renders it as given.

    `read_titles` (from `_read_titles`) decides the "because" line NOW, not at pitch time:
    `because_kind` is "loved" or "read" by the reader's current rating of that book, and
    both it and `because_title` are null once they rate it 1 or 2 or it leaves their
    history. Nothing about the line is stored beyond the title.

    `book` is the entry's title and series as a screen shows them (`series.display`)."""
    work = entry.work
    title, series = book or BookOnScreen(work.title, [])
    pitch = entry.suggestion
    tropes, highlighted = _display_tropes(work.tropes, pitch.because_tropes if pitch else None)
    because_title, because_kind = pitches.because_line(read_titles or {}, pitch.because_title if pitch else None)
    return {
        "id": str(entry.id),
        "work_id": str(entry.work_id),
        "title": title,
        "series": series,
        "authors": [c.author.name for c in work.contributors if c.role == "Author"],
        "genres": work.genres or [],
        "source": entry.source,
        "state": entry.state,
        "format": entry.format,
        "started_at": entry.started_at.isoformat() if entry.started_at else None,
        "created_at": entry.created_at.isoformat(),
        "justification": pitch.justification if pitch else None,
        "because_tropes": highlighted,
        "because_title": because_title,
        "because_kind": because_kind,
        "tropes": tropes,
        "read_status": "reread" if last_read else "new",
        "last_read": last_read.date_completed.isoformat() if last_read else None,
        "rating": last_read.user_rating if last_read else None,
    }


def _payloads(
    session,
    entries: list[ToRead],
    reads: dict[UUID, ReadingHistory],
    read_titles: dict[str, pitches.HistoryTitle],
) -> list[dict]:
    """The entries as `_entry_payload`, in the order given. One statement reads the series of all their
    books and of the books their "because" lines name, whose titles are shown as every other title is."""
    titles = {e.work_id: e.work.title for e in entries} | {hit.work_id: hit.title for hit in read_titles.values()}
    books = read_books_on_screen(session, titles)
    named = {key: hit._replace(title=books[hit.work_id].title) for key, hit in read_titles.items()}
    return [_entry_payload(e, reads.get(e.work_id), named, books[e.work_id]) for e in entries]


def _load_payload(session, user_id: UUID, entry_id: UUID) -> dict:
    entry = service.get_entry(session, user_id=user_id, entry_id=entry_id)
    reads = _latest_reads(session, user_id, [entry.work_id])
    (payload,) = _payloads(session, [entry], reads, _read_titles(session, user_id, [entry]))
    return payload


def _http(exc: Exception) -> HTTPException:
    """The service's two refusals as HTTP: not yours / not there -> 404, wrong state -> 409."""
    if isinstance(exc, service.EntryNotFound):
        return HTTPException(status_code=404, detail="That book is not on your list.")
    return HTTPException(status_code=409, detail="That book has moved since this page loaded. Refresh and try again.")


def _transition(user_id: UUID, entry_id: UUID, move) -> dict:
    """Run one service transition and return the entry as it is afterwards. A refusal
    raises inside the session context, so nothing the move began is committed."""
    with db_manager.get_session() as session:
        try:
            move(session)
        except (service.EntryNotFound, service.InvalidTransition) as e:
            raise _http(e) from e
        session.flush()
        return _load_payload(session, user_id, entry_id)


# --- request validation (pure) ------------------------------------------------------------------


class AddToReadRequest(BaseModel):
    """ONE model with optional fields for every way of naming the book — by catalog work,
    by the pitch it was recommended in (Save on a chat row, GH #163), or by title and
    author. `_book_reference` is the single place that decides which shape a request is."""

    work_id: UUID | None = None
    pitch_id: UUID | None = None
    title: str | None = Field(None, max_length=500)
    author: str | None = Field(None, max_length=500)


def _book_reference(req: AddToReadRequest) -> tuple[str, Any]:
    """Exactly one shape, or 422. Returns ("work", work_id), ("pitch", pitch_id) or
    ("title", (title, author))."""
    title = (req.title or "").strip()
    author = (req.author or "").strip()
    by_work = req.work_id is not None
    by_pitch = req.pitch_id is not None
    by_title = bool(title or author)
    if by_work + by_pitch + by_title != 1:
        raise HTTPException(status_code=422, detail="Send one of: a work_id, a pitch_id, or a title and an author.")
    if by_work:
        return "work", req.work_id
    if by_pitch:
        return "pitch", req.pitch_id
    if not (title and author):
        raise HTTPException(status_code=422, detail="Enter both the title and the author.")
    return "title", (title, author)


class StartRequest(BaseModel):
    format: str | None = None


class FinishRequest(BaseModel):
    """Loosely typed on purpose: `_resolve_finish` validates every field and answers with a
    sentence a reader can act on, where a typed model would answer with Pydantic's list."""

    date_completed: Any = None
    year: Any = None
    rating: Any = None
    format: Any = None


def _format(value: Any) -> str | None:
    """A request's format, normalized; None when absent. 422 when it is not one of the four."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    normalized = canonical_format(value)
    if normalized is None:
        raise HTTPException(status_code=422, detail=FORMAT_DETAIL)
    return normalized


def latest_today() -> date:
    """The latest calendar date it can be anywhere right now. The server runs in UTC and a
    reader east of it is already on tomorrow's date for part of every day; judging "the
    future" by the server's own date would refuse their honest "finished today"."""
    return (datetime.now(UTC) + timedelta(days=1)).date()


def _resolve_finish(req: FinishRequest, entry_format: str | None, latest: date) -> tuple[date, int | None, str]:
    """Validate a finish request. Returns (date_completed, rating, format).

    Date: an exact date wins; otherwise a bare year is stored as 1 January of that year
    (the app's existing convention for an unknown month and day); with neither, 422.
    Format: the request's, else the one chosen at Start reading; with neither, 422 — never
    "Unknown".
    """
    earliest = date(EARLIEST_YEAR, 1, 1)
    has_date = req.date_completed is not None and str(req.date_completed).strip() != ""
    has_year = req.year is not None and str(req.year).strip() != ""
    if has_date:
        try:
            completed = date.fromisoformat(str(req.date_completed).strip())
        except ValueError as e:
            raise HTTPException(status_code=422, detail="Enter the date as YYYY-MM-DD.") from e
        if completed > latest:
            raise HTTPException(status_code=422, detail="That date is in the future.")
        if completed < earliest:
            raise HTTPException(status_code=422, detail=f"Enter a date in {EARLIEST_YEAR} or later.")
    elif has_year:
        year = req.year
        # isdecimal, not isdigit: "²" is a digit to str but not a number to int()
        if isinstance(year, str) and year.strip().isdecimal():
            year = int(year.strip())
        if isinstance(year, bool) or not isinstance(year, int) or not EARLIEST_YEAR <= year <= latest.year:
            raise HTTPException(status_code=422, detail=f"Enter a year between {EARLIEST_YEAR} and {latest.year}.")
        completed = date(year, 1, 1)
    else:
        raise HTTPException(status_code=422, detail=NEED_A_DATE_DETAIL)

    rating = req.rating
    if rating is not None and (isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5):
        raise HTTPException(status_code=422, detail="Rating must be a whole number from 1 to 5.")

    fmt = _format(req.format) or entry_format
    if fmt not in service.VALID_FORMATS:
        # Also catches a legacy entry whose stored format is outside the four.
        raise HTTPException(status_code=422, detail=FORMAT_DETAIL)
    return completed, rating, fmt


# --- routes -----------------------------------------------------------------------------------


@router.get("/to-read")
def get_to_read(user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    with db_manager.get_session() as session:
        entries = service.list_entries(session, user_id=user.id)
        reads = _latest_reads(session, user.id, [e.work_id for e in entries])
        payloads = _payloads(session, entries, reads, _read_titles(session, user.id, entries))
    return {
        "reading": [p for p in payloads if p["state"] == "reading"],
        "saved": [p for p in payloads if p["state"] == "saved"],
    }


@router.post("/to-read")
def add_to_read(req: AddToReadRequest, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """Put a book on the reader's list: one they chose themselves (source 'reader'), or
    one the Librarian pitched, saved from its chat row (source 'chat', linked to the pitch).
    Saving a book that is already on the list returns that entry — a double tap is a 200,
    not an error. Never calls a model or adds a message.

    The entry carries one more field, `created`: true only when this request put it on the
    list. A chat row offers Undo on that alone (GH #309): an entry found already there may
    have been saved in another tab, and this row's Undo must not remove it."""
    shape, ref = _book_reference(req)
    work_created = False
    source = "reader"
    suggestion_id = None
    if shape == "pitch":
        with db_manager.get_session() as session:
            try:
                pitch = pitches.get_pitch(session, user_id=user.id, pitch_id=ref)
            except pitches.PitchNotFound as e:
                raise HTTPException(status_code=404, detail="That recommendation could not be found.") from e
            work_id, suggestion_id, source = pitch.work_id, pitch.id, "chat"
    elif shape == "work":
        work_id = ref
        with db_manager.get_session() as session:
            if session.query(Work.id).filter(Work.id == work_id).first() is None:
                raise HTTPException(status_code=404, detail="That book is not in the catalog.")
    else:
        title, author = ref
        # Same fast-enrichment path POST /books uses; as_user attributes its embed metering
        # to the requester (#100). No history is written: this is a wish, not a read.
        with as_user(user.id):
            fast = two_phase.enrich_fast(title, author, "ebook")
        if fast is None:
            raise HTTPException(status_code=422, detail=NOT_FOUND_DETAIL)
        work_id, work_created = fast

    try:
        with db_manager.get_session() as session:
            entry, created = service.save(
                session, user_id=user.id, work_id=work_id, source=source, suggestion_id=suggestion_id
            )
            session.flush()
            payload = {**_load_payload(session, user.id, entry.id), "created": created}
    except IntegrityError as e:
        # The work vanished between the lookup and the save (a works-merge folded it into
        # its twin): the foreign key refuses the row. Not a server fault.
        raise HTTPException(status_code=404, detail="That book is not in the catalog.") from e

    if work_created:
        # A failed enqueue must not fail the add — the book is already on the list.
        try:
            enqueue_enrichment(str(work_id), user_id=str(user.id))
        except Exception:  # noqa: BLE001 - enqueue is best-effort; the requeue sweep backstops it
            logger.exception("deep-enrichment enqueue failed for work %s", work_id)
    return payload


@router.post("/to-read/{entry_id}/start")
def start_reading(
    entry_id: UUID,
    req: StartRequest,
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """'saved' -> 'reading' in the chosen format. GH #304: the work gets an edition in that
    format in the same transaction, and when this request created it, its details are
    queued for fetching once the transaction has committed (best-effort)."""
    fmt = _format(req.format)
    if fmt is None:
        raise HTTPException(status_code=422, detail=FORMAT_DETAIL)
    edition_created_for: list[UUID] = []

    def _start(session) -> None:
        entry = service.start(session, user_id=user.id, entry_id=entry_id, fmt=fmt)
        if edition_fill.ensure(session, work_id=entry.work_id, fmt=fmt):
            edition_created_for.append(entry.work_id)

    payload = _transition(user.id, entry_id, _start)
    # _transition has returned: its session is committed and closed (edition_fill, ORDER).
    for work_id in edition_created_for:
        edition_fill.request(work_id, fmt, user_id=user.id)
    return payload


@router.post("/to-read/{entry_id}/put-back")
def put_back(entry_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    return _transition(user.id, entry_id, lambda s: service.put_back(s, user_id=user.id, entry_id=entry_id))


@router.post("/to-read/{entry_id}/remove")
def remove(entry_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    return _transition(user.id, entry_id, lambda s: service.remove(s, user_id=user.id, entry_id=entry_id))


@router.post("/to-read/{entry_id}/restore")
def restore(entry_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    return _transition(user.id, entry_id, lambda s: service.restore(s, user_id=user.id, entry_id=entry_id))


@router.post("/to-read/{entry_id}/finish")
def finish(
    entry_id: UUID,
    req: FinishRequest,
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """Log the read and take the book off the list. The history row and the entry's move
    to 'finished' are one transaction inside add_read_event."""
    with db_manager.get_session() as session:
        try:
            entry = service.get_entry(session, user_id=user.id, entry_id=entry_id)
        except service.EntryNotFound as e:
            raise _http(e) from e
        if entry.state not in service.ACTIVE_STATES:
            raise _http(service.InvalidTransition(entry.state))
        work_id, entry_format = entry.work_id, entry.format

    completed, rating, fmt = _resolve_finish(req, entry_format, latest_today())

    with as_user(user.id):
        event = two_phase.add_read_event(work_id, completed=completed, rating=rating, notes=None, fmt=fmt)

    with db_manager.get_session() as session:
        history_id = (
            session.query(ReadingHistory.id)
            .join(Edition)
            .filter(
                Edition.work_id == work_id,
                ReadingHistory.user_id == user.id,
                ReadingHistory.date_completed == completed,
            )
            .order_by(ReadingHistory.id)
            .first()
        )
        payload = _load_payload(session, user.id, entry_id)
    return {
        "entry": payload,
        "history_id": str(history_id[0]) if history_id else None,
        "read_number": event["read_number"],
        "already_logged": event["already_logged"],
    }
