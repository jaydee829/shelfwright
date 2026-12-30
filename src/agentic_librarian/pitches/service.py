"""Every rule about the Librarian's pitch log, the `suggestions` table (GH #163).

A `suggestions` row is one pitch of one work to one reader. `Suggested` = pitched, no
verdict; `Dismissed` = not for me; `Cleared` = a dismissal the reader took back while
another `Suggested` row for the work already existed (uq_suggestions_active allows one).
These three are the only statuses this module writes. `Read`, `Removed`, `Accepted` and
`Already Read` rows from earlier releases are read, never written.

INVARIANT: candidate search (both paths), the Librarian's tools and the API all take
their answer to "may this book be offered?" from `excluded_work_ids` / `block_reason`
here. The To Read list itself stays in toread/service.py; this module reads it and is
called by it (`toread.save` clears a dismissal) but never writes `to_read`.

Functions take an open Session and never commit. Every query is scoped to the user:
another reader's pitch id is PitchNotFound.

LOCKS: `dismiss`, `undismiss` and `clear_dismissal` row-lock the pitch rows they judge.
A Save and a Not for me tapped at the same moment therefore serialize: whichever commits
second sees the other's write (Save clears the dismissal; Not for me finds the book on
the list and refuses). Callers that also hold a To Read row lock take it BEFORE calling
in here (toread.save inserts its entry first), never after.

WHERE A ROW IS SHOWN (GH #293): `turn_id`, `turn_position` and `conversation_id` say which
reply shows the pitch. `record_pitch` writes them only when it inserts. A row that exists
keeps them, because the reply of the turn pitching it again is not stored yet and may never
be; `move_to_reply` writes them, called by chat/transcript.py in the transaction that
stores that reply. So a row is never left under a turn that has no reply while an earlier
reply showed it. A turn's own rules ("pitched in this turn?") are told which rows it pitched
again (`repitched`), since those rows still carry the earlier turn's id.

RESIDUAL: "latest verdict" is ordered by (suggested_at, id), as the design states. A
reader who dismisses an OLDER row while a newer `Suggested` row for the same work exists
is shown "Not for me" on that row, but the work is held back only by the newer row's
cooldown. New code creates such pairs only through the one-shot CLI path.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, NamedTuple, TypedDict
from uuid import UUID

from sqlalchemy import ScalarSelect, Select, Update, and_, case, exists, func, select, text, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, undefer

from agentic_librarian.db.get_or_create import advisory_xact_lock, insert_or_requery
from agentic_librarian.db.models import (
    DISMISS_ABOUT_KINDS,
    DISMISS_REASONS,
    TO_READ_ACTIVE_STATES,
    TROPE_APPROVED,
    Author,
    Conversation,
    Edition,
    Message,
    Narrator,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
    edition_narrators,
)
from agentic_librarian.enrichment.two_phase import (
    _normalize,
    _normalized_col,
    _same_title,
    _title_keys,
    _TitleKeys,
)
from agentic_librarian.scouts.record_guard import author_listed
from agentic_librarian.toread import service as toread

logger = logging.getLogger(__name__)

DEFAULT_PITCH_COOLDOWN_DAYS = 60

# Advisory-lock class of "one presenting call per reader at a time" (ADR-071); 137 is
# reserved (retired legacy styles, db/get_or_create.py). Held by the presenting tools and by
# `move_to_reply`, the writers that touch several of a reader's pitch rows at once.
PRESENT_LOCK_NAMESPACE = 163

# How long `move_to_reply` may wait for any one lock (the reader's presenting lock, then each
# pitch row). Storing a reply took no lock before GH #293, and a lock WAIT is not an error:
# without a limit, a presenting transaction that is slow or stuck in another tab, or in a
# tool thread a cancelled turn left running, would hold a finished reply back for as long as
# it lives. A presenting call holds its lock for a few short queries, so two seconds is far
# longer than a healthy wait and still short beside a model call. Past it the move is given
# up and the reply is stored without it (chat/transcript.py).
MOVE_LOCK_TIMEOUT_MS = 2000
LOCK_TIMEOUT_NOW = text("SELECT current_setting('lock_timeout')")
# is_local = true: SET LOCAL, so the setting cannot outlive the transaction.
SET_LOCK_TIMEOUT = text("SELECT set_config('lock_timeout', :value, true)")

MAX_BECAUSE_TROPES = 3
# Longer than any real title: a longer string is the model's prose, not a title to look up.
MAX_BECAUSE_TITLE_CHARS = 300

BecauseKind = Literal["loved", "read", "saved"]

# GH #372 (ADR-138): the optional reason of a Not for me. The migration that stores it, named by the startup guard's
# error and the tests that pin its place in the chain.
DISMISS_REASON_MIGRATION = "c5d6e7f8a9b0"
# The card's "something about this one" row: up to three story elements and two authors, the narrator, "Too long".
MAX_REASON_TROPES = 3
MAX_REASON_AUTHORS = 2
TOO_LONG = "Too long"
LENGTH_CHOICE: About = {"what": "length", "name": TOO_LONG}
# Longer than any real trope, author or narrator name: a longer string is not one of the book's.
MAX_ABOUT_NAME_CHARS = 300

UNKNOWN_REASON = "That is not one of the reasons on the card."
ABOUT_MISSING = "Say what it was about this book."
ABOUT_NOT_ALLOWED = "Only “something about this one” names a thing about the book."
ABOUT_BAD_SHAPE = "That is not something the card offers about a book."
ABOUT_NOT_ON_BOOK = "That is not one of this book’s story elements, authors or narrators."

ROW_STATES = ("none", "saved", "reading", "finished", "dismissed")

# What the app note tells the Librarian about each row state.
OUTCOMES = {
    "none": "no response yet",
    "saved": "saved to To Read",
    "reading": "reading now",
    "finished": "finished",
    "dismissed": "marked Not for me",
}


class PitchNotFound(Exception):  # noqa: N818 - name fixed by the plan
    """No pitch with that id belongs to this user."""


class PitchOnList(Exception):  # noqa: N818 - as above
    """The pitched book is on the reader's To Read list, so it cannot be dismissed."""


class PitchNotDismissed(Exception):  # noqa: N818 - as above
    """A reason was given for a pitch row that is not a Not for me (an Undo, a Save or the Librarian came first)."""


class ReasonRefused(ValueError):  # noqa: N818 - as above
    """A reason the card does not offer, or a thing that is not on the book. The message is a sentence for the reader."""


class About(TypedDict):
    """What "something about this one" was: `what` one of DISMISS_ABOUT_KINDS, `name` as the catalog spells it."""

    what: str
    name: str


