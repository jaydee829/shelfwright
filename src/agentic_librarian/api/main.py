import asyncio
import concurrent.futures
import contextlib
import logging
import os
from datetime import date
from uuid import UUID

from fastapi import APIRouter, Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, field_validator
from sqlalchemy import exists, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

# Imported at startup although the chat backend registry would import it lazily: lazily, the
# first turn on a cold instance would block the event loop (and every other request) for the
# ADK import, and a broken import would fail each turn instead of the deploy.
import agentic_librarian.agents.gemini_chat  # noqa: F401
from agentic_librarian.agents import genre_list, style_tags, switches
from agentic_librarian.api import analysis, auth, history_reads
from agentic_librarian.api import availability as availability_api
from agentic_librarian.api import claude_key as claude_key_api
from agentic_librarian.api import imports as imports_api
from agentic_librarian.api import libraries as libraries_api
from agentic_librarian.api import pitches as pitches_api
from agentic_librarian.api import to_read as to_read_api
from agentic_librarian.api.access_requests import router as access_requests_router
from agentic_librarian.api.analysis import router as analysis_router
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.api.availability import router as availability_router
from agentic_librarian.api.books import router as books_router
from agentic_librarian.api.firebase_auth_proxy import router as firebase_auth_proxy_router
from agentic_librarian.api.imports import router as imports_router
from agentic_librarian.api.internal import router as internal_router
from agentic_librarian.api.libraries import router as libraries_router
from agentic_librarian.api.pitches import router as pitches_router
from agentic_librarian.api.to_read import router as to_read_router
from agentic_librarian.api.tropes import ranked_tropes as _ranked_tropes
from agentic_librarian.chat import backend, routing, stream, transcript, turn
from agentic_librarian.chat.backend import ChatConversation, TurnRequest
from agentic_librarian.core import budgets, reader_date, tiers, usage
from agentic_librarian.core.formats import CANONICAL_FORMATS, canonical_format
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.get_or_create import get_or_create
from agentic_librarian.db.migration_guard import check_migrations
from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.enrichment.tasks import enqueue_edition_completion
from agentic_librarian.ideas import names as catalog_names
from agentic_librarian.imports import worker as imports_worker
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.reader_profile.ranking import valid_rating
from agentic_librarian.series.display import (
    LINE_DOT,
    BookOnScreen,
    place_sought,
    read_books_on_screen,
    series_at,
    series_says,
    series_term,
    title_numbered,
)
from agentic_librarian.style_vocab import reads as style_reads
from agentic_librarian.style_vocab import settings as style_settings

logger = logging.getLogger(__name__)

db_manager = DatabaseManager()


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override this module's db_manager (tests / the shared-pool lifespan) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


