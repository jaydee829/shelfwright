"""The web-search fallback of the fast pass (GH #201 part 3, ADR-084).

Runs only when every catalog source (Hardcover, Google Books, Open Library) found nothing or
had every record thrown out by the record guard, and only when switched on. Then:

1. One grounded web search identifies the book from what the reader typed
   (`scouts/web_identify.py`), within a daily cap of its own and the shared grounded budget.
   Off, past the cap, over budget, or no provider that reports its searches: "not found".
2. Identified: the corrected title and author are looked up in the catalog first (the book
   may already be there under its real spelling), then the catalog sources are RETRIED with
   them. A record they accept becomes a normal book, through the same record guard (ADR-075).
3. The retry misses too: the book is created from the web record ONLY when it passes the
   verification bar, and is marked `works.metadata_source = 'web_search'`.
4. Anything else: "not found", as before.

A book is never created from what the reader typed alone: the stored names are always the
ones the search found, after a plausibility check against the typed ones.

Sessions: the cap is reserved in a short session, the model calls run with no session held
(GH #94), and the outcome is written in the caller's write session (`mark`), or in a short one
when nothing is written (`finish`). Every search, whatever its outcome, is a row of
`web_fallback_searches`; the cap counts them by UTC day, and a search that died mid-way stays
`pending` and still counts. A row is one grounded call: when the provider records no search
for the first question, ONE retry with an exact query takes a second slot, and the first row
is marked `retried`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy import text as sa_text

from agentic_librarian.core import budgets
from agentic_librarian.core.api_keys import gemini_api_key
from agentic_librarian.core.user_context import current_user_id
from agentic_librarian.db.models import WebFallbackSearch
from agentic_librarian.scouts import web_identify

logger = logging.getLogger(__name__)

MODE_ENV = "WEB_FALLBACK_MODE"
CAP_ENV = "WEB_FALLBACK_DAILY_CAP"
DEFAULT_DAILY_CAP = 25
WEB_SEARCH = "web_search"  # works.metadata_source
SOURCE_NAME = "WebSearch"

PENDING, NOT_IDENTIFIED, EXISTING, CORRECTED, CREATED, INSUFFICIENT, ERROR, RETRIED = (
    "pending",
    "not_identified",
    "existing",
    "corrected",
    "created",
    "insufficient",
    "error",
    "retried",
)
OUTCOMES = (PENDING, NOT_IDENTIFIED, EXISTING, CORRECTED, CREATED, INSUFFICIENT, ERROR, RETRIED)


def enabled() -> bool:
    """`WEB_FALLBACK_MODE=on`; anything else (unset by default) is off."""
    return (os.environ.get(MODE_ENV) or "off").strip().lower() == "on"


def daily_cap() -> int:
    """Searches allowed per UTC day; a missing or unreadable value is the default."""
    try:
        cap = int((os.environ.get(CAP_ENV) or "").strip())
    except ValueError:
        return DEFAULT_DAILY_CAP
    return max(cap, 0)


def _utc_day_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return datetime.combine(now.date(), time.min, tzinfo=UTC)


def reserve(db_manager) -> UUID | None:
    """Take one of today's searches: a `pending` row, or None when the cap is reached.

    Serialized by a transaction-scoped advisory lock on Postgres, so concurrent fast passes
    (the import queue runs five) cannot all see room for the last search."""
    cap = daily_cap()
    with db_manager.get_session() as session:
        if session.get_bind().dialect.name == "postgresql":
            session.execute(sa_text("SELECT pg_advisory_xact_lock(hashtext('web_fallback_daily_cap'))"))
        used = session.execute(
            select(func.count()).select_from(WebFallbackSearch).where(WebFallbackSearch.searched_at >= _utc_day_start())
        ).scalar_one()
        if used >= cap:
            return None
        row = WebFallbackSearch(outcome=PENDING)
        session.add(row)
        session.flush()
        return row.id


def mark(session, search_id: UUID | None, outcome: str, work_id: UUID | None = None) -> None:
    """Record a search's outcome in the caller's session (the one that writes the book)."""
    if search_id is None:
        return
    session.execute(
        update(WebFallbackSearch).where(WebFallbackSearch.id == search_id).values(outcome=outcome, work_id=work_id)
    )


def finish(db_manager, search_id: UUID | None, outcome: str, work_id: UUID | None = None) -> None:
    """Record an outcome in a short session of its own. Never raises: the search is spent."""
    try:
        with db_manager.get_session() as session:
            mark(session, search_id, outcome, work_id)
    except Exception:  # noqa: BLE001 - bookkeeping must not turn "not found" into a 500
        logger.exception("could not record web search %s as %s", search_id, outcome)


def default_searcher() -> web_identify.WebSearcher | None:
    """Gemini with search, or None when the backend cannot report what it searched (the
    Claude backend's search leaves no grounding record) or no key is configured."""
    if (os.environ.get("AGENT_BACKEND") or "adk").strip().lower() not in ("adk", ""):
        return None
    if not gemini_api_key():
        return None
    return web_identify.GeminiWebSearch()


@dataclass(frozen=True)
class Rescue:
    """What the fallback hands back to the fast pass.

    Either `existing_id` (the corrected names are a book already in the catalog) or `row` (a
    persist-ready row under `title` / `author`, the found names). `outcome` is what to record
    for `search_id` once the row is written: CORRECTED or CREATED."""

    title: str
    author: str
    search_id: UUID | None
    outcome: str
    row: dict | None = None
    existing_id: UUID | None = None


def web_row(found: web_identify.Identification, fmt: str) -> dict:
    """A persist-ready row from a verified web record: names, description, genres and year
    where found. No ISBN or page count: the search is never asked for either."""
    record = found.record
    return {
        "Title": record.title,
        "Author_1": record.author,
        "format": fmt,
        "skip_enrichment": False,
        "date_completed": None,
        "title": record.title,
        "contributors": [{"name": record.author, "role": "Author"}],
        "description": record.description or None,
        "genres": list(record.genres),
        "moods": [],
        "original_publication_year": record.year,
        "source_priority": [SOURCE_NAME],
        "write_fallback_tropes": False,
        "metadata_source": WEB_SEARCH,
    }


def rescue(
    title: str,
    author: str,
    fmt: str,
    *,
    db_manager,
    find_existing: Callable[[str, str], UUID | None],
    run_scouts: Callable[[str, str], dict | None],
    searcher: web_identify.WebSearcher | None = None,
) -> Rescue | None:
    """Try to find the book the catalog sources missed. None means "not found", as before.

    Args:
        title: The title the reader typed.
        author: The author the reader typed.
        fmt: The format, canonical.
        db_manager: For the cap and the bookkeeping (short sessions only).
        find_existing: A catalog lookup by (title, author), opening its own short session.
        run_scouts: The fast catalog tier for (title, author); a persist-ready row or None.
        searcher: The web search; the default provider when omitted.
    """
    if not enabled():
        return None
    allowed, why = budgets.enrichment_allowed(current_user_id.get())
    if not allowed:
        logger.info("web search skipped for %r: %s (GH #201)", title, why)
        return None
    try:
        searcher = searcher or default_searcher()
    except Exception:  # noqa: BLE001 - e.g. a mistyped GROUNDED_TRANSPORT: "not found", never a 500
        logger.exception("web search skipped for %r: the search provider could not be built (GH #201)", title)
        return None
    if searcher is None:
        logger.info("web search skipped for %r: no search provider that reports its searches (GH #201)", title)
        return None
    try:
        search_id = reserve(db_manager)
    except Exception:  # noqa: BLE001 - e.g. switched on before its migration: fail closed, never a 500
        logger.exception("web search skipped for %r: the daily cap could not be read (GH #201)", title)
        return None
    if search_id is None:
        logger.info("web search skipped for %r: today's cap of %d is reached (GH #201)", title, daily_cap())
        return None

    slots = [search_id]

    def retry_allowed() -> bool:
        # The retry is a second grounded call, so it takes a second cap slot (the cap counts
        # searches); no slot, or the slot cannot be read, means no retry.
        try:
            extra = reserve(db_manager)
        except Exception:  # noqa: BLE001 - fail closed: no retry, never a 500
            logger.exception("web search retry skipped for %r: the daily cap could not be read (GH #201)", title)
            return False
        if extra is None:
            return False
        slots.append(extra)
        return True

    try:
        found = web_identify.identify(title, author, searcher, retry_allowed=retry_allowed)
    except Exception:  # noqa: BLE001 - a failed search is "not found", recorded, never a 500
        logger.exception("web search failed for %r by %r (GH #201)", title, author)
        for slot in slots:
            finish(db_manager, slot, ERROR)
        return None
    if len(slots) == 2:
        # The first search was never recorded by the provider: its row says so, and the
        # retry's row carries the outcome from here on.
        finish(db_manager, slots[0], RETRIED)
        search_id = slots[1]
    if not found.identified:
        finish(db_manager, search_id, NOT_IDENTIFIED)
        return None

    corrected_title, corrected_author = found.record.title, found.record.author
    try:
        existing = find_existing(corrected_title, corrected_author)
    except Exception:  # noqa: BLE001 - the search is spent; a lookup failure is "not found", never a 500
        logger.exception("catalog lookup failed after the web search for %r (GH #201)", title)
        finish(db_manager, search_id, ERROR)
        return None
    if existing is not None:
        finish(db_manager, search_id, EXISTING, existing)
        return Rescue(corrected_title, corrected_author, search_id, EXISTING, existing_id=existing)

    unchanged = (_key(corrected_title), _key(corrected_author)) == (_key(title), _key(author))
    row = None
    if not unchanged:
        try:
            row = run_scouts(corrected_title, corrected_author)
        except Exception:  # noqa: BLE001 - a failed retry is a miss: the verification bar decides
            logger.exception("catalog retry failed for %r by %r (GH #201)", corrected_title, corrected_author)
    if row is not None:
        return Rescue(corrected_title, corrected_author, search_id, CORRECTED, row=row)
    if found.verified:
        return Rescue(corrected_title, corrected_author, search_id, CREATED, row=web_row(found, fmt))
    logger.info(
        "web search identified %r by %r for %r but it is not verified: %s (GH #201)",
        corrected_title,
        corrected_author,
        title,
        "; ".join(found.not_verified_because),
    )
    finish(db_manager, search_id, INSUFFICIENT)
    return None


def _key(text: str) -> str:
    return " ".join((text or "").casefold().split())