class RecItem(TypedDict):
    """One book row under a chat reply."""

    pitch_id: str
    work_id: str
    title: str
    authors: list[str]
    state: str
    entry_id: str | None
    # ISO date the reader last finished this book (or a duplicate work of it) on or before the
    # day it was pitched, judged when the row is read; the row then shows it as a re-read
    # (GH #282). None when they had not: a book finished after the pitch was new when offered.
    finished_on: str | None
    # GH #372: the reason of a row shown as Not for me (`reason_of`), None for no reason given or another state; and
    # the card's "something about this one" choices (`reason_choices`), [] unless the row is shown as Not for me.
    reason: dict | None
    reason_choices: list[About]


def _now() -> datetime:
    return datetime.now(UTC)


def pitch_cooldown_days() -> int:
    """Days a pitched book stays out of fresh candidates. `PITCH_COOLDOWN_DAYS`, read per
    call; invalid or non-positive falls back to 60. To change it in prod, add it to the
    env list in deploy.yml: the deploy replaces the service's whole env, so a value set
    by hand on Cloud Run lasts only until the next deploy."""
    raw = os.environ.get("PITCH_COOLDOWN_DAYS", "")
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_PITCH_COOLDOWN_DAYS
    return value if value > 0 else DEFAULT_PITCH_COOLDOWN_DAYS


# --- the exclusion rule -------------------------------------------------------------------


def _latest_dismissed_select(user_id: UUID, work_id: UUID | None = None) -> Select:
    """Works whose LATEST pitch row for the user, by (suggested_at, id), is 'Dismissed'.
    A dismissal has no expiry; a newer row of any status supersedes it."""
    newer = aliased(Suggestions)
    stmt = select(Suggestions.work_id).where(
        Suggestions.user_id == user_id,
        Suggestions.status == "Dismissed",
        ~exists().where(
            newer.user_id == Suggestions.user_id,
            newer.work_id == Suggestions.work_id,
            tuple_(newer.suggested_at, newer.id) > tuple_(Suggestions.suggested_at, Suggestions.id),
        ),
    )
    if work_id is not None:
        stmt = stmt.where(Suggestions.work_id == work_id)
    return stmt


def _cooling_select(user_id: UUID, cutoff: datetime, work_id: UUID | None = None) -> Select:
    """(work_id, turn_id, id) of the user's 'Suggested' rows pitched at or after `cutoff`."""
    stmt = select(Suggestions.work_id, Suggestions.turn_id, Suggestions.id).where(
        Suggestions.user_id == user_id,
        Suggestions.status == "Suggested",
        Suggestions.suggested_at >= cutoff,
    )
    if work_id is not None:
        stmt = stmt.where(Suggestions.work_id == work_id)
    return stmt


def _cutoff(now: datetime | None) -> datetime:
    return (now or _now()) - timedelta(days=pitch_cooldown_days())


def dismissed_work_ids(session: Session, *, user_id: UUID) -> set[UUID]:
    """Works whose latest verdict from the user is Not for me (no expiry)."""
    return set(session.execute(_latest_dismissed_select(user_id)).scalars())


def dismissed_books_select(user_id: UUID, limit: int) -> Select:
    """(title, genres, reason, about) of the books whose latest verdict is Not for me, the last ones first.

    A book marked "I've read it" is left out before the limit (GH #372): it stays out of suggestions, but it says
    nothing against similar books, so it takes none of the places.
    """
    return (
        _latest_dismissed_select(user_id)
        .where(Suggestions.dismiss_reason.is_distinct_from("read_elsewhere"))
        .join(Work, Work.id == Suggestions.work_id)
        .with_only_columns(Work.title, Work.genres, Suggestions.dismiss_reason, Suggestions.dismiss_about)
        .order_by(Suggestions.suggested_at.desc(), Suggestions.id.desc())
        .limit(limit)
    )


def cooling_work_ids(session: Session, *, user_id: UUID, now: datetime | None = None) -> set[UUID]:
    """Works pitched to the user within the cooldown and still without a verdict."""
    return {wid for wid, _turn, _id in session.execute(_cooling_select(user_id, _cutoff(now)))}


def excluded_work_ids(session: Session, *, user_id: UUID, now: datetime | None = None) -> set[UUID]:
    """Works that must not be offered to the user as fresh candidates: on their To Read
    list (saved or reading), dismissed (latest verdict, no expiry), or pitched within the
    cooldown. A book removed from the list is neutral: only its cooldown, if any, applies."""
    dismissed = dismissed_work_ids(session, user_id=user_id)
    cooling = cooling_work_ids(session, user_id=user_id, now=now)
    return toread.active_work_ids(session, user_id=user_id) | dismissed | cooling


def _latest_status_select(user_id: UUID, work_id: UUID) -> Select:
    """The status of the user's LATEST pitch row for a work, by (suggested_at, id): the
    order `_latest_dismissed_select` and `clear_dismissal` judge "latest" by."""
    return (
        select(Suggestions.status)
        .where(Suggestions.user_id == user_id, Suggestions.work_id == work_id)
        .order_by(Suggestions.suggested_at.desc(), Suggestions.id.desc())
        .limit(1)
    )


def _latest_is_dismissed(session: Session, user_id: UUID, work_id: UUID, *, lock: bool = False) -> bool:
    stmt = _latest_status_select(user_id, work_id)
    if lock:
        stmt = stmt.with_for_update()
    row = session.execute(stmt).first()
    return row is not None and row[0] == "Dismissed"


def dismissal_holds(session: Session, *, user_id: UUID, work_id: UUID, lock: bool = False) -> bool:
    """Whether the reader's Not for me holds this work back: the hold `block_reason`
    reports as "dismissed" (their latest pitch row for it is 'Dismissed', and it is not on
    their To Read list).

    Args:
        session: An open session.
        user_id: The reader.
        work_id: The work.
        lock: Read the latest pitch row FOR UPDATE, whatever its status, and hold it for
            the rest of the transaction. A caller that decides on the answer and then calls
            `clear_dismissal` passes it: `dismiss` locks the same row, so a Not for me
            given after this read waits for the caller's commit instead of landing in
            between and being taken back unjudged. A work with no pitch row locks nothing:
            the app inserts pitch rows only as 'Suggested' (`record_pitch`, `log_suggestion`),
            so no Not for me can appear on a row this read did not see.
    """
    # The pitch row first, so the lock is taken before anything is decided.
    if not _latest_is_dismissed(session, user_id, work_id, lock=lock):
        return False
    return toread.active_entry(session, user_id=user_id, work_id=work_id) is None