def _pin_default_executor() -> None:
    # GH #93: tool bodies, auth resolves, and enqueue loops all run via asyncio.to_thread.
    # Python's DEFAULT executor is min(32, cpu_count+4) ≈ 5-6 threads on Cloud Run's 1 vCPU —
    # five concurrent slow tool calls would queue every request's auth resolve behind them.
    # Pin 32 workers (I/O-bound work; threads are cheap) so capacity doesn't scale with vCPUs.
    asyncio.get_running_loop().set_default_executor(
        concurrent.futures.ThreadPoolExecutor(max_workers=32, thread_name_prefix="offloop")
    )


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    """Build ONE DatabaseManager at startup and inject it into the API-request-path
    modules that each owned a lazy pool (main, auth, transcript, usage, to_read,
    pitches, analysis) — Lift 2 Stage 4 consolidation. mcp/server, enrichment/two_phase, and
    imports/worker join the fan-out (GH #102); their module-level managers remain as
    fallbacks for non-API processes (the CSV ETL script, CLI). Lazy construction means no DB
    connection happens here. Tests that use TestClient WITHOUT a `with` block skip
    lifespan and keep their own monkeypatched managers."""
    _pin_default_executor()
    shared = DatabaseManager()
    # ADR-058 (#92): refuse to serve when the DB schema is behind this code's migration
    # head — the failed revision keeps traffic on the previous one. Unreachable DB only
    # warns (cold-start protection); MIGRATION_GUARD=off is the emergency bypass.
    check_migrations(shared)
    # ADR-087: STYLE_SCOUT_MODE=legacy/both wrote tables that are archived; refuse to serve
    # with either (or any unknown value) so the revision fails instead of every enrichment.
    style_settings.check_style_scout_mode()
    app.state.db_manager = shared
    set_db_manager(shared)
    auth.set_db_manager(shared)
    transcript.set_db_manager(shared)
    usage.set_db_manager(shared)
    analysis.set_db_manager(shared)
    imports_api.set_db_manager(shared)
    availability_api.set_db_manager(shared)
    libraries_api.set_db_manager(shared)
    claude_key_api.set_rows(claude_key_api.PostgresRows(shared))
    to_read_api.set_db_manager(shared)
    pitches_api.set_db_manager(shared)
    # GH #102: the in-process chat tools (mcp/server), the enrichment paths
    # (two_phase), and the import worker previously each held their own lazy pool —
    # up to ~9 engines/process. One pool per process keeps the connection math sane.
    mcp_server.set_db_manager(shared)
    two_phase.set_db_manager(shared)
    imports_worker.set_db_manager(shared)
    budgets.set_db_manager(shared)
    # GH #220: begin loading the chat agents' approved style tags now, through the shared
    # manager just set, so the first turn usually finds them cached. Fire-and-forget: a slow
    # or failed load is the turn path's to handle (it falls back to the seed list). The genre
    # list (GH #334) the same way; that does nothing with genre search off. Nor are the catalog's
    # names loaded (GH #347) unless the chat looks for books by way of ideas.
    try:
        style_tags.prime()
        genre_list.prime()
        if switches.ideas_on():
            catalog_names.prime()
    except Exception:  # noqa: BLE001 - never block or fail start-up on this
        logger.warning(
            "could not start loading the approved style tags or another list of the catalog at start-up", exc_info=True
        )
    # GH #190 slice 7: only with an allow-listed account and a key, load the Claude route now, off the event loop.
    # With the list empty this does nothing, and nothing of the route is loaded.
    await routing.warm_claude()
    yield