def block_reason(
    session: Session,
    *,
    user_id: UUID,
    work_id: UUID,
    turn_id: UUID | None = None,
    repitched: Collection[UUID] = (),
    now: datetime | None = None,
) -> Literal["dismissed", "cooldown"] | None:
    """Why the Librarian may not present this work right now, or None when it may.

    A book on the reader's list may always be presented (the row shows its list state).
    A pitch made earlier in THIS turn is not inside its own cooldown: a second
    present_recommendations call in one turn (a retry) must not be refused.

    Args:
        session: An open session.
        user_id: The reader.
        work_id: The work the Librarian wants to present.
        turn_id: The running turn, if any.
        repitched: Ids of the pitch rows this turn pitched again. They still carry the
            earlier reply's turn id (`move_to_reply`), so `turn_id` alone would not show
            that they were pitched in this turn. Ignored without a turn.
        now: The time to judge the cooldown against; the current time when omitted.
    """
    if toread.active_entry(session, user_id=user_id, work_id=work_id) is not None:
        return None
    if _latest_is_dismissed(session, user_id, work_id):
        return "dismissed"
    for _wid, row_turn, pitch_id in session.execute(_cooling_select(user_id, _cutoff(now), work_id)):
        if turn_id is not None and (row_turn == turn_id or pitch_id in repitched):
            continue
        return "cooldown"
    return None


# --- what the reader has finished (#193, GH #282) ---------------------------------------------
#
# One matcher for "has this reader finished this book?", used by present_recommendations to
# refuse a recent read and by the chat rows to mark a re-read.


def reread_eligibility(date_completed: date, today: date | None = None) -> tuple[bool, float]:
    """The re-read rule in ONE place: a finished book becomes re-read-eligible more than
    2.0 years after completion. Returns (is_re_read_candidate, years_since_completion).
    `today` defaults to the real date; the eval suite passes its own."""
    years_since = ((today or date.today()) - date_completed).days / 365.25
    return years_since > 2.0, years_since


def _author_names(work: type[Work]) -> ScalarSelect:
    """A correlated subquery for one work's author names.

    Args:
        work: The (aliased) `Work` entity whose contributors are collected.

    Returns:
        A scalar subquery yielding the names as one array (NULL when the work has no
        author rows), so the names ride in the same statement as the history lookup.
    """
    return (
        select(func.array_agg(Author.name))
        .select_from(WorkContributor)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id == work.id)
        .scalar_subquery()
    )


def completions_select(user_id: UUID, work_ids: list[UUID]) -> Select:
    """For each given work, every work of the same normalized title that this reader has
    finished (the work itself included) with all its completion dates and both works'
    author names. History rows are per edition, so a work counts as read when any of its
    editions was finished. Whether a same-title work is the same book is decided by
    `completion_dates`, which compares the authors."""
    pick = aliased(Work)
    read = aliased(Work)
    return (
        select(
            pick.id,
            read.id,
            func.array_agg(ReadingHistory.date_completed),
            _author_names(pick),
            _author_names(read),
        )
        .select_from(pick)
        .join(read, _normalized_col(read.title) == _normalized_col(pick.title))
        .join(Edition, Edition.work_id == read.id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id, pick.id.in_(work_ids))
        .group_by(pick.id, read.id)
    )


def completion_dates(session: Session, user_id: UUID, work_ids: list[UUID]) -> dict[UUID, list[date]]:
    """{work_id: every date this reader finished it, ascending} for the works they have
    finished; one query.

    A work counts as finished when the reader finished it or another work with the same
    normalized title that shares an author with it: the catalog can hold one book twice
    (the author spelled "James S.A. Corey" and "James S. A. Corey"), and the model may
    present the copy the reader has no history on. Same title with no author in common is
    a different book. Authors are compared as the scouts compare them (`author_listed`)."""
    if not work_ids:
        return {}
    found: dict[UUID, set[date]] = {}
    for pick_id, read_id, finished, pick_authors, read_authors in session.execute(
        completions_select(user_id, work_ids)
    ).all():
        same_book = pick_id == read_id or any(author_listed(name, read_authors or []) for name in (pick_authors or []))
        if same_book:
            found.setdefault(pick_id, set()).update(finished or [])
    return {work_id: sorted(days) for work_id, days in found.items() if days}


def latest_completions(session: Session, user_id: UUID, work_ids: list[UUID]) -> dict[UUID, date]:
    """{work_id: latest date_completed} for the works this reader has finished, by
    `completion_dates`; one query."""
    return {work_id: days[-1] for work_id, days in completion_dates(session, user_id, work_ids).items()}


def latest_on_or_before(days: Iterable[date], day: date) -> date | None:
    """The latest of `days` that is on or before `day`; None when there is none."""
    return max((d for d in days if d <= day), default=None)


def _finished_by_pitch(history: dict[UUID, list[date]], pitch: Suggestions) -> str | None:
    """The reader's latest finish of the pitched book on or before the day it was pitched
    (GH #282): a book finished after the pitch was new when it was offered."""
    days = history.get(pitch.work_id)
    if not days:
        return None
    finished = latest_on_or_before(days, pitch.suggested_at.astimezone(UTC).date())
    return finished.isoformat() if finished is not None else None


# --- "why this rec" (GH #68) ----------------------------------------------------------------
#
# `because_tropes` and `because_title` are the Librarian's own account of a pitch. They are
# checked for EXISTENCE only (the trope is on the work; the title is in this reader's
# history or on their To Read list, by the catalog lookup's title rule), never for truth. A value that fails the check is dropped; the pick is never
# refused over it.


class HistoryTitle(NamedTuple):
    """A title that can be a pick's reason, as `history_titles` found it: a book in the
    reader's history (`saved` False, `rating` their latest) or, failing that, one on their
    To Read list (`saved` True, no rating)."""

    work_id: UUID | None
    title: str
    rating: int | None
    saved: bool = False


def because_kind(rating: int | None) -> BecauseKind | None:
    """How the "because" line is worded for a book the reader rated `rating` (owner
    decision 2026-12-10): 4 or 5 stars "loved"; unrated or 3 stars "read" (many imported
    books carry no rating); 1 or 2 stars no line at all."""
    if rating is None or rating == 3:
        return "read"
    return "loved" if rating >= 4 else None


def match_because_tropes(given: Any, on_work: Iterable[str]) -> list[str] | None:
    """The model's trope names that are tropes of the work, as the catalog spells them:
    matched ignoring case and spacing, de-duplicated, in the order given, at most
    MAX_BECAUSE_TROPES. None (never an empty list) when nothing survives or `given` is not
    a list; a non-string inside the list is skipped."""
    if not isinstance(given, list):
        return None
    catalog: dict[str, str] = {}
    for name in on_work:
        catalog.setdefault(_normalize(name), name)
    kept: list[str] = []
    for raw in given:
        name = catalog.get(_normalize(raw)) if isinstance(raw, str) else None
        if name is not None and name not in kept:
            kept.append(name)
    return kept[:MAX_BECAUSE_TROPES] or None


def _is_lookup_text(value: Any) -> bool:
    """Whether a model-supplied title can be sent to the database at all. A NUL or a lone
    surrogate makes the driver raise, which would fail the whole presenting call instead of
    dropping one field."""
    if not isinstance(value, str) or len(value) > MAX_BECAUSE_TITLE_CHARS or "\x00" in value:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def supplies_because(because_tropes: Any, because_title: Any) -> bool:
    """Whether a pick sent any reason worth judging: a non-blank trope name or a non-blank
    title. Blank strings and wrong shapes count as sending nothing, so a same-turn retry
    carrying them does not wipe the reasons already stored (`record_pitch`)."""
    has_trope = isinstance(because_tropes, list) and any(isinstance(t, str) and t.strip() for t in because_tropes)
    return has_trope or (isinstance(because_title, str) and bool(because_title.strip()))


def reader_reads_select(user_id: UUID) -> Select:
    """(work id, title, rating) of every read in one reader's history, newest read first.
    Column-explicit; the reader is the only filter (see `history_titles` for why no title is)."""
    return (
        select(Work.id, Work.title, ReadingHistory.user_rating)
        .join(Edition, Edition.work_id == Work.id)
        .join(ReadingHistory, ReadingHistory.edition_id == Edition.id)
        .where(ReadingHistory.user_id == user_id)
        .order_by(ReadingHistory.date_completed.desc(), ReadingHistory.id)
    )


def reader_list_select(user_id: UUID) -> Select:
    """(work id, title) of one reader's To Read entries that are saved or being read, most
    recently saved first."""
    return (
        select(Work.id, Work.title)
        .join(ToRead, ToRead.work_id == Work.id)
        .where(ToRead.user_id == user_id, ToRead.state.in_(TO_READ_ACTIVE_STATES))
        .order_by(ToRead.created_at.desc(), ToRead.id)
    )


def _rows_titled(wanted: Mapping[str, _TitleKeys], rows: Iterable[Any]) -> dict[str, list[Any]]:
    """For each wanted title, the rows (work id, title, ...) whose title is that book by the
    lookup's title rule (`two_phase._same_title`), in the order given. Rows that match in
    full, when there are any, and only then those that match once a label is dropped: a bare
    title beside a bare copy and two volumes names the bare copy.

    Two titles the rule takes for one book always share a folded form (the property the
    creation lock rests on), so rows are indexed by form and the rule runs on candidates only.
    """
    rows = list(rows)
    keyed: list[_TitleKeys] = []
    by_form: dict[str, list[int]] = {}
    seen: dict[str, _TitleKeys] = {}
    for index, row in enumerate(rows):
        keys = seen.get(row[1])
        if keys is None:
            keys = seen.setdefault(row[1], _title_keys(row[1]))
        keyed.append(keys)
        for form in keys.forms():
            by_form.setdefault(form, []).append(index)
    found: dict[str, list[Any]] = {}
    for key, want in wanted.items():
        candidates = sorted({index for form in want.forms() for index in by_form.get(form, ())})
        same = [index for index in candidates if _same_title(keyed[index], want)]
        chosen = [index for index in same if keyed[index].full == want.full] or same
        if chosen:
            found[key] = [rows[index] for index in chosen]
    return found


def history_titles(session: Session, *, user_id: UUID, titles: Iterable[Any]) -> dict[str, HistoryTitle]:
    """Which of `titles` are books this reader has read, or failing that has on their To
    Read list (saved or being read), keyed by normalized title AS GIVEN. One query however
    many titles, plus one more for those not found in history.

    A title is that of a reader's book by the catalog lookup's title rule (GH #285;
    `two_phase._same_title`): equal in full by the lookup's fold, or equal once a Goodreads
    series label is dropped. So a reason stored as "Fourth Wing" names the read stored as
    "Fourth Wing (The Empyrean, #1)", and the other way round; "Mistborn" does not name
    "Mistborn: Secret History". Because the rule is the lookup's own function, everything it
    sets aside is set aside here: accents, apostrophes, punctuation, "&" for "and" and one
    leading English article ("Martian" names "The Martian", which was a miss when titles
    were compared by case and whitespace only), and its kind-of-book labels ("X" names "X: A
    Novel"), with that rule's residuals. The title returned is the catalog's.

    History decides whenever the book is in it, so a book both read and saved is judged by
    its rating. Only a title not in history is looked up on the list (owner decision
    2026-12-16); when two saved works match a title, the most recently saved one is named.

    The rating is the reader's LATEST rating: that of their most recent read that carries
    one, so an unrated re-read does not hide an earlier five stars. When two catalog works
    match a title alike, their reads are judged together and the most recently read one is
    named.

    Residuals: the rule is applied in Python, so each call reads (work id, title, rating) of
    the reader's whole history, and of their list when a title is not in history, instead of
    the rows of the titles asked for. A bare title with no bare copy in history names any
    volume carrying it ("Hollow Tide" beside "Hollow Tide (Marrow Coast, #1)" and "(..., #2)":
    the two are judged together).
    """
    wanted = [title for title in titles if _is_lookup_text(title) and title.strip()]
    if not wanted:
        return {}
    return titles_among(
        wanted,
        session.execute(reader_reads_select(user_id)),
        lambda: session.execute(reader_list_select(user_id)),
    )


def titles_among(
    titles: Iterable[Any], reads: Iterable[Any], on_list: Callable[[], Iterable[Any]]
) -> dict[str, HistoryTitle]:
    """`history_titles` over rows already read: the one decision about which book a title names for a reader. The
    retitle tool asks it with the titles as they will be (etl/retitle.py).

    Args:
        titles: The titles to look for.
        reads: One reader's reads, as `reader_reads_select` returns them.
        on_list: Gives their To Read rows, as `reader_list_select` returns them; called only for a title that is in no read.
    """
    wanted = {_normalize(t): _title_keys(t) for t in titles if _is_lookup_text(t)}
    wanted.pop("", None)
    found: dict[str, HistoryTitle] = {}
    for key, rows in _rows_titled(wanted, reads).items():
        work_id, title, _rating = rows[0]
        found[key] = HistoryTitle(work_id, title, next((r for _id, _title, r in rows if r is not None), None))
    unread = {key: keys for key, keys in wanted.items() if key not in found}
    if unread:
        for key, listed in _rows_titled(unread, on_list()).items():
            work_id, title = listed[0]
            found[key] = HistoryTitle(work_id, title, None, saved=True)
    return found


def because_line(hits: dict[str, HistoryTitle], stored_title: Any) -> tuple[str | None, BecauseKind | None]:
    """(title, kind) of the "because" line for a pitch's stored `because_title`, judged
    against the reader's history as it is NOW (`hits` from `history_titles`). Both are
    None when the book has left their history (or their list, if it was only saved) or they
    have since rated it 1 or 2."""
    hit = hits.get(_normalize(stored_title)) if isinstance(stored_title, str) else None
    kind = ("saved" if hit.saved else because_kind(hit.rating)) if hit else None
    return (hit.title, kind) if hit and kind else (None, None)