# Stage 4 opens the Cloud Run IAM gate, making this service publicly reachable (Firebase
# gates the data routes; /health and the SPA are intentionally public). Disable FastAPI's
# auto-docs so the full API schema isn't exposed unauthenticated. (GET /docs etc. now fall
# through to the SPA catch-all, which is harmless.)
app = FastAPI(title="Agentic Librarian API", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

# User-facing data routes live under /api/* so they can never collide with an SPA client
# route (#151, follow-up to #150). The prefix lives in exactly one place.
api_router = APIRouter(prefix="/api")
api_router.include_router(analysis_router)
api_router.include_router(availability_router)
api_router.include_router(books_router)
api_router.include_router(imports_router)
api_router.include_router(libraries_router)
# GH #192: a reader's own Claude key; dark unless CLAUDE_OWN_KEYS=enabled.
api_router.include_router(claude_key_api.router)
api_router.include_router(to_read_router)
api_router.include_router(pitches_router)
# GH #165: the only /api routes NOT behind get_current_user — a verified-identity pair for
# strangers asking to join, and the operator's signed-token decision pages.
api_router.include_router(access_requests_router)

# Machine-only routers stay at root — never SPA-route collisions, and moving them would
# break fixed contracts (Firebase /__/auth/*) or Cloud Tasks target URLs (/internal/*).
app.include_router(firebase_auth_proxy_router)
app.include_router(internal_router)


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/health/db")
def db_health_check(user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    try:
        with db_manager.get_session() as session:
            session.execute(text("SELECT 1"))
        return {"status": "connected"}
    except Exception as e:
        # 503 so platform health probes and monitors see the failure (HTTP status,
        # not body, is what they key on). Detail is safe: the service is IAM-gated.
        return JSONResponse(status_code=503, content={"status": "error", "detail": str(e)})


def _history_item(h, read: tuple[int, int] = (1, 1), book: BookOnScreen | None = None) -> dict:
    """Serialize one ReadingHistory row to the /history payload shape (shared by GET + PATCH).

    `read` is which read of the book the row is and how many reads the book has
    (`history_reads.read_numbers`). `book` is its title and series as a screen shows them
    (`series.display`). A stored rating outside 1 to 5 (an import that wrote 0) is sent
    as none, which is what the count of unrated books and the reader profile take it for."""
    work = h.edition.work
    top = _ranked_tropes(work.tropes)[:3]
    title, series = book or BookOnScreen(work.title, [])
    return {
        "id": str(h.id),
        "title": title,
        "series": series,
        "authors": [c.author.name for c in work.contributors if c.role == "Author"],
        "date_completed": h.date_completed.isoformat() if h.date_completed else None,
        "rating": valid_rating(h.user_rating),
        "format": h.edition.format,
        "notes": h.user_notes,
        "genre": work.genres[0] if work.genres else None,
        "tropes": [wt.trope.name for wt in top],
        "read_number": read[0],
        "read_count": read[1],
    }


def _history_items(session, user_id: UUID, entries) -> list[dict]:
    """The payload of several rows, in the order given."""
    reads = history_reads.read_numbers(session, user_id, {h.edition.work_id for h in entries})
    books = read_books_on_screen(session, {h.edition.work_id: h.edition.work.title for h in entries})
    # A read deleted between the statements is still shown, unnumbered.
    return [_history_item(h, reads.get(h.id, (1, 1)), books[h.edition.work_id]) for h in entries]


def _history_options():
    """Shared eager-load options for ReadingHistory queries (GET + PATCH)."""
    return [
        joinedload(ReadingHistory.edition)
        .joinedload(Edition.work)
        .joinedload(Work.contributors)
        .joinedload(WorkContributor.author),
        joinedload(ReadingHistory.edition)
        .joinedload(Edition.work)
        .selectinload(Work.tropes)
        .joinedload(WorkTrope.trope),
    ]


HISTORY_SEARCH_MAX_CHARS = 200


def _like_contains(term: str) -> str:
    """`%term%` with the term's own LIKE wildcards (and the escape char) made literal."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _history_filtered_query(session, user_id: UUID, q: str | None):
    """The reader's history rows, optionally narrowed to those matching every term of `q`.

    A term matches when it is a case-insensitive substring of the work title AS STORED, of the name
    of any author the row displays, or of any series the book is in with its number ("The Empyrean #2").
    So a title that still carries its series is found as it was imported, and a book whose stored title is
    bare is found by the series the screen shows. A term that is "#" and a number is a place in a series and
    not text: "#1" does not find #10 (`series.display`). The author and series tests are an EXISTS rather than
    a join so a work with several cannot multiply rows (which would break LIMIT/OFFSET). There is no
    normalized title/name column to search; `uq_authors_name_lower` indexes lower(name) but a substring
    ILIKE cannot use it, so this is a scan of one reader's rows only (user_id scoping runs first).
    """
    query = (
        session.query(ReadingHistory)
        .join(Edition)
        .join(Work)
        .filter(ReadingHistory.user_id == user_id)  # my history, not the commons (ADR-048)
    )
    for term in (q or "").split():
        if term == LINE_DOT:
            continue
        in_series = series_term(term)
        if place := place_sought(in_series):
            query = query.filter(or_(title_numbered(Work.title, place), series_at(Work.id, place)))
            continue
        pattern = _like_contains(term)
        author_match = (
            exists()
            .where(WorkContributor.work_id == Work.id)
            .where(WorkContributor.author_id == Author.id)
            .where(WorkContributor.role == "Author")  # the same contributors the row displays
            .where(Author.name.ilike(pattern, escape="\\"))
        )
        matches = [Work.title.ilike(pattern, escape="\\"), author_match]
        if in_series:
            matches.append(series_says(Work.id, _like_contains(in_series)))
        query = query.filter(or_(*matches))
    return query


@api_router.get("/history")
def get_history(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    q: str | None = Query(None),
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """Paginated reading log, newest first (INF-029 — mirrors /works).

    `q` narrows it to books whose title, author or series matches every whitespace-separated term
    (GH #107, #300); `limit`/`offset` then page the filtered set.
    """
    if q is not None and len(q) > HISTORY_SEARCH_MAX_CHARS:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "query_too_long",
                "message": f"Search is too long (max {HISTORY_SEARCH_MAX_CHARS} characters).",
            },
        )
    with db_manager.get_session() as session:
        # Query reading history with eager loading for efficiency
        history_entries = (
            _history_filtered_query(session, user.id, q)
            # joinedload on the to-many Work.contributors is safe under LIMIT *here* (unlike
            # /works): the paginated root is ReadingHistory and the collection sits two to-one
            # hops below it, so SQLAlchemy subquery-wraps the LIMIT against ReadingHistory rows.
            # Work.tropes is a to-many so we use selectinload (separate IN query) to avoid
            # cartesian-multiplying rows with the contributors joinedload.
            .options(*_history_options())
            .order_by(ReadingHistory.date_completed.desc(), ReadingHistory.id)
            .offset(offset)
            .limit(limit)
            .all()
        )
        return _history_items(session, user.id, history_entries)


@api_router.get("/history/unrated")
def get_unrated_books(
    limit: int = Query(20, ge=0, le=50),
    offset: int = Query(0, ge=0),
    skipped: bool = Query(False),
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """The reader's books without a rating, in the order the rating screen asks about them
    (GH #334): one entry per book, its latest read, in the /history shape.

    `rated`, `unrated` and `skipped` count the reader's books, whatever page is asked for;
    `limit=0` asks for the counts alone. `skipped=true` lists the skipped books instead.
    """
    with db_manager.get_session() as session:
        counts = session.execute(history_reads.rating_counts_select(user.id)).one()
        books: list[dict] = []
        if limit:
            ids = list(
                session.scalars(
                    history_reads.books_to_rate_select(user.id, skipped=skipped, limit=limit, offset=offset)
                )
            )
            if ids:
                found = (
                    session.query(ReadingHistory)
                    .filter(ReadingHistory.user_id == user.id, ReadingHistory.id.in_(ids))
                    .options(*_history_options())
                    .all()
                )
                place = {entry_id: n for n, entry_id in enumerate(ids)}
                books = _history_items(session, user.id, sorted(found, key=lambda h: place[h.id]))
        return {"rated": counts.rated, "unrated": counts.unrated, "skipped": counts.skipped, "books": books}


class HistoryUpdate(BaseModel):
    date_completed: date | None = None
    rating: int | None = None
    notes: str | None = None
    format: str | None = None

    @field_validator("rating", mode="before")
    @classmethod
    def _no_bool_rating(cls, v: object) -> object:
        if isinstance(v, bool):
            raise ValueError("rating must be an integer, not a boolean")
        return v

    @field_validator("rating")
    @classmethod
    def _rating_range(cls, v: int | None) -> int | None:
        if v is not None and not 1 <= v <= 5:
            raise ValueError("rating must be from 1 to 5")
        return v

    @field_validator("date_completed")
    @classmethod
    def _not_future(cls, v: date | None) -> date | None:
        # Not the server's own date: the chat logs a read on the reader's, and the edit form sends an
        # entry's date back unchanged.
        if v is not None and v > to_read_api.latest_today():
            raise ValueError("date_completed cannot be in the future")
        return v

    @field_validator("format")
    @classmethod
    def _format_vocab(cls, v: str | None) -> str | None:
        if v is None:
            return v
        normalized = canonical_format(v)
        if normalized is None:
            raise ValueError(f"format must be one of: {', '.join(CANONICAL_FORMATS)}")
        return normalized


@api_router.delete("/history/{entry_id}")
def delete_history(entry_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    with db_manager.get_session() as session:
        row = (
            session.query(ReadingHistory)
            .filter(ReadingHistory.id == entry_id, ReadingHistory.user_id == user.id)  # only mine (ADR-048)
            .first()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="history entry not found")
        session.delete(row)
        session.flush()
    return {"id": str(entry_id), "deleted": True}


@api_router.patch("/history/{entry_id}")
def update_history(
    entry_id: UUID,
    req: HistoryUpdate,
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    fields = req.model_dump(exclude_unset=True)  # only what the client actually sent
    if "date_completed" in fields and fields["date_completed"] is None:
        raise HTTPException(status_code=422, detail="date_completed cannot be null")
    if "format" in fields and fields["format"] is None:
        raise HTTPException(status_code=422, detail="format cannot be null")

    needs_completion = False
    work_id_str = fmt_str = ""
    with db_manager.get_session() as session:
        row = (
            session.query(ReadingHistory)
            .filter(ReadingHistory.id == entry_id, ReadingHistory.user_id == user.id)
            .options(*_history_options())
            .first()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="history entry not found")

        # No ORM mutation until EVERY read/pre-check is done. Mutating row.date_completed (or
        # doing the edition repoint) before the dup pre-check query lets SQLAlchemy autoflush
        # emit the UPDATE while that query runs, so a real collision trips
        # uq_reading_history_user_edition_date as an IntegrityError raised OUTSIDE the flush
        # try/except below → 500 instead of 409. The sharp sibling is a combined date+format
        # edit that is valid at the FINAL (new_edition, new_date) but collides at the
        # intermediate (old_edition, new_date); and get_or_create runs its own internal flush,
        # so session.no_autoflush alone would NOT cover it. So we resolve the final target
        # values first and pre-check against them with the row still untouched.
        final_date = fields.get("date_completed", row.date_completed)

        target_edition = row.edition
        new_fmt = fields.get("format")
        if new_fmt is not None and new_fmt != (row.edition.format or "").strip().lower():
            # Format change = repoint to the sibling (work_id, format) edition — editions are
            # shared catalog objects, so the old one is never mutated or deleted. Reuse a
            # casing variant if one exists (uq_editions_work_format is case-sensitive);
            # get_or_create + the unique index backstop the concurrent-create race (#95).
            # order_by exact-format-match first, then Edition.id (M1): a duplicate-casing
            # catalog then can't flip the chosen target between successive edits.
            target_edition = (
                session.query(Edition)
                .filter(Edition.work_id == row.edition.work_id, func.lower(Edition.format) == new_fmt)
                .order_by((Edition.format != new_fmt), Edition.id)
                .first()
            )
            if target_edition is None:
                target_edition, _created = get_or_create(session, Edition, work_id=row.edition.work_id, format=new_fmt)

        collision_detail = (
            f"You already logged this book as {target_edition.format or 'the same format'} on {final_date.isoformat()}."
        )
        if target_edition.id != row.edition_id or "date_completed" in fields:
            # uq_reading_history_user_edition_date pre-check against the FINAL (edition, date).
            # final_date is a plain parameter because the row is still unmutated, so this query
            # cannot autoflush a premature UPDATE. The index itself backstops the millisecond
            # race below and maps to the same 409.
            dup = (
                session.query(ReadingHistory)
                .filter(
                    ReadingHistory.user_id == user.id,
                    ReadingHistory.edition_id == target_edition.id,
                    ReadingHistory.date_completed == final_date,
                    ReadingHistory.id != row.id,
                )
                .first()
            )
            if dup is not None:
                raise HTTPException(status_code=409, detail=collision_detail)

        if target_edition.id != row.edition_id:
            # Decide the async completion enqueue while the session is open (narrators is a
            # lazy relationship): missing ISBN, or an audiobook with no narrators yet. The
            # target_edition.narrators lazy-load is safe here precisely because nothing is
            # pending yet — it can't autoflush a premature UPDATE.
            needs_completion = target_edition.isbn_13 is None or (
                "audiobook" in (target_edition.format or "").lower() and not target_edition.narrators
            )
            work_id_str = str(target_edition.work_id)
            fmt_str = target_edition.format or ""

        # ONLY NOW mutate: scalar edits + the repoint. Every read above ran against final
        # values with the row untouched, so the flush below is the SINGLE UPDATE emission
        # point and its IntegrityError genuinely maps to the millisecond-race 409. Raising
        # inside the session context still rolls back EVERY field edit — a 409 must leave the
        # row exactly as it was.
        if "date_completed" in fields:
            row.date_completed = fields["date_completed"]
        if "rating" in fields:
            row.user_rating = fields["rating"]
        if "notes" in fields:
            row.user_notes = fields["notes"]
        if target_edition.id != row.edition_id:
            row.edition = target_edition
        try:
            session.flush()
        except IntegrityError as e:
            raise HTTPException(status_code=409, detail=collision_detail) from e
        if fields.get("rating") is not None:
            # GH #334: a rating answers an earlier "Don't remember, skip", whichever read of the
            # book it is on, so clearing the rating later puts the book back among the unrated.
            session.execute(
                history_reads.unskip_update(user.id, row.edition.work_id),
                execution_options={"synchronize_session": False},
            )
        (payload,) = _history_items(session, user.id, [row])

    # After commit: best-effort enqueue in the POST /books style — a Cloud Tasks failure
    # must never fail the edit (the completion sweep-of-one can be retriggered by any
    # later format edit; the entry itself is saved).
    enqueued = False
    if needs_completion:
        try:
            enqueued = enqueue_edition_completion(work_id_str, fmt_str, user_id=str(user.id))
        except Exception:  # noqa: BLE001 - enqueue is best-effort
            logger.exception("edition-completion enqueue failed for work %s", work_id_str)
    payload["enrichment_enqueued"] = enqueued
    return payload


@api_router.post("/history/{entry_id}/skip-rating")
def skip_rating(entry_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """The reader does not remember this entry's book well enough to rate it (GH #334): the rating
    screen leaves the book alone, on every device, until the reader asks for the skipped books
    or logs another read of it. No rating is changed. Repeating it is harmless."""
    with db_manager.get_session() as session:
        work_id = session.scalar(
            select(Edition.work_id)
            .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
            .where(ReadingHistory.id == entry_id, ReadingHistory.user_id == user.id)  # only mine (ADR-048)
        )
        if work_id is None:
            raise HTTPException(status_code=404, detail="history entry not found")
        session.execute(history_reads.skip_update(user.id, work_id), execution_options={"synchronize_session": False})
    return {"id": str(entry_id), "skipped": True}


@api_router.get("/works")
def get_works(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """Enriched catalog listing — the walking skeleton's payload (Lift 0)."""
    with db_manager.get_session() as session:
        # selectinload for the collections: joinedload + LIMIT mis-paginates
        # (the limit would apply to joined rows, not works).
        works = (
            session.query(Work)
            .options(
                selectinload(Work.contributors).joinedload(WorkContributor.author),
                selectinload(Work.tropes).joinedload(WorkTrope.trope),
            )
            .order_by(Work.title, Work.id)  # id tiebreaker: stable pages when titles collide
            .offset(offset)
            .limit(limit)
            .all()
        )

        # GH #72: a work lists its tags, one entry per tag, a field's tags together. An
        # untagged work lists none (ADR-087: tags are the only style data).
        tagged = style_reads.work_style_tags(session, [w.id for w in works])

        return [
            {
                "id": str(w.id),
                "title": w.title,
                "authors": [
                    c.author.name for c in w.contributors if c.role == "Author"
                ],  # ETL always writes role="Author"
                "publication_year": w.original_publication_year,
                "genres": w.genres or [],
                "moods": w.moods or [],
                "tropes": [wt.trope.name for wt in _ranked_tropes(w.tropes)],
                "styles": style_reads.style_entries(tagged.get(w.id, {})),
            }
            for w in works
        ]


# ---------------------------------------------------------------------------
# Chat endpoints (Lift 2)
# ---------------------------------------------------------------------------


async def _open_conversation(request: TurnRequest) -> ChatConversation:
    """Open the conversation for one turn on the backend its route names (seam: tests replace this)."""
    return await backend.open_backend(request)


@api_router.get("/conversations/current")
def get_current_conversation(user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """The active conversation, or a blank chat (`id` null) when the most recent one is
    dormant or expired (GH #264). `resumable` carries a dormant conversation the reader can
    continue, with its messages, so Continue needs no second request; it is null otherwise."""
    with as_user(user.id):
        view = transcript.current_conversation()
        resumable = None
        if view.resumable is not None:
            resumable = {
                "id": str(view.resumable.ctx.conversation_id),
                "last_active_at": view.resumable.last_active_at.isoformat(),
                "messages": transcript.messages_with_recommendations(view.resumable.ctx),
            }
        if view.active is None:
            return {"id": None, "messages": [], "resumable": resumable}
        messages = transcript.messages_with_recommendations(view.active)
    return {"id": str(view.active.conversation_id), "messages": messages, "resumable": resumable}


@api_router.post("/conversations")
def new_conversation(user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    with as_user(user.id):
        ctx = transcript.start_new_conversation()
    return {"id": str(ctx.conversation_id), "messages": ctx.history}


def _held(hold: routing.TurnHold | None) -> dict:
    """The stream's `hold` argument only for a turn that has one, so every other turn's call is what it was."""
    return {} if hold is None else {"hold": hold}


def _refuse_over_free_limit(user_id: UUID, **count: bool) -> None:
    """The free daily chat limit: a 429 before the stream exists (SSE cannot carry an HTTP 429)."""
    allowed, why = budgets.chat_turn_allowed(user_id, **count)
    if not allowed:
        raise HTTPException(status_code=429, detail={"code": "chat_quota", "message": why})


@api_router.post("/chat")
def chat(
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
    message: str = Body(..., embed=True),
    conversation_id: UUID | None = Body(None, embed=True),  # noqa: B008
    time_zone: str | None = Body(None, embed=True),
    standard_model: bool = Body(False, embed=True),
    standard_model_reason: str | None = Body(None, embed=True),
):
    """One chat turn as an SSE stream. `conversation_id` is the conversation the client is
    showing (GH #264); the turn goes there while it is the reader's most recent and not
    expired; into the reader's newest conversation when the id is an older one of theirs and
    the newest is active (`moved`); otherwise into a new conversation. The stream's first
    event says which. `time_zone` is the name of the client's zone, which gives the turn the
    reader's own date; without it, or with an unknown one, the turn has the server's.

    `standard_model` (GH #190, ADR-148): the reader of an account on the Claude allow-list pressed "Answer with the
    standard model" after a turn stopped with the kind in `standard_model_reason`; this turn runs on Gemini's route and
    its reply is stored with that kind (validated: anything else is stored as one fixed word). For any other account
    both fields change nothing."""
    max_chars = tiers.chat_message_max_chars()
    if len(message) > max_chars:
        raise HTTPException(
            status_code=422,
            detail={"code": "message_too_long", "message": f"Message too long (max {max_chars} characters)."},
        )
    own_keys = routing.own_keys_on()
    if not own_keys:
        # Today's order, byte for byte, while a reader's own key cannot be in use.
        _refuse_over_free_limit(user.id)
    # GH #190: Gemini for every reader unless the account is on the allow-list (empty by default). GH #192: first, while
    # CLAUDE_OWN_KEYS=enabled, a reader's own key switched on.
    choice = routing.web_route(user.id)
    if standard_model:
        choice = routing.chosen_standard(choice)
    if own_keys and choice.route.key_source != "reader":
        # The free limit for every route but the reader's own key (which never counts toward it), after routing.
        _refuse_over_free_limit(user.id, leave_out_own_key_turns=True)
    plan = turn.plan_turn(
        user.id,
        continue_conversation=conversation_id,
        today=reader_date.today_in(time_zone),
        route=choice.route,
        unavailable=choice.unavailable,
        chosen_standard=turn.chosen_reason(standard_model_reason) if choice.standard else None,
        stop_kind=choice.stop_kind,
    )
    # A turn on the reader's own key is counted under their cap by the stream, once it runs; None for any other turn.
    hold = routing.turn_hold(choice, user.id, plan.turn_id)
    prior = None
    if plan.ctx.moved:
        # The thread the turn was moved into, with its book rows, for the opening event. A failure
        # here costs only that view (the client shows this turn alone; a reload shows the thread).
        try:
            with as_user(user.id):
                prior = transcript.messages_with_recommendations(plan.ctx)
        except Exception:  # noqa: BLE001 - the budgets.chat_turn_allowed precedent
            logger.warning("could not load the thread a turn was moved into", exc_info=True)
    return StreamingResponse(
        stream.sse_turn(
            plan, message, user.id, open_conversation=_open_conversation, prior_messages=prior, **_held(hold)
        ),
        media_type="text/event-stream",
    )


# Registered after all @api_router routes are declared and before the SPA catch-all so
# every /api/* route takes precedence over the greedy /{full_path:path} fallback.
app.include_router(api_router)


# ---------------------------------------------------------------------------
# SPA static serving (Lift 2 Stage 4) — served same-origin from this container.
# Registered LAST so every API route above takes precedence over the catch-all.
# ---------------------------------------------------------------------------


def _spa_dir() -> str:
    return os.environ.get("SPA_DIST_DIR", "/app/static")


# Cache policy (2026-07-19 mobile stale-bundle incident): index.html names the hashed
# bundles, so it must ALWAYS revalidate — without an explicit Cache-Control, mobile
# browsers heuristically cache it and keep serving a stale shell after deploys (the
# ETag makes revalidation a cheap 304). Vite content-hashes everything under /assets/,
# so those are immutable; unhashed root files (favicons) revalidate like the shell.
_SHELL_CACHE = "no-cache"
_HASHED_ASSET_CACHE = "public, max-age=31536000, immutable"


def _spa_index() -> FileResponse:
    return FileResponse(os.path.join(_spa_dir(), "index.html"), headers={"Cache-Control": _SHELL_CACHE})


# Private authed API JSON must never sit in a browser/proxy cache. The SPA shell and
# static assets set their own Cache-Control (below), so this only stamps responses that
# declared none — i.e. all API JSON. (The #150 Accept-sniffing navigation rewrite is gone:
# with data routes under /api/*, a bare /history is not an API route and reaches the SPA
# catch-all naturally — #151.)
@app.middleware("http")
async def _api_no_store_cache(request: Request, call_next):
    response = await call_next(request)
    if "cache-control" not in response.headers:
        response.headers["cache-control"] = "no-store"
    return response


@app.get("/")
def spa_root():
    return _spa_index()


@app.get("/{full_path:path}")
def spa_catch_all(full_path: str):
    """Serve a real built file when one exists; otherwise return the SPA shell so
    client-side routes (e.g. /add, /history) resolve. A genuinely-missing asset (e.g. a
    bad /assets/* path) therefore also returns the shell (200), not a 404 — standard SPA
    catch-all behavior. The realpath check is a path-traversal guard: a candidate that
    escapes the dist dir falls back to the shell."""
    if full_path == "api" or full_path.startswith("api/"):
        # Every real /api route is registered above, so this is an API path that does not
        # exist (a retired route called by a tab still running an older bundle, say).
        # Answer it as an API would: JSON clients cannot parse the shell.
        raise HTTPException(status_code=404, detail="Not found.")
    root = os.path.realpath(_spa_dir())
    candidate = os.path.realpath(os.path.join(root, full_path))
    if (candidate == root or candidate.startswith(root + os.sep)) and os.path.isfile(candidate):
        hashed = candidate.startswith(os.path.join(root, "assets") + os.sep)
        cache = _HASHED_ASSET_CACHE if hashed else _SHELL_CACHE
        return FileResponse(candidate, headers={"Cache-Control": cache})
    return _spa_index()