def validate_because(
    session: Session,
    *,
    user_id: UUID,
    work_id: UUID,
    because_tropes: Any,
    because_title: Any,
) -> tuple[list[str] | None, str | None]:
    """What survives of a pick's `because_*` fields, in the form that is stored.

    Returns:
        (tropes, title). Tropes as `match_because_tropes` against the work's tropes. The
        title as the catalog spells it, when it is in this reader's history (their latest
        rating of it not 1 or 2 stars) or, if not in history, on their To Read list, and it
        is not the pitched book itself; else None.
    """
    tropes = None
    if isinstance(because_tropes, list) and because_tropes:
        on_work = session.execute(
            select(Trope.name)
            .join(WorkTrope, WorkTrope.trope_id == Trope.id)
            .where(WorkTrope.work_id == work_id, Trope.status == TROPE_APPROVED)
        ).scalars()
        tropes = match_because_tropes(because_tropes, on_work)
    title = None
    if isinstance(because_title, str) and because_title.strip():
        hits = history_titles(session, user_id=user_id, titles=[because_title])
        hit = hits.get(_normalize(because_title))
        if hit is not None and hit.work_id != work_id:
            title, _kind = because_line(hits, because_title)
    return tropes, title


# --- writes -------------------------------------------------------------------------------


def _suggested_row(session: Session, user_id: UUID, work_id: UUID) -> Suggestions | None:
    return session.execute(
        select(Suggestions).where(
            Suggestions.user_id == user_id,
            Suggestions.work_id == work_id,
            Suggestions.status == "Suggested",
        )
    ).scalar_one_or_none()


def record_pitch(
    session: Session,
    *,
    user_id: UUID,
    work_id: UUID,
    justification: str | None,
    conversation_id: UUID | None,
    turn_id: UUID | None,
    turn_position: int | None,
    context: str = "chat",
    now: datetime | None = None,
    because_tropes: list[str] | None = None,
    because_title: str | None = None,
    because_supplied: bool = True,
    repitched: Collection[UUID] = (),
) -> tuple[Suggestions, bool]:
    """Record that the Librarian pitched a work. One 'Suggested' row per (user, work): a
    re-pitch refreshes it (`suggested_at`, and `justification` when one is given) instead
    of inserting.

    A re-pitch does NOT move the row (GH #293): `turn_id`, `turn_position` and
    `conversation_id` are written on insert only. The row stays under the reply that shows
    it until the reply of the turn pitching it again is stored; the caller notes the move
    (`turn_context.pending_moves`) and `move_to_reply` makes it. `repitched` is that
    note's pitch ids: a row in it was pitched again earlier in THIS turn, which its own
    `turn_id` cannot say.

    `because_tropes` / `because_title` (already through `validate_because`) follow the
    latest pitch: a re-pitch through this function REPLACES both, with NULL when it has
    none, so the reasons of an older pitch do not outlive it. The one exception is a retry
    inside the same turn that supplied neither field (`because_supplied=False`, the call
    the model makes to shorten a refused justification): that is the same pitch, and its
    reasons are kept. RESIDUALS: without a turn context (the Claude backend) there is no
    "same turn", so that retry clears them; and the justification is replaced only when a
    new one is given, so reasons and justification can come from different calls.

    Callers decide whether the pitch is allowed (`block_reason`); this only records it.

    Returns:
        (row, created).
    """
    when = now or _now()

    def _requery() -> Suggestions | None:
        return _suggested_row(session, user_id, work_id)

    row = _requery()
    created = False
    if row is None:
        row, created = insert_or_requery(
            session,
            Suggestions(
                user_id=user_id,
                work_id=work_id,
                status="Suggested",
                context=context,
                justification=justification,
                conversation_id=conversation_id,
                turn_id=turn_id,
                turn_position=turn_position,
                suggested_at=when,
                because_tropes=because_tropes or None,
                because_title=because_title,
            ),
            _requery,
        )
    if not created:
        same_turn = turn_id is not None and (row.turn_id == turn_id or row.id in repitched)
        if because_supplied or not same_turn:
            row.because_tropes = because_tropes or None
            row.because_title = because_title
        row.suggested_at = when
        if justification is not None:
            row.justification = justification
        session.flush()
    return row, created


def _move_stmt(user_id: UUID, pitch_id: UUID, *, conversation_id: UUID, turn_id: UUID, position: int | None) -> Update:
    """Put one of the user's pitch rows under a reply. Another reader's id matches nothing."""
    return (
        update(Suggestions)
        .where(Suggestions.id == pitch_id, Suggestions.user_id == user_id)
        .values(conversation_id=conversation_id, turn_id=turn_id, turn_position=position)
        # No pitch row is loaded in the session that stores a reply, so there is nothing to
        # keep in step.
        .execution_options(synchronize_session=False)
    )


def move_to_reply(
    session: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    turn_id: UUID,
    positions: Mapping[UUID, int | None],
) -> None:
    """Put the pitch rows a turn pitched again under that turn's reply (GH #293).

    Call it in the transaction that stores the reply, and only there: a row then never
    moves unless the reply it moves to is stored, so a turn that never stores a reply never
    takes a card away from the reply that showed it. A row moves whatever its status is by
    now: a book the reader dismissed while the turn ran moves as a dismissed row, as it
    would have before.

    Takes the reader's presenting lock first. This and a presenting call in another tab
    both write several pitch rows, and could otherwise take them in opposite orders.

    On Postgres no lock is waited for longer than `MOVE_LOCK_TIMEOUT_MS`; past it the
    statement raises (SQLSTATE 55P03). CALL IT INSIDE A SAVEPOINT when the transaction must
    survive that: rolling back to the savepoint also takes the timeout setting back. On
    success the setting the transaction had before is put back here, because SET LOCAL lasts
    to the end of the transaction, not of the savepoint, and whatever the caller does next
    must not inherit a two-second limit. The manual names "a table, index, row, or other
    database object" for `lock_timeout` and does not name advisory locks; that it cancels
    the wait for one is pinned by a db_integration test on Postgres 16, the version prod
    runs (test_transcript_store.py).

    A noted row that no longer matches (deleted by a works merge, or not this reader's)
    moves nothing; that is logged, since the reply then names a book whose card stayed.

    Args:
        session: The session that stores the reply; not committed here.
        user_id: The reader. Only their own pitch rows move.
        conversation_id: The conversation the reply is stored in.
        turn_id: The turn whose reply is being stored.
        positions: `{pitch id: position under the reply}`, as the presenting tools noted
            them (`turn_context.pending_moves`). Empty: nothing is executed.
    """
    if not positions:
        return
    bounded = session.get_bind().dialect.name == "postgresql"
    if bounded:
        before = session.execute(LOCK_TIMEOUT_NOW).scalar()
        session.execute(SET_LOCK_TIMEOUT, {"value": f"{MOVE_LOCK_TIMEOUT_MS}ms"})
    advisory_xact_lock(session, PRESENT_LOCK_NAMESPACE, str(user_id))
    moved = 0
    for pitch_id, position in positions.items():
        result = session.execute(
            _move_stmt(user_id, pitch_id, conversation_id=conversation_id, turn_id=turn_id, position=position)
        )
        moved += result.rowcount
    if bounded:
        # Not in a `finally`: after an error nothing can run in this transaction, and the
        # rollback (to the caller's savepoint, or of everything) restores the setting.
        session.execute(SET_LOCK_TIMEOUT, {"value": before})
    if moved < len(positions):
        logger.warning(
            "moved %d of the %d re-pitched rows noted for the reply of turn %s", moved, len(positions), turn_id
        )


def _take_back(session: Session, row: Suggestions, when: datetime) -> None:
    """Reverse a dismissal on `row`: back to 'Suggested', or to the inert 'Cleared' when
    the reader already has another 'Suggested' row for the work. The savepoint turns a
    concurrent insert of such a row (which trips uq_suggestions_active at flush) into
    'Cleared' rather than an error.

    The reason of the Not for me goes with it, in the same UPDATE (GH #372): `undismiss`,
    `clear_dismissal` and every caller of them (Save, Add a book, an import, the Librarian
    lifting it) take it back here, so a later Not for me starts with no reason. The
    database refuses a reason on any row that is not 'Dismissed'
    (ck_suggestions_dismiss_reason_only_dismissed), so a path that forgot this would fail.
    """
    other = session.execute(
        select(Suggestions.id).where(
            Suggestions.user_id == row.user_id,
            Suggestions.work_id == row.work_id,
            Suggestions.status == "Suggested",
            Suggestions.id != row.id,
        )
    ).first()
    if other is None:
        try:
            with session.begin_nested():
                _set_verdict(row, "Suggested", when)
                session.flush()
            return
        except IntegrityError:
            session.refresh(row)
    _set_verdict(row, "Cleared", when)
    session.flush()


def _set_verdict(row: Suggestions, status: str, when: datetime) -> None:
    # Assigned even when not loaded (the columns are deferred): an assignment is always written.
    row.status = status
    row.verdict_at = when
    row.dismiss_reason = None
    row.dismiss_about = None


def clear_dismissal(session: Session, *, user_id: UUID, work_id: UUID, now: datetime | None = None) -> bool:
    """The reader chose to keep this book (Save, Add a book, an import, asking the
    Librarian for it): if their latest verdict on it is a dismissal, take it back.

    Returns:
        Whether a dismissal was cleared.
    """
    latest = (
        session.execute(
            select(Suggestions)
            .where(Suggestions.user_id == user_id, Suggestions.work_id == work_id)
            .order_by(Suggestions.suggested_at.desc(), Suggestions.id.desc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        .scalars()
        .first()
    )
    if latest is None or latest.status != "Dismissed":
        return False
    _take_back(session, latest, now or _now())
    return True


def _get(session: Session, *, user_id: UUID, pitch_id: UUID) -> Suggestions:
    row = session.execute(
        select(Suggestions)
        .where(Suggestions.id == pitch_id, Suggestions.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise PitchNotFound(str(pitch_id))
    return row


def get_pitch(session: Session, *, user_id: UUID, pitch_id: UUID) -> Suggestions:
    """The user's pitch row (not locked).

    Raises:
        PitchNotFound: Not this user's pitch.
    """
    row = session.execute(
        select(Suggestions).where(Suggestions.id == pitch_id, Suggestions.user_id == user_id)
    ).scalar_one_or_none()
    if row is None:
        raise PitchNotFound(str(pitch_id))
    return row


def dismiss(session: Session, *, user_id: UUID, pitch_id: UUID, now: datetime | None = None) -> Suggestions:
    """Not for me. Any status but 'Dismissed' becomes 'Dismissed'; already dismissed is a
    no-op. Writes nothing else: no history, no list change.

    Raises:
        PitchNotFound: Not this user's pitch.
        PitchOnList: The book is on the reader's list; nothing is changed.
    """
    row = _get(session, user_id=user_id, pitch_id=pitch_id)
    if toread.active_entry(session, user_id=user_id, work_id=row.work_id) is not None:
        raise PitchOnList(str(pitch_id))
    if row.status != "Dismissed":
        row.status = "Dismissed"
        row.verdict_at = now or _now()
        session.flush()
    return row


def undismiss(session: Session, *, user_id: UUID, pitch_id: UUID, now: datetime | None = None) -> Suggestions:
    """Undo a Not for me on this row (the `clear_dismissal` rule). A row that is not
    dismissed is left as it is.

    Raises:
        PitchNotFound: Not this user's pitch.
    """
    row = _get(session, user_id=user_id, pitch_id=pitch_id)
    if row.status == "Dismissed":
        _take_back(session, row, now or _now())
    return row


# --- the reason of a Not for me (GH #372, ADR-138) -----------------------------------------------
#
# One optional reason per Not for me, stored on the dismissed row itself: 'kind' (not my kind of
# book), 'one_thing' (something about this one, with what it was) or 'read_elsewhere' (I've read it).
# It counts only while the row is 'Dismissed'; every take-back clears it (`_take_back`). Giving one
# changes neither the verdict nor its time: the book was already turned down.


class BookThings(NamedTuple):
    """What "something about this one" can name on one book, as the catalog spells it.

    Attributes:
        tropes: Its approved tropes, most relevant first (then by name).
        authors: Its authors (role Author), by name.
        narrators: The narrators of its audiobook editions, by name.
    """

    tropes: list[str]
    authors: list[str]
    narrators: list[str]


def book_things(session: Session, work_ids: Collection[UUID]) -> dict[UUID, BookThings]:
    """`BookThings` of each given work, in three statements however many works; a work with nothing has empty lists."""
    things = {work_id: BookThings([], [], []) for work_id in work_ids}
    if not things:
        return things
    for work_id, name in session.execute(
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(things), Trope.status == TROPE_APPROVED)
        .order_by(WorkTrope.work_id, WorkTrope.relevance_score.desc(), Trope.name)
    ):
        things[work_id].tropes.append(name)
    for work_id, names in _authors_by_work(session, set(things)).items():
        things[work_id].authors.extend(names)
    for work_id, name in session.execute(
        select(Edition.work_id, Narrator.name)
        .join(edition_narrators, edition_narrators.c.edition_id == Edition.id)
        .join(Narrator, Narrator.id == edition_narrators.c.narrator_id)
        .where(Edition.work_id.in_(things), Edition.format == "audiobook")
        .distinct()
        .order_by(Edition.work_id, Narrator.name)
    ):
        things[work_id].narrators.append(name)
    return things


def reason_choices(because_tropes: Any, things: BookThings) -> list[About]:
    """The card's "something about this one" choices for one book (the design, section 1).

    Up to MAX_REASON_TROPES story elements: those the Librarian gave as its reason for this pick first, while they are
    still on the book, then the book's most relevant ones; one choice per author, at most MAX_REASON_AUTHORS; the
    narrator, only when the catalog knows exactly one (the button reads "The narrator", which a full cast could not
    say); and "Too long", always. Every choice is accepted back by `about_on_book`.
    """
    on_book = {_normalize(name): name for name in things.tropes}
    tropes: list[str] = []
    for name in [*(because_tropes if isinstance(because_tropes, list) else []), *things.tropes]:
        spelled = on_book.get(_normalize(name)) if isinstance(name, str) else None
        if spelled is not None and spelled not in tropes:
            tropes.append(spelled)
    choices: list[About] = [{"what": "trope", "name": name} for name in tropes[:MAX_REASON_TROPES]]
    choices += [{"what": "author", "name": name} for name in things.authors[:MAX_REASON_AUTHORS]]
    if len(things.narrators) == 1:
        choices.append({"what": "narrator", "name": things.narrators[0]})
    choices.append(dict(LENGTH_CHOICE))  # type: ignore[arg-type]
    return choices


def parse_reason(reason: Any, about: Any) -> tuple[str, About | None]:
    """The reason of a request, checked for shape only (`about_on_book` checks the book).

    Raises:
        ReasonRefused: The reason is not one of DISMISS_REASONS; `about` is missing for 'one_thing' or given for
            another reason; or `about` is not exactly {"what": one of DISMISS_ABOUT_KINDS, "name": a non-blank string
            of at most MAX_ABOUT_NAME_CHARS characters without a NUL}.
    """
    if not isinstance(reason, str) or reason not in DISMISS_REASONS:
        raise ReasonRefused(UNKNOWN_REASON)
    if reason != "one_thing":
        if about is not None:
            raise ReasonRefused(ABOUT_NOT_ALLOWED)
        return reason, None
    if about is None:
        raise ReasonRefused(ABOUT_MISSING)
    if not isinstance(about, dict) or set(about) != {"what", "name"}:
        raise ReasonRefused(ABOUT_BAD_SHAPE)
    what, name = about["what"], about["name"]
    if what not in DISMISS_ABOUT_KINDS or not _is_lookup_text(name) or len(name) > MAX_ABOUT_NAME_CHARS:
        raise ReasonRefused(ABOUT_BAD_SHAPE)
    if not name.strip():
        raise ReasonRefused(ABOUT_BAD_SHAPE)
    return reason, {"what": what, "name": name}


def about_on_book(about: About, things: BookThings) -> About:
    """The thing as stored: one of the book's own story elements, authors or narrators (any of them, not only those
    the card offers), matched ignoring case and spacing and spelled as the catalog spells it; or the length.

    Raises:
        ReasonRefused: It is not on this book.
    """
    if about["what"] == "length":
        if _normalize(about["name"]) == _normalize(TOO_LONG):
            return dict(LENGTH_CHOICE)  # type: ignore[return-value]
        raise ReasonRefused(ABOUT_NOT_ON_BOOK)
    names = {"trope": things.tropes, "author": things.authors, "narrator": things.narrators}[about["what"]]
    wanted = _normalize(about["name"])
    for name in names:
        if _normalize(name) == wanted:
            return {"what": about["what"], "name": name}
    raise ReasonRefused(ABOUT_NOT_ON_BOOK)


def reason_of(pitch: Any) -> dict | None:
    """The row's reason in the card's shape: {"reason": r}, with "about" for 'one_thing'; None for no reason given or a
    row that is not 'Dismissed'."""
    reason = getattr(pitch, "dismiss_reason", None)
    if pitch.status != "Dismissed" or reason is None:
        return None
    if reason == "one_thing":
        return {"reason": reason, "about": dict(pitch.dismiss_about)}
    return {"reason": reason}


def set_dismiss_reason(session: Session, *, user_id: UUID, pitch_id: UUID, reason: Any, about: Any) -> Suggestions:
    """Give, or change, the reason of a Not for me. A new reason replaces the old one, its `about` with it.

    Writes only `dismiss_reason` and `dismiss_about`: not the status, not `verdict_at`, nothing else. Takes the row
    lock `dismiss` and `undismiss` take, so an Undo at the same moment either comes first (and this refuses) or
    waits and clears what this wrote.

    Raises:
        ReasonRefused: The reason or `about` has the wrong shape (before any read), or `about` is not on the book.
        PitchNotFound: Not this user's pitch.
        PitchNotDismissed: The row is not 'Dismissed'; nothing is changed.
    """
    reason, about = parse_reason(reason, about)
    row = _get(session, user_id=user_id, pitch_id=pitch_id)
    if row.status != "Dismissed":
        raise PitchNotDismissed(str(pitch_id))
    if about is not None:
        about = about_on_book(about, book_things(session, [row.work_id])[row.work_id])
    row.dismiss_reason = reason
    row.dismiss_about = about
    session.flush()
    return row


def latest_pitch(session: Session, *, user_id: UUID, work_id: UUID) -> Suggestions | None:
    """The user's most recent pitch row for a work, any status."""
    return (
        session.execute(
            select(Suggestions)
            .where(Suggestions.user_id == user_id, Suggestions.work_id == work_id)
            .order_by(Suggestions.suggested_at.desc(), Suggestions.id.desc())
        )
        .scalars()
        .first()
    )


# --- reads for chat rows and the app note -----------------------------------------------


def row_state(pitch_status: str, latest_entry_state: str | None) -> str:
    """The state a chat row shows. The list wins over the pitch: a book on the list is
    never shown as dismissed. `latest_entry_state` is the state of the reader's active
    entry for the work, else of their most recent one, else None. A pitch that a history
    write resolved to 'Read' is finished whether or not the book was ever on the list."""
    if latest_entry_state in TO_READ_ACTIVE_STATES:
        return latest_entry_state
    if pitch_status == "Dismissed":
        return "dismissed"
    if latest_entry_state == "finished" or pitch_status == "Read":
        return "finished"
    return "none"


def _authors_by_work(session: Session, work_ids: set[UUID]) -> dict[UUID, list[str]]:
    authors: dict[UUID, list[str]] = {wid: [] for wid in work_ids}
    if not work_ids:
        return authors
    rows = session.execute(
        select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(work_ids), WorkContributor.role == "Author")
        .order_by(WorkContributor.work_id, Author.name)
    )
    for work_id, name in rows:
        authors[work_id].append(name)
    return authors


def _entries_by_work(session: Session, user_id: UUID, work_ids: set[UUID]) -> dict[UUID, ToRead]:
    """Per work: the reader's active entry, else their most recently changed one."""
    entries: dict[UUID, ToRead] = {}
    if not work_ids:
        return entries
    rows = session.execute(
        select(ToRead)
        .where(ToRead.user_id == user_id, ToRead.work_id.in_(work_ids))
        .order_by(
            case((ToRead.state.in_(TO_READ_ACTIVE_STATES), 0), else_=1),
            ToRead.updated_at.desc(),
            ToRead.id,
        )
        .execution_options(populate_existing=True)
    ).scalars()
    for entry in rows:
        entries.setdefault(entry.work_id, entry)
    return entries


def _state_and_entry_id(pitch: Suggestions, entry: ToRead | None) -> tuple[str, str | None]:
    state = row_state(pitch.status, entry.state if entry else None)
    active = entry is not None and entry.state in TO_READ_ACTIVE_STATES
    return state, (str(entry.id) if active else None)


def rec_item(session: Session, pitch: Suggestions, *, history: dict[UUID, list[date]] | None = None) -> RecItem:
    """One pitch as a chat row, with its live state.

    Args:
        session: An open session.
        pitch: The pitch row.
        history: `completion_dates` for this reader when the caller already has it
            (present_recommendations does), or {} when the caller does not need
            `finished_on` (the verdict routes); looked up when None.
    """
    work_ids = {pitch.work_id}
    if history is None:
        history = completion_dates(session, pitch.user_id, [pitch.work_id])
    entry = _entries_by_work(session, pitch.user_id, work_ids).get(pitch.work_id)
    state, entry_id = _state_and_entry_id(pitch, entry)
    title = session.execute(select(Work.title).where(Work.id == pitch.work_id)).scalar_one()
    things = book_things(session, work_ids) if state == "dismissed" else {}
    return {
        "pitch_id": str(pitch.id),
        "work_id": str(pitch.work_id),
        "title": title,
        "authors": _authors_by_work(session, work_ids)[pitch.work_id],
        "state": state,
        "entry_id": entry_id,
        "finished_on": _finished_by_pitch(history, pitch),
        **_reason_fields(pitch, state, things),
    }


def _reason_fields(pitch: Suggestions, state: str, things: Mapping[UUID, BookThings]) -> dict:
    """`reason` and `reason_choices` of one row. Only a row SHOWN as Not for me carries them: a dismissed row of a book
    now on the list shows the list's state, and its reason does not count."""
    if state != "dismissed":
        return {"reason": None, "reason_choices": []}
    return {
        "reason": reason_of(pitch),
        "reason_choices": reason_choices(pitch.because_tropes, things.get(pitch.work_id, BookThings([], [], []))),
    }


def recommendations_for_turns(session: Session, *, user_id: UUID, turn_ids: list[UUID]) -> dict[UUID, list[RecItem]]:
    """The book rows of each given turn, in the order the Librarian presented them, each
    with its live state and whether the reader had finished the book by the day it was
    pitched (`finished_on`, from one history lookup for every row). Turns with no pitch are
    absent from the result."""
    wanted = [t for t in turn_ids if t is not None]
    if not wanted:
        return {}
    rows = session.execute(
        select(Suggestions, Work.title)
        .join(Work, Work.id == Suggestions.work_id)
        .where(Suggestions.user_id == user_id, Suggestions.turn_id.in_(wanted))
        .order_by(Suggestions.turn_position.asc().nulls_last(), Suggestions.suggested_at, Suggestions.id)
        # The reason rides in the same statement, not one lazy load per row.
        .options(undefer(Suggestions.dismiss_reason), undefer(Suggestions.dismiss_about))
        .execution_options(populate_existing=True)
    ).all()
    work_ids = {pitch.work_id for pitch, _title in rows}
    authors = _authors_by_work(session, work_ids)
    entries = _entries_by_work(session, user_id, work_ids)
    history = completion_dates(session, user_id, list(work_ids))
    states = {pitch.id: _state_and_entry_id(pitch, entries.get(pitch.work_id)) for pitch, _title in rows}
    # One lookup for every row shown as Not for me, never one per row; none when there is no such row.
    shown_dismissed = {pitch.work_id for pitch, _title in rows if states[pitch.id][0] == "dismissed"}
    things = book_things(session, shown_dismissed) if shown_dismissed else {}
    by_turn: dict[UUID, list[RecItem]] = {}
    for pitch, title in rows:
        state, entry_id = states[pitch.id]
        by_turn.setdefault(pitch.turn_id, []).append(
            {
                "pitch_id": str(pitch.id),
                "work_id": str(pitch.work_id),
                "title": title,
                "authors": authors[pitch.work_id],
                "state": state,
                "entry_id": entry_id,
                "finished_on": _finished_by_pitch(history, pitch),
                **_reason_fields(pitch, state, things),
            }
        )
    return by_turn


def thread_state(
    session: Session,
    *,
    user_id: UUID,
    conversation_id: UUID,
    since: datetime | None,
    limit: int = 20,
) -> list[dict]:
    """What the reader did with the books pitched in this conversation:
    `{"work_id", "title", "authors", "outcome", "changed"}`, newest reply first and, within
    a reply, in the order its rows are shown (`recommendations_for_turns`). The order
    matters: the Librarian resolves "the second one" against this list while the reader is
    looking at the rows, so the two must agree even when a turn presented its books in
    more than one call.

    Only pitches whose turn is on a stored message of the conversation count: a pitch
    written in a turn that then failed was never shown to the reader. `changed` marks a
    row whose pitch, verdict or list entry moved after `since` (the reader acted on it
    since the Librarian last replied).
    """
    rows = session.execute(
        select(Suggestions, Work.title)
        .join(Work, Work.id == Suggestions.work_id)
        .join(Message, Message.turn_id == Suggestions.turn_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(
            and_(
                Suggestions.user_id == user_id,
                Message.conversation_id == conversation_id,
                Message.role == "assistant",
                Conversation.user_id == user_id,
            )
        )
        .order_by(
            Message.created_at.desc(),
            Message.id.desc(),
            Suggestions.turn_position.asc().nulls_last(),
            Suggestions.suggested_at,
            Suggestions.id,
        )
        .limit(limit)
        .execution_options(populate_existing=True)
    ).all()
    work_ids = {pitch.work_id for pitch, _title in rows}
    authors = _authors_by_work(session, work_ids)
    entries = _entries_by_work(session, user_id, work_ids)
    items = []
    for pitch, title in rows:
        entry = entries.get(pitch.work_id)
        state, _entry_id = _state_and_entry_id(pitch, entry)
        moments = [pitch.suggested_at, pitch.verdict_at, entry.updated_at if entry else None]
        items.append(
            {
                "work_id": str(pitch.work_id),
                "title": title,
                "authors": authors[pitch.work_id],
                "outcome": OUTCOMES[state],
                "changed": since is not None and any(m is not None and m > since for m in moments),
            }
        )
    return items
