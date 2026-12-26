"""Rebuild the details of operator-named works from a fresh scout (GH #230, first piece; ADR-109).

THE FAULT. Some works hold another book's details: the right title and (after the author-credit
repair, ADR-082) the right Author credit, but the year, description, genres, moods, tropes,
style tags and edition details of a same-titled book by someone else. Nothing in the app
refreshes an existing work: the fast pass returns as soon as the lookup finds the work, tropes
are only ever added, the deep pass is queued only for a new work, and the edition fill only
fills. This tool rebuilds the works an operator names, through the same gate as the other
catalog repairs (CLAUDE.md rules 6 and 7): a read-only dry run that writes a report, a human
review, and an apply that takes the report and its SHA-256 and refuses on any drift.

INPUT (`--works`): one work id a line; `#` starts a comment (put the title there). A line
names no author on purpose: the work's Author credits as stored, which the owner's repair set,
are the credits it is scouted under. Letting a line name another author would scout under a
name the catalog does not credit and judge "the right book" against the operator's string; a
wrong credit is corrected first, visibly, with the author-credit repair.

THE DRY RUN (read-only on the database; no model is called). For each named work it asks the
three catalog sources the fast pass asks (`catalog_scouts`: Hardcover, Google Books, Open
Library; never the web-identify fallback, the grounded model or the audiobook model scout),
one source at a time, under each Author credit in name order (at most `MAX_CREDITS`), for the
format "ebook" (only the work's own fields are rebuilt: an edition's details come from the
edition fill, so the format asked changes nothing that is kept). Each answer is kept in a
local `--checkpoint` file before the next request, as the series links backfill does, so a
stopped run continues where it stopped; an answer is reused only while the work's title and
Author credits are what was asked, and never when a source failed. Hardcover's requests are
spaced `--request-interval` seconds apart (default 3: 20 of the 60 a minute the key, shared
with production, allows; at least 2, 30 a minute) and the run stops before it could pass
`--max-requests`.
Google Books is one request a credit; Open Library paces itself (its process-wide gate), and
after a work with a failed request the run waits out Open Library's own pause. With no
Hardcover key the dry run refuses before asking: the scout would answer "nothing" for every
book, which reads as "no record".
A record's ISBN, page count and dates of an edition are dropped as it is recorded, so no ISBN
is ever cross-checked (that would be more requests, for a value this tool does not keep).

A credit is "found" when a source's record is accepted by the scouts' wrong-book guard AND
lists that credit: `ScoutManager.supporting`, the write path's own rule (GH #304). The guard
alone accepts a record that lists no contributor at all; that confirms nothing about who wrote
it, so it does not count here. The fresh record is the app's own merge
(`ScoutManager.merge`, run on the recorded answers through stand-in sources) of ONLY the
records behind the chosen credit; its genres and moods are cleaned as persist cleans them.

CLASSES (structural only; the report repeats them, `CLASSES`):

    rebuild             PLANNED. Found under its credit, with Hardcover among the sources
                        behind it; every source answered; the fresh record has a description
                        and at least one genre; and it differs from what is stored in at
                        least one of year, description, genres, moods. One whose year is the
                        same and whose description overlaps strongly is marked
                        `probably_same_book` and listed, and still planned.
    thin_record         Found, but Hardcover is not behind the credit, or Hardcover's own
                        record has no real description (`real_description`), or no genre is
                        more than a broad label (`BROAD_GENRES`); `thin_because` says which.
                        Left alone: one thin source must not replace a work's details.
    possible_other_edition  The record looks like an adaptation or an illustrated or comics
                        edition (`other_edition_reasons`). Left alone unless the works file
                        says `accept-other-edition` for the work.
    twin                Another work has exactly this title and a contributor named as one of
                        its Author credits: the deep pass's write could land on it. Left alone.
    pending_merge       Named in detected_duplicates. Left alone.
    already_matches     Found, and the stored details equal the fresh record. Left alone.
    not_found           No source the guard accepts lists any of its credits. Left alone.
    ambiguous           Two credits lead to two different Hardcover books. Left alone.
    fresh_record_empty  Found, but the record gives none of the four fields. Left alone.
    source_failed       A source did not answer (or was not asked after one failed). Left
                        alone; the next dry run with the same checkpoint asks again.
    no_author_credit    The work has no Author credit. Never asked about.
    stale_answer        The title or the credits changed since the answer was recorded.
    not_asked           No answer recorded (the run stopped before it).
    work_gone           Named, but no longer in the catalog.

THE APPLY (`--apply --report <r> --expect-report-sha256 <sha>`) makes no request to any
metadata source and builds no scout: it re-plans from the answers recorded in the report
against the database as it is, refuses unless the operations equal the reviewed ones both
ways, and then, in one transaction, for each `rebuild` work:

* sets year, description, genres and moods to the fresh record's (a field the record does
  not have is cleared, and the report lists it under `cleared`) and `deep_enriched_at` to
  NULL;
* deletes the work's trope links (the trope rows stay: they are shared);
* deletes the work's style tags and scout record, and each edition's, through the style
  service (their only writer), and recomputes the blended profile of the work's authors
  (it was blended from this work's tags);
* clears each edition's ISBN, page count, length and publication date and deletes its
  narrator links. The edition rows stay, with their ids: reading history points at them. An
  edition with no format is left as it is: no fill can refill it.

Contributors are NOT changed (ADR-109): the Author credits are the owner's repair's, and a
contributor link is added or removed only through the reviewed author-credit repair, which
already handles the author rows, their style rows and blends that such a change touches. The
report lists, per work, the stored links the fresh record does not list (with the exact
`--remove-links` line for that tool) and the record's contributors the work lacks.

Every token names its rows by id and carries a digest of what was reviewed: the stored
details, the contributor links, the trope links, each edition (its details and narrator
links), each style holding and the deep-pass stamp. So a field changed, a contributor added,
an edition added, a trope linked, a narrator linked, a style re-scout or a deep pass that ran
since the report all make the apply refuse. Everything deleted is copied in full into the
report's `archive`, as the author-credit repair keeps its `style_archive`.

WHAT WAS READ IS WHAT IS APPLIED. The hash covers the recorded answers and the operations. The
apply also renders the sections a human reads (every work's section, the report-only lists,
the summary and the archive) from its own plan and refuses unless the file holds exactly them
(`check_reviewed`): an edited `details.new`, or an edited recorded answer whose hash and tokens
were recomputed, is refused. The limit: the recorded answers are the trusted input, and the
SHA-256 the dry run printed is what pins them; a report edited consistently throughout is a
different report, which only that pin refuses.

What survives, by construction (nothing here writes them): the work id, its editions' ids,
reading history, To Read rows, suggestions, import rows and series links. Series links are
kept even though they too may be the other book's; the report lists every rebuilt work that
has one (`series_links_kept`), for the series links backfill's corrections.

THE QUEUE (`--queue --report <r> --expect-report-sha256 <sha>`, after the apply). Resetting
`deep_enriched_at` makes a work eligible for `clean_catalog.py --requeue-unenriched`, and an
empty reader-chosen edition for the edition sweep, but both sweep the WHOLE catalog (the first
with no pacing and no report). So this tool queues exactly what its apply cleared, through the
app's own enqueue functions and Cloud Tasks settings (`edition_fill_sweep.require_queue`):
first one edition fill every `--interval-seconds` (default 30, the edition sweep's pace for
the shared Hardcover key), then, `--deep-delay-seconds` after the last fill (default 600), one
deep pass every `--deep-interval-seconds` (default 60). Fills go first so that an audiobook's
narrators come from the catalog before the deep pass's model is asked (a model's narrators are
added only to an edition that has none). Each task is judged on what it needs: a deep pass
while the work has no deep-pass stamp and no real trope link (the shared fallback predicate),
a fill while the edition is still empty, has a format and is on the same work. Details changed
since the apply (an import's persist can) are noted and do not hold the tasks back. A
completed deep pass requests the style scout itself.

SCHEMA. Runs against the schema at head. It is not a migration gate, so there is no earlier
schema to tolerate (CLAUDE.md rule 11). Every statement names its columns; style rows are
read through column-explicit statements and written only through `style_vocab/service.py`.

Residuals, named so nobody assumes otherwise:
- Between the apply and the deep pass a rebuilt work has no tropes: a reader's profile and
  the Librarian's picks see it without them. With the default pacing that is the fills'
  schedule plus ten minutes plus the deep passes' (about 40 minutes for 17 works with two
  editions each). A deep pass that finds nothing is delivered again up to eight times (hours
  at the queue's backoff) and then given up; a pass over the daily budget is deferred to the
  next UTC day. A given-up work keeps no tropes until an operator queues it again (runbook).
- Two different books with one title, by authors of the same name, pass the guard (its own
  residual): the fresh record can then be the other book's again. The side-by-side in the
  report is the check.
- A source that answers "no record" for a book it has cannot be told from one that does not
  have it; the fresh record is then thinner than it could be. A source whose request failed
  is never read as "no record".
- Google Books prints its request URL, which holds its key, when a request fails (ADR-107's
  residual). Keep the dry run's output out of anything shared.
- The deep pass asks the model under the work's first Author credit as the database returns
  it (GH #304's residual) and, for an audiobook edition, replaces the length the fill stored
  when its model gives one (`persist.merge_edition_and_narrators`). Both are the app's.
- Narrator rows whose only link is deleted are kept, with their style rows; the fill links
  the same person again by name when the catalog credits them.
- A `--queue` run twice before its tasks run queues each task twice (as the edition sweep),
  and so pays twice.
- A deep pass that finds nothing is answered 503 and delivered again: up to nine runs, each
  paid. It reads `work.editions[0]`, in no fixed order, so a work with an audiobook edition can
  add the audiobook model call to each run. Narrator rows the fills create become more
  subjects for the style scout. The runbook gives the expected and the worst-case cost.
- The deep pass derives tropes from the title and author only, not from the fresh description.
- `suggestions.justification` and `because_tropes` keep pitch text written about the other
  book; nothing here touches them.
- A style scout already in flight that read the old details can store after the apply; the
  next style scout then skips that subject, which has a record again.
- The queue settings' audience is not checked against the service's own (GH #313).
- A Google Books reply with HTTP 200 whose body is not JSON is read as "no record".
- The twin test is the deep pass's write's (exact title, exact name); the fast pass's looser
  lookup (`find_existing_work`) can match works this test does not.
- "Probably the same book" compares the year and the descriptions' words: it misses one book
  described in other words and can join two blurbs that share stock phrases, and flags easily
  on very short descriptions. It only marks.
- The other-edition check cannot see an abridgement or a foreign edition with the same roles
  and genres as the novel.
- The queue step looks for twins again before each deep pass, but a twin made between the
  queue step and the deep pass's run (up to about 45 minutes) is not seen.
- Underneath the pacer, the scouts' HTTP session resends a request Hardcover answers 429 or
  5xx up to three more times within about 6 seconds: up to four requests in a burst.
- "Still empty" in the queue step means no ISBN, page count or length; an edition refilled
  with only a date or narrators is queued again by a second run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.core.publication_dates import plausible_publication_year
from agentic_librarian.db.models import (
    Author,
    DetectedDuplicate,
    Edition,
    EditionStyleTag,
    ImportRow,
    Narrator,
    ReadingHistory,
    StyleScoutRecord,
    StyleVocabularyTag,
    Suggestions,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkSeries,
    WorkStyleTag,
    WorkTrope,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import edition_fill, tasks
from agentic_librarian.etl import merge_repair, report_store, style_tag_merge
from agentic_librarian.etl.edition_fill_sweep import QUEUE_ENV, require_queue, span
from agentic_librarian.etl.merge_repair import (
    LOCK_TIMEOUT,
    NO_RESCOUT_RUNNING,
    READ_ONLY_SNAPSHOT,
    TRANSACTION_READ_ONLY,
    DriftError,
    PlanError,
    RepairRefusedError,
    ReportError,
    Token,
    canonical,
    check_report_pin,
    input_lines,
    location,
    plain,
    read_text,
)
from agentic_librarian.etl.series_backfill import SEARCH_REQUEST, _Paced
from agentic_librarian.etl.style_rescout import APPLY_LOCK_NAMESPACE as RESCOUT_LOCK_NAMESPACE
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.etl.tag_cleaning import clean_genres, clean_moods
from agentic_librarian.etl.tag_maps import CONDITIONAL_DROP
from agentic_librarian.etl.trope_predicate import is_fallback_trope_name
from agentic_librarian.scouts.metadata_scout import (
    HARDCOVER_LOOKUP_VERSION,
    BaseScout,
    GoogleBooksScout,
    HardcoverScout,
    ScoutManager,
)
from agentic_librarian.scouts.open_library import FAILURE_PAUSE_SECONDS, OpenLibraryScout
from agentic_librarian.scouts.record_guard import author_listed, contributor_names, judge_record, record_title
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import DROP, NOTHING
from agentic_librarian.style_vocab.vocabulary import Entity

TOOL_NAME = "work-rebuild-230"
FORMAT_VERSION = 1
CHECKPOINT_VERSION = 1
AUTHOR_ROLE = "Author"

HARDCOVER, GOOGLE_BOOKS, OPEN_LIBRARY = "HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"
# The fast pass's catalog sources, in its priority order (`create_fast_scout_manager`).
SOURCES = (HARDCOVER, GOOGLE_BOOKS, OPEN_LIBRARY)
ASK_FORMAT = "ebook"
MAX_CREDITS = 3
MAX_WORKS = 100

# Requests a credit costs, by arithmetic from the scouts (not measured): Hardcover a search
# and a book request, a second search when the first page lacks the book (GH #230), and when
# it refuses the book query up to two thinner ones (ebook); Google Books one search; Open
# Library a search and the work's editions. This tool asks each source on its own, so the
# fast pass's lookup by another source's ISBN (`ScoutManager.corroborate`) is not made here.
HARDCOVER_REQUESTS_PER_CREDIT = 2
WORST_HARDCOVER_REQUESTS_PER_CREDIT = 5
GOOGLE_BOOKS_REQUESTS_PER_CREDIT = 1
OPEN_LIBRARY_REQUESTS_PER_CREDIT = 2
# 3 s is 20 Hardcover requests a minute of the key's 60, which production shares; 2 s (30 a
# minute) is the least this tool takes.
DEFAULT_REQUEST_INTERVAL = 3.0
MIN_REQUEST_INTERVAL = 2.0
DEFAULT_MAX_REQUESTS = 600
DEFAULT_STOP_AFTER_FAILURES = 3

# The queue (see the module docstring, THE QUEUE).
DEFAULT_FILL_INTERVAL = 30
MIN_FILL_INTERVAL = 10
DEFAULT_DEEP_DELAY = 600
MIN_DEEP_DELAY = 300
DEFAULT_DEEP_INTERVAL = 60
MIN_DEEP_INTERVAL = 10
CLOCK_NOTE_SECONDS = 10

# Advisory-lock class of this tool's apply (72, 85, 163, 173, 203, 204, 236, 300 and 301 are taken).
LOCK_NAMESPACE = 230
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('work-rebuild-apply'))")
# The tables the deep pass and the edition fill write: their writers wait for the apply.
LOCK_TABLES = text("LOCK TABLE work_contributors, work_tropes, editions, edition_narrators IN SHARE ROW EXCLUSIVE MODE")
IDLE_TIMEOUT = text("SET LOCAL idle_in_transaction_session_timeout = '60s'")

# Answer states of one source under one credit.
RECORD, NO_RECORD, FAILED = "record", "no_record", "failed"

# Classes.
REBUILD = "rebuild"
ALREADY_MATCHES = "already_matches"
NOT_FOUND = "not_found"
AMBIGUOUS = "ambiguous"
FRESH_RECORD_EMPTY = "fresh_record_empty"
SOURCE_FAILED = "source_failed"
NO_AUTHOR_CREDIT = "no_author_credit"
STALE_ANSWER = "stale_answer"
NOT_ASKED = "not_asked"
WORK_GONE = "work_gone"
THIN_RECORD = "thin_record"
TWIN = "twin"
PENDING_MERGE = "pending_merge"
POSSIBLE_OTHER_EDITION = "possible_other_edition"
CLASSES = {
    REBUILD: (
        "PLANNED. A source the wrong-book guard accepts lists the work's Author credit and Hardcover is among those "
        "sources; every source answered; the fresh record has a description and at least one genre, and differs "
        "from what is stored in at least one of year, description, genres and moods. The apply replaces the four "
        "fields, deletes the trope links and the work's and its editions' style rows, clears each edition's ISBN, "
        "page count, length, date and narrator links (not an edition with no format), and resets the deep-pass "
        "stamp. Contributors are not changed. 'probably_same_book' marks one whose year is the same and whose "
        "description overlaps strongly: still planned, listed so the operator can drop it."
    ),
    THIN_RECORD: (
        "Found, but the fresh record is too thin to replace what is stored: Hardcover is not among the sources "
        "behind the credit, or it has no description, or no genre. 'thin_because' says which. Left as it is."
    ),
    TWIN: (
        "Another work has exactly this title and a contributor named exactly as one of its Author credits. The "
        "deep pass finds its work that way (persist, an unordered first match), so it could land on the twin and "
        "leave this one without tropes. Left as it is; the works merge decides first."
    ),
    PENDING_MERGE: "The work is named in detected_duplicates, waiting for the works merge. Left as it is.",
    POSSIBLE_OTHER_EDITION: (
        "The fresh record looks like another edition of the book (an adaptation, an illustrated or comics "
        "edition): it carries a creative role the work does not have, a comics genre, or first-publication years "
        "that disagree. 'other_edition_because' says which. Left as it is, unless the works file states "
        "'accept-other-edition' for the work (a work that really is the comic or the adaptation)."
    ),
    ALREADY_MATCHES: "Found, and the stored details equal the fresh record. Left as it is.",
    NOT_FOUND: (
        "Not found, left as it is: no source the guard accepts lists any of the work's Author credits (or no "
        "source has a record at all)."
    ),
    AMBIGUOUS: "Two Author credits lead to two different Hardcover books. Left as it is.",
    FRESH_RECORD_EMPTY: "Found, but the record gives no year, description, genre or mood. Left as it is.",
    SOURCE_FAILED: (
        "A source did not answer under one of the credits. Left as it is; the next dry run with the same "
        "checkpoint asks again."
    ),
    NO_AUTHOR_CREDIT: "The work has no Author credit, so there is no author to scout under. Left as it is.",
    STALE_ANSWER: "The title or Author credits changed since the answer was recorded. Left as it is.",
    NOT_ASKED: "No answer is recorded (the run stopped before this work). Left as it is.",
    WORK_GONE: "Named in the input but no longer in the catalog.",
}

# Operations, each a token's first element.
SET_DETAILS = "set_details"
KEEP_CONTRIBUTORS = "keep_contributors"
DELETE_TROPE_LINKS = "delete_trope_links"
DELETE_WORK_STYLE = "delete_work_style"
RESET_DEEP_PASS = "reset_deep_pass"
CLEAR_EDITION = "clear_edition"
KEEP_EDITION = "keep_edition"
DELETE_EDITION_STYLE = "delete_edition_style"
RECOMPUTE_AUTHOR_PROFILE = "recompute_author_profile"
LEAVE = "leave"
OPERATIONS = (
    SET_DETAILS,
    KEEP_CONTRIBUTORS,
    DELETE_TROPE_LINKS,
    DELETE_WORK_STYLE,
    RESET_DEEP_PASS,
    CLEAR_EDITION,
    KEEP_EDITION,
    DELETE_EDITION_STYLE,
    RECOMPUTE_AUTHOR_PROFILE,
    LEAVE,
)

# The thin-record gate (`thin_reasons`).
THIN_NOT_HARDCOVER = "Hardcover is not behind the credit"
THIN_DESCRIPTION = "Hardcover's own record has no real description"
THIN_GENRE = "no genre but a broad label"
# A real description: at least this many characters and words, and no placeholder phrase.
MIN_DESCRIPTION_CHARS = 40
MIN_DESCRIPTION_WORDS = 6
PLACEHOLDER_PHRASES = (
    "no description",
    "description not available",
    "description unavailable",
    "coming soon",
    "not available",
    "to be announced",
    "lorem ipsum",
)
# Genres that say nothing about which book it is: the cleaner's own umbrella list
# (`tag_maps.CONDITIONAL_DROP`) and a few more broad labels of this tool's.
BROAD_GENRES = frozenset(g.casefold() for g in CONDITIONAL_DROP) | frozenset(
    {"nonfiction", "non-fiction", "general", "literature", "books", "fiction & literature"}
)

# The other-edition check (`other_edition_reasons`). A creative role of an adaptation or an
# illustrated or comics edition. Not Translator (a translation is the same book, and a foreign
# edition is out of this check's sight anyway), Narrator (the scout drops narrator credits
# from the book's contributors), Editor (the novel's own editions and anthologies carry one)
# or a cover artist (the novel's own editions carry one).
OTHER_EDITION_ROLE_WORDS = ("adapt", "illustrat", "artist", "pencil", "inker", "colorist", "colourist", "letterer")
NOT_OTHER_EDITION_ROLES = frozenset({"cover artist", "cover art", "cover illustrator", "cover design"})
COMICS_GENRE_WORDS = ("comic", "graphic novel", "manga", "manhwa", "manhua")
# Hardcover's book date and Open Library's first-publish year both claim first publication;
# more than this many years apart, they are probably two editions or two books. Google Books'
# date is the volume's (often a reprint) and is not compared.
YEAR_MARGIN = 2
ACCEPT_OTHER_EDITION = "accept-other-edition"

NOBODY_LISTED = (
    "the guard accepts it, but the record lists no contributor, so nothing confirms it is this author's book"
)
NOT_ASKED_AFTER_FAILURE = "not asked: an earlier request for this work failed"


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# --- what is read -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Details:
    """The four fields a rebuild replaces."""

    year: int | None
    description: str | None
    genres: tuple[str, ...]
    moods: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "year": self.year,
            "description": self.description,
            "genres": list(self.genres),
            "moods": list(self.moods),
        }

    def fingerprint(self) -> str:
        return _digest(self.to_json())

    def normalized(self) -> tuple:
        """For "the same details": whitespace around the description and the order of the tags
        do not count."""
        description = self.description.strip() if isinstance(self.description, str) else ""
        return (self.year, description or None, tuple(sorted(set(self.genres))), tuple(sorted(set(self.moods))))

    def empty(self) -> bool:
        description = self.description.strip() if isinstance(self.description, str) else ""
        return self.year is None and not description and not self.genres and not self.moods


@dataclass(frozen=True)
class EditionRow:
    """One edition of a named work, as read."""

    edition_id: str
    format: str | None
    isbn_13: str | None
    page_count: int | None
    audio_minutes: int | None
    publication_date: str | None
    narrators: tuple[tuple[str, str], ...] = ()  # (narrator id, name), by id
    style_links: int = 0
    style_record: str | None = None
    style_fingerprint: str = ""

    def details_json(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "isbn_13": self.isbn_13,
            "page_count": self.page_count,
            "audio_minutes": self.audio_minutes,
            "publication_date": self.publication_date,
            "narrators": [list(n) for n in self.narrators],
        }

    def fingerprint(self) -> str:
        return _digest(self.details_json())

    @property
    def has_style(self) -> bool:
        return bool(self.style_links) or self.style_record is not None


@dataclass(frozen=True)
class WorkRow:
    """One named work, as read: what the plan is made from and what the report shows."""

    work_id: str
    title: str
    details: Details
    deep_enriched_at: str | None
    contributors: tuple[tuple[str, str, str], ...]  # (author id, name, role)
    editions: tuple[EditionRow, ...] = ()
    tropes: tuple[tuple[str, str, str, float, str | None], ...] = ()  # (trope id, name, status, score, why)
    style_links: int = 0
    style_record: str | None = None
    style_fingerprint: str = ""
    survivors: Mapping[str, int] = field(default_factory=dict)
    twins: tuple[tuple[str, str], ...] = ()  # (work id, title) of each twin (`twins_of`)
    pending_merges: tuple[str, ...] = ()  # the other work of each detected_duplicates row naming it

    @property
    def authors(self) -> list[str]:
        """The Author credits, each name once, in name order (`two_phase._author_credits`)."""
        names = {name for _id, name, role in self.contributors if role == AUTHOR_ROLE}
        return sorted(names, key=lambda name: (name.casefold(), name))

    @property
    def has_style(self) -> bool:
        return bool(self.style_links) or self.style_record is not None

    @property
    def cleared_editions(self) -> tuple[EditionRow, ...]:
        """The editions a rebuild clears: not one with no format, which no fill can refill."""
        return tuple(e for e in self.editions if e.format is not None)


@dataclass(frozen=True)
class Catalog:
    """The named works that exist, by id."""

    works: Mapping[str, WorkRow]


def twins_of(work_id: str, title: str, authors: Sequence[str], candidates: Iterable[tuple[str, str, str]]) -> list[str]:
    """The other works the deep pass's write could land on instead of this one.

    The deep pass stores its tropes through `persist.persist_enriched_work`, which finds the
    work with `Work.title == <the work's title>` joined to any contributor (any role) with
    `Author.name == <its first Author credit as the database returns it>`, and takes an
    unordered first match. So a twin is another work with exactly this title (Postgres `=`:
    case and spacing count) and a contributor named exactly as ANY of this work's Author
    credits, since which credit is "first" is not fixed. The fast pass's looser lookup
    (`two_phase.find_existing_work`: title match and folded author) is not what the deep pass
    uses, and is not checked.

    Args:
        work_id: The work.
        title: Its title as stored.
        authors: Its Author credits.
        candidates: (work id, title, contributor name) rows of works with that title.

    Returns:
        The twins' ids, sorted.
    """
    names = set(authors)
    return sorted(
        {
            other
            for other, other_title, name in candidates
            if other != work_id and other_title == title and name in names
        }
    )


_WORDS = re.compile(r"\w+")
# The share of the shorter description's words that must also be in the longer one.
SAME_BOOK_OVERLAP = 0.8


def descriptions_overlap(a: str | None, b: str | None) -> bool:
    """Whether two descriptions read as one blurb with something added or removed: at least
    `SAME_BOOK_OVERLAP` of the shorter one's distinct words (case folded) are in the longer one.
    It misses one book described in other words, and can join two blurbs that share stock
    phrases; it only marks a work for the reviewer, it decides nothing."""
    if not a or not b:
        return False
    first, second = set(_WORDS.findall(a.casefold())), set(_WORDS.findall(b.casefold()))
    if not first or not second:
        return False
    shorter = min(first, second, key=len)
    return len(first & second) / len(shorter) >= SAME_BOOK_OVERLAP


# --- answers ------------------------------------------------------------------------------------------

# What is kept of a source's record: what the guard judges and what the merge reads for the
# work's own fields. An edition's ISBN, page count and date are left out on purpose.
RECORD_KEYS = (
    "title",
    "subtitle",
    "contributors",
    "genres",
    "moods",
    "description",
    "original_publication_date",
    "published_date",
    "alternative_titles",
    "series_names",
    "series_position",
    "compilation",
    "direct_candidate",
    "hardcover_book_id",
    "open_library_key",
)


def _jsonable(value: object) -> object:
    if isinstance(value, set | frozenset):
        return sorted(str(v) for v in value)
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def trim_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a source's record that is recorded (`RECORD_KEYS`), as JSON can hold it."""
    out: dict[str, Any] = {}
    for key in RECORD_KEYS:
        if key not in record:
            continue
        value = record[key]
        if key == "contributors" and isinstance(value, list):
            value = [
                {"name": c.get("name"), "role": c.get("role")}
                for c in value
                if isinstance(c, dict) and isinstance(c.get("name"), str)
            ]
        elif key in ("genres", "moods") and isinstance(value, list | set | tuple | frozenset):
            value = sorted({str(v) for v in value if v})
        out[key] = _jsonable(value)
    return out


@dataclass(frozen=True)
class SourceAnswer:
    """What one source answered under one credit."""

    status: str
    record: dict[str, Any] | None = None
    detail: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"status": self.status, "record": self.record, "detail": self.detail}


@dataclass(frozen=True)
class CreditAnswer:
    """What the sources answered under one Author credit."""

    credit: str
    sources: Mapping[str, SourceAnswer]


@dataclass(frozen=True)
class Answer:
    """Everything the sources answered about one work, as asked."""

    work_id: str
    title: str
    credits: tuple[str, ...]
    by_credit: tuple[CreditAnswer, ...]
    requests: Mapping[str, int]
    asked_at: str

    @property
    def failed(self) -> bool:
        """A source failed, or a credit was not asked about (after a failure)."""
        if len(self.by_credit) < len(self.credits):
            return True
        return any(
            len(credit.sources) < len(SOURCES) or any(source.status == FAILED for source in credit.sources.values())
            for credit in self.by_credit
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "work_id": self.work_id,
            "title": self.title,
            "credits": list(self.credits),
            "asked_at": self.asked_at,
            "requests": dict(self.requests),
            "by_credit": [
                {"credit": c.credit, "sources": {name: s.to_json() for name, s in c.sources.items()}}
                for c in self.by_credit
            ],
        }

    @classmethod
    def from_json(cls, raw: object) -> Answer:
        """Read back `to_json`.

        Raises:
            ValueError: Not an answer.
        """
        if not isinstance(raw, dict):
            raise ValueError("an answer is not an object")
        credits = raw.get("credits")
        by_credit = raw.get("by_credit")
        requests = raw.get("requests")
        if not isinstance(raw.get("title"), str) or not isinstance(raw.get("asked_at"), str):
            raise ValueError("an answer has no title or time")
        if not isinstance(credits, list) or not all(isinstance(c, str) for c in credits):
            raise ValueError("an answer's credits are not names")
        if not isinstance(requests, dict) or not all(
            isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in requests.items()
        ):
            raise ValueError("an answer's request counts are malformed")
        if not isinstance(by_credit, list):
            raise ValueError("an answer has no answers by credit")
        parsed = []
        for item in by_credit:
            if not isinstance(item, dict) or not isinstance(item.get("credit"), str):
                raise ValueError("an answer by credit is malformed")
            sources = item.get("sources")
            if not isinstance(sources, dict):
                raise ValueError("an answer by credit has no sources")
            answers = {}
            for name, source in sources.items():
                if name not in SOURCES or not isinstance(source, dict):
                    raise ValueError(f"an answer names an unknown source {name!r}")
                status, record, detail = source.get("status"), source.get("record"), source.get("detail")
                if status not in (RECORD, NO_RECORD, FAILED) or not isinstance(detail, str):
                    raise ValueError("a source's answer is malformed")
                if (status == RECORD) != isinstance(record, dict):
                    raise ValueError("a source's record does not match its status")
                answers[name] = SourceAnswer(status, record, detail)
            parsed.append(CreditAnswer(item["credit"], answers))
        return cls(
            work_id=canonical(raw.get("work_id"), "an answer's work"),
            title=raw["title"],
            credits=tuple(credits),
            by_credit=tuple(parsed),
            requests=dict(requests),
            asked_at=raw["asked_at"],
        )


@dataclass(frozen=True)
class PlanInputs:
    """What the apply re-plans from: the named works and every recorded answer about them."""

    work_ids: tuple[str, ...]
    answers: tuple[Answer, ...] = ()
    # Works the operator stated are the other edition (`accept-other-edition` in the works file).
    accept_other_edition: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "work_ids": list(self.work_ids),
            "answers": [a.to_json() for a in self.answers],
            "accept_other_edition": list(self.accept_other_edition),
        }


# --- planning (pure) --------------------------------------------------------------------------------


class RecordedSource(BaseScout):
    """A stand-in for a catalog source in the offline merge: the recorded answer is passed to
    `ScoutManager.merge` with it, so the app's merge runs on what was recorded. It is never
    asked anything and looks no ISBN up."""

    catalog_record = True

    def __init__(self, name: str):
        super().__init__()
        self.source_name = name

    def search(self, title: str, author: str, **kwargs) -> dict:
        raise AssertionError("a recorded source is never asked")


def _recorded_manager() -> tuple[ScoutManager, dict[str, RecordedSource]]:
    manager = ScoutManager()
    stubs = {name: RecordedSource(name) for name in SOURCES}
    for place, name in enumerate(SOURCES, start=1):
        manager.register_scout(stubs[name], priority=place)
    return manager, stubs


def _fresh_details(merged: Mapping[str, Any], title: str) -> Details:
    """The fresh record's four fields, as persist would store them."""
    description = merged.get("description")
    return Details(
        year=plausible_publication_year(
            merged.get("original_publication_year"), source=merged.get("source_priority"), title=title
        ),
        description=description if isinstance(description, str) and description.strip() else None,
        genres=tuple(sorted(clean_genres(sorted(str(g) for g in merged.get("genres") or [])))),
        moods=tuple(sorted(clean_moods(sorted(str(m) for m in merged.get("moods") or [])))),
    )


@dataclass
class _CreditVerdict:
    credit: str
    support: list[tuple[int, str]]
    found: list[tuple[RecordedSource, dict]]
    lines: list[dict[str, Any]]


def _judge_credit(title: str, credit: CreditAnswer, manager: ScoutManager, stubs) -> _CreditVerdict:
    found = [
        (stubs[name], source.record)
        for name in SOURCES
        if (source := credit.sources.get(name)) is not None and source.status == RECORD and source.record
    ]
    support = manager.supporting(found, title=title, author=credit.credit)
    behind = {name for _place, name in support}
    lines = []
    for name in SOURCES:
        source = credit.sources.get(name)
        line: dict[str, Any] = {"credit": credit.credit, "source": name}
        if source is None:
            line.update(status=FAILED, verdict=NOT_ASKED_AFTER_FAILURE)
        elif source.status != RECORD:
            line.update(status=source.status, verdict="no record" if source.status == NO_RECORD else source.detail)
        else:
            record = source.record or {}
            if name in behind:
                verdict = "accepted, and it lists the credit"
            else:
                verdict = judge_record(record, title=title, author=credit.credit)
                if verdict is None:
                    verdict = (
                        NOBODY_LISTED
                        if author_listed(credit.credit, contributor_names(record)) is None
                        else "the record does not list the credit"
                    )
            line.update(
                status=RECORD,
                verdict=verdict,
                record_title=record_title(record.get("title"), record.get("subtitle")),
                record_contributors=[c for c in contributor_names(record) if isinstance(c, str)],
            )
        lines.append(line)
    return _CreditVerdict(credit.credit, support, found, lines)


def _by_role(pairs: Iterable[tuple[str, str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for name, role in pairs:
        if name not in out[role]:
            out[role].append(name)
    return {role: sorted(names, key=str.casefold) for role, names in sorted(out.items())}


def _same_person(a: str, b: str) -> bool:
    return author_listed(a, [b]) is True


@dataclass
class Plan:
    """Everything an apply does, plus the reviewer's sections."""

    inputs: PlanInputs
    tokens: set[Token] = field(default_factory=set)
    # Work id to its fresh details, for the works planned `rebuild`.
    rebuilds: dict[str, Details] = field(default_factory=dict)
    rows: dict[str, WorkRow] = field(default_factory=dict)
    recompute: set[str] = field(default_factory=set)
    sections: list[dict[str, Any]] = field(default_factory=list)
    report_only: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Full copies of what the apply deletes (filled by the dry run; report only, not hashed).
    archive: dict[str, Any] = field(default_factory=dict)

    def operations(self) -> list[Token]:
        return sorted(self.tokens)

    def counts(self) -> dict[str, int]:
        tally = Counter(token[0] for token in self.tokens)
        return {name: tally.get(name, 0) for name in OPERATIONS}


def _validate(inputs: PlanInputs) -> dict[str, Answer]:
    if len(set(inputs.work_ids)) != len(inputs.work_ids):
        raise PlanError("a work is named more than once")
    answers: dict[str, Answer] = {}
    for answer in inputs.answers:
        if answer.work_id not in inputs.work_ids:
            raise PlanError(f"an answer is recorded for work {answer.work_id}, which is not named")
        if answer.work_id in answers:
            raise PlanError(f"two answers are recorded for work {answer.work_id}")
        answers[answer.work_id] = answer
    return answers


def _details_side_by_side(old: Details, new: Details | None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "year": {"now": old.year, "new": None if new is None else new.year},
        "genres": {"now": list(old.genres), "new": None if new is None else list(new.genres)},
        "moods": {"now": list(old.moods), "new": None if new is None else list(new.moods)},
        "description": {"now": old.description, "new": None if new is None else new.description},
    }
    if new is not None:
        out["cleared"] = [
            name
            for name, had, has in (
                ("year", old.year is not None, new.year is not None),
                ("description", bool(old.description), bool(new.description)),
                ("genres", bool(old.genres), bool(new.genres)),
                ("moods", bool(old.moods), bool(new.moods)),
            )
            if had and not has
        ]
    return out


def _edition_json(edition: EditionRow) -> dict[str, Any]:
    return {
        "edition_id": edition.edition_id,
        "format": edition.format,
        "isbn_13": edition.isbn_13,
        "page_count": edition.page_count,
        "audio_minutes": edition.audio_minutes,
        "publication_date": edition.publication_date,
        "narrators": [name for _id, name in edition.narrators],
        "style_tag_links": edition.style_links,
        "style_scout_record": edition.style_record,
    }


def _leave(
    plan: Plan,
    work_id: str,
    row: WorkRow | None,
    kind: str,
    reason: str,
    extra: Mapping[str, Any] | None = None,
) -> None:
    """Record a work that is left as it is, with what the reviewer needs to see why."""
    plan.tokens.add((LEAVE, work_id, kind))
    entry: dict[str, Any] = {"work_id": work_id, "class": kind, "reason": reason}
    if row is not None:
        entry.update(
            title=row.title,
            details=_details_side_by_side(row.details, None),
            contributors={"stored": _by_role((n, r) for _i, n, r in row.contributors)},
        )
    entry.update(extra or {})
    plan.sections.append(entry)


def real_description(text: object) -> bool:
    """Whether a description is real text: at least `MIN_DESCRIPTION_CHARS` characters and
    `MIN_DESCRIPTION_WORDS` words, and none of `PLACEHOLDER_PHRASES`."""
    if not isinstance(text, str):
        return False
    stripped = text.strip()
    if len(stripped) < MIN_DESCRIPTION_CHARS or len(_WORDS.findall(stripped)) < MIN_DESCRIPTION_WORDS:
        return False
    folded = stripped.casefold()
    return not any(phrase in folded for phrase in PLACEHOLDER_PHRASES)


def thin_reasons(behind: Mapping[str, Mapping[str, Any]], new: Details) -> list[str]:
    """Why the fresh record is too thin to replace a work's details (empty: it is not).

    Hardcover must be behind the credit AND its own record must supply a real description (so
    the details never come from Google Books or Open Library alone), and at least one genre
    must be more than a broad label."""
    reasons = []
    hardcover = behind.get(HARDCOVER)
    if hardcover is None:
        reasons.append(THIN_NOT_HARDCOVER)
    if hardcover is None or not real_description(hardcover.get("description")):
        reasons.append(THIN_DESCRIPTION)
    if not any(genre.casefold() not in BROAD_GENRES for genre in new.genres):
        reasons.append(THIN_GENRE)
    return reasons


def _record_year(record: Mapping[str, Any] | None) -> int | None:
    if not record:
        return None
    match = re.search(r"\b(\d{4})\b", str(record.get("original_publication_date") or ""))
    return int(match.group(1)) if match else None


def other_edition_reasons(
    row: WorkRow, behind: Mapping[str, Mapping[str, Any]], merged: Mapping[str, Any]
) -> list[str]:
    """Why the fresh record looks like another edition of the book (empty: it does not).

    Structural only: a creative role (`OTHER_EDITION_ROLE_WORDS`) on the fresh record that the
    stored work does not have (the stored contributor links were repaired by the owner, so a
    role they already carry is trusted); a comics genre among the records' raw genres (cleaning
    turns "Comics & Graphic Novels / Fantasy" into "Fantasy"), whatever the stored genres say
    (they are the details under suspicion);
    Hardcover's and Open Library's first-publication years more than `YEAR_MARGIN` apart.
    It cannot see an abridgement or a foreign edition with the same roles and genres."""
    reasons = []
    stored_roles = {role.casefold() for _id, _name, role in row.contributors}
    for contributor in merged.get("contributors") or []:
        role = contributor.get("role") if isinstance(contributor, dict) else None
        if not isinstance(role, str):
            continue
        folded = role.strip().casefold()
        if folded in NOT_OTHER_EDITION_ROLES or folded in stored_roles:
            continue
        if any(word in folded for word in OTHER_EDITION_ROLE_WORDS):
            reasons.append(f"the record credits a {role} ({contributor.get('name')}), which the work does not have")
    # Whatever the stored genres say: they are the details under suspicion (a novel stored with
    # its adaptation's "Comics" genres). The stored contributor links are different: the owner's
    # repair set them, so a role the work already has is trusted (above).
    raw_genres = [str(g) for record in behind.values() for g in record.get("genres") or []]
    comics = sorted({g for g in raw_genres if any(word in g.casefold() for word in COMICS_GENRE_WORDS)})
    if comics:
        reasons.append(
            f"the record has a comics genre ({', '.join(comics)}); if the work really is the comic, mark its "
            "line accept-other-edition"
        )
    years = {name: _record_year(behind.get(name)) for name in (HARDCOVER, OPEN_LIBRARY)}
    if None not in years.values() and abs(years[HARDCOVER] - years[OPEN_LIBRARY]) > YEAR_MARGIN:
        reasons.append(
            f"the first-publication years disagree by more than {YEAR_MARGIN} years (Hardcover "
            f"{years[HARDCOVER]}, Open Library {years[OPEN_LIBRARY]})"
        )
    return reasons


def plan_rebuild(catalog: Catalog, inputs: PlanInputs) -> Plan:
    """Decide every operation. Pure: the same catalog and inputs always give the same plan.

    Args:
        catalog: The named works as they are.
        inputs: The named works and the recorded answers.

    Returns:
        The plan.

    Raises:
        PlanError: The inputs contradict themselves.
    """
    answers = _validate(inputs)
    manager, stubs = _recorded_manager()
    plan = Plan(inputs=inputs)
    differences: list[dict[str, Any]] = []
    series_kept: list[dict[str, Any]] = []
    same_book: list[dict[str, Any]] = []

    for work_id in inputs.work_ids:
        row = catalog.works.get(work_id)

        if row is None:
            _leave(plan, work_id, row, WORK_GONE, "the work is no longer in the catalog")
            continue
        credits = tuple(row.authors[:MAX_CREDITS])
        if not credits:
            _leave(plan, work_id, row, NO_AUTHOR_CREDIT, "the work has no Author credit")
            continue
        if row.twins:
            _leave(
                plan,
                work_id,
                row,
                TWIN,
                "another work has exactly this title and a contributor named as one of its Author credits",
                {"twins": [{"work_id": other, "title": title} for other, title in row.twins]},
            )
            continue
        if row.pending_merges:
            _leave(
                plan,
                work_id,
                row,
                PENDING_MERGE,
                "detected_duplicates names this work; the works merge decides first",
                {"pending_merge_with": list(row.pending_merges)},
            )
            continue
        answer = answers.get(work_id)
        if answer is None:
            _leave(plan, work_id, row, NOT_ASKED, "no answer is recorded for this work")
            continue
        if (answer.title, answer.credits) != (row.title, credits):
            _leave(
                plan,
                work_id,
                row,
                STALE_ANSWER,
                f"the answer was recorded for {answer.title!r} under {list(answer.credits)}; the work is now "
                f"{row.title!r} under {list(credits)}",
            )
            continue
        verdicts = [_judge_credit(row.title, credit, manager, stubs) for credit in answer.by_credit]
        lines = [line for verdict in verdicts for line in verdict.lines]
        asked = {"credits_asked": list(credits), "sources": lines}
        if answer.failed:
            _leave(plan, work_id, row, SOURCE_FAILED, "a source did not answer; the next dry run asks again", asked)
            continue
        supported = [verdict for verdict in verdicts if verdict.support]
        if not supported:
            any_record = any(line["status"] == RECORD for line in lines)
            reason = (
                "no source the wrong-book guard accepts lists its Author credit"
                if any_record
                else "no source has a record of this title under its Author credit"
            )
            _leave(plan, work_id, row, NOT_FOUND, reason, asked)
            continue
        books = {
            record.get("hardcover_book_id")
            for verdict in supported
            for stub, record in verdict.found
            if stub.source_name == HARDCOVER and stub.source_name in {name for _p, name in verdict.support}
        }
        books.discard(None)
        if len(books) > 1:
            _leave(
                plan, work_id, row, AMBIGUOUS, f"the credits lead to different Hardcover books ({sorted(books)})", asked
            )
            continue
        # min() keeps the first of equals: name order.
        chosen = min(supported, key=lambda v: (-len(v.support), [place for place, _n in v.support]))
        behind = [name for _place, name in chosen.support]
        records = [(stub, record) for stub, record in chosen.found if stub.source_name in behind]
        merged = manager.merge(records, title=row.title, author=chosen.credit, format=ASK_FORMAT)
        new = _fresh_details(merged, row.title)
        found = {
            **asked,
            "chosen_credit": chosen.credit,
            "sources_behind_it": behind,
            "fresh_record_contributors": _by_role(
                (c.get("name"), c.get("role") or AUTHOR_ROLE)
                for c in merged.get("contributors") or []
                if isinstance(c, dict) and isinstance(c.get("name"), str)
            ),
        }
        if new.empty():
            _leave(
                plan,
                work_id,
                row,
                FRESH_RECORD_EMPTY,
                "the fresh record gives no year, description, genre or mood",
                found,
            )
            continue
        behind_records = {stub.source_name: record for stub, record in records}
        thin = thin_reasons(behind_records, new)
        if thin:
            _leave(
                plan,
                work_id,
                row,
                THIN_RECORD,
                f"the fresh record is too thin to replace what is stored: {'; '.join(thin)}",
                {**found, "thin_because": thin, "details": _details_side_by_side(row.details, new)},
            )
            continue
        other = other_edition_reasons(row, behind_records, merged)
        accepted = work_id in inputs.accept_other_edition
        if other and not accepted:
            _leave(
                plan,
                work_id,
                row,
                POSSIBLE_OTHER_EDITION,
                f"the fresh record looks like another edition: {'; '.join(other)}",
                {**found, "other_edition_because": other, "details": _details_side_by_side(row.details, new)},
            )
            continue
        found = {**found, "accepted_as_other_edition": accepted}
        if new.normalized() == row.details.normalized():
            _leave(
                plan,
                work_id,
                row,
                ALREADY_MATCHES,
                "the stored details equal the fresh record",
                {**found, "details": _details_side_by_side(row.details, new)},
            )
            continue
        same = row.details.year is not None and row.details.year == new.year
        same = same and descriptions_overlap(row.details.description, new.description)
        _plan_rebuild_of(plan, row, new, {**found, "probably_same_book": same})
        if same:
            same_book.append({"work_id": work_id, "title": row.title})
        diff = _contributor_differences(row, merged)
        if diff is not None:
            differences.append(diff)
        if row.survivors.get("series_links"):
            series_kept.append({"work_id": work_id, "title": row.title, "series_links": row.survivors["series_links"]})
    for author_id in plan.recompute:
        plan.tokens.add((RECOMPUTE_AUTHOR_PROFILE, author_id))
    plan.report_only = {
        "contributor_differences": differences,
        "series_links_kept": series_kept,
        "probably_same_book": same_book,
    }
    return plan


def _plan_rebuild_of(plan: Plan, row: WorkRow, new: Details, found: Mapping[str, Any]) -> None:
    work_id = row.work_id
    plan.rebuilds[work_id] = new
    plan.rows[work_id] = row
    plan.tokens.add((SET_DETAILS, work_id, row.details.fingerprint(), new.fingerprint()))
    plan.tokens.add((KEEP_CONTRIBUTORS, work_id, _digest(sorted(row.contributors))))
    if row.tropes:
        plan.tokens.add((DELETE_TROPE_LINKS, work_id, str(len(row.tropes)), _digest(sorted(row.tropes))))
    if row.has_style:
        plan.tokens.add(
            (DELETE_WORK_STYLE, work_id, str(row.style_links), row.style_record or "", row.style_fingerprint)
        )
        plan.recompute.update(author_id for author_id, _n, role in row.contributors if role == AUTHOR_ROLE)
    plan.tokens.add((RESET_DEEP_PASS, work_id, row.deep_enriched_at or ""))
    for edition in row.editions:
        if edition.format is None:
            plan.tokens.add((KEEP_EDITION, edition.edition_id, work_id, edition.fingerprint()))
            continue
        plan.tokens.add((CLEAR_EDITION, edition.edition_id, work_id, edition.fingerprint()))
        if edition.has_style:
            plan.tokens.add(
                (
                    DELETE_EDITION_STYLE,
                    edition.edition_id,
                    str(edition.style_links),
                    edition.style_record or "",
                    edition.style_fingerprint,
                )
            )
    plan.sections.append(
        {
            "work_id": work_id,
            "title": row.title,
            "class": REBUILD,
            "reason": "found under its Author credit; the stored details differ from the fresh record",
            **found,
            "details": _details_side_by_side(row.details, new),
            "contributors": {
                "stored": _by_role((n, r) for _i, n, r in row.contributors),
                "fresh_record": found["fresh_record_contributors"],
                "changed_by_the_apply": False,
            },
            "editions": [
                {
                    **_edition_json(e),
                    "after_apply": "ISBN, page count, length, date and narrator links cleared"
                    if e.format is not None
                    else "left as it is (no format)",
                }
                for e in row.editions
            ],
            "editions_not_cleared": [
                {"edition_id": e.edition_id, "reason": "it has no format, so the fill could never refill it"}
                for e in row.editions
                if e.format is None
            ],
            "deleted": {
                "trope_links": len(row.tropes),
                "work_style_tag_links": row.style_links,
                "work_scout_record": row.style_record is not None,
                "edition_style_tag_links": sum(e.style_links for e in row.cleared_editions),
                "edition_scout_records": sum(1 for e in row.cleared_editions if e.style_record is not None),
                "narrator_links": sum(len(e.narrators) for e in row.cleared_editions),
            },
            "kept": {
                "editions": len(row.editions),
                "reading_history": row.survivors.get("reading_history", 0),
                "to_read": row.survivors.get("to_read", 0),
                "suggestions": row.survivors.get("suggestions", 0),
                "import_rows": row.survivors.get("import_rows", 0),
                "series_links": row.survivors.get("series_links", 0),
            },
            "deep_pass": {"deep_enriched_at_now": row.deep_enriched_at, "after_apply": None},
        }
    )


def _contributor_differences(row: WorkRow, merged: Mapping[str, Any]) -> dict[str, Any] | None:
    """REPORT ONLY: where the stored links and the fresh record's contributors differ."""
    on_record = [
        (c["name"], c.get("role") or AUTHOR_ROLE)
        for c in merged.get("contributors") or []
        if isinstance(c, dict) and isinstance(c.get("name"), str)
    ]
    stored_missing = [
        {"author_id": author_id, "name": name, "role": role, "remove_line": f"{row.work_id} {author_id} {role}"}
        for author_id, name, role in sorted(row.contributors, key=lambda c: (c[2], c[1].casefold(), c[0]))
        if not any(r == role and _same_person(name, n) for n, r in on_record)
    ]
    record_missing = [
        {"name": name, "role": role}
        for name, role in on_record
        if not any(r == role and _same_person(name, n) for _i, n, r in row.contributors)
    ]
    if not stored_missing and not record_missing:
        return None
    return {
        "work_id": row.work_id,
        "title": row.title,
        "stored_not_on_record": stored_missing,
        "on_record_not_stored": record_missing,
    }


# --- report -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply or a queue run."""

    generated_at: str
    database: str
    inputs: PlanInputs
    operations: tuple[Token, ...]
    # What the reviewer read (`reviewed_sections`), as it is in the file.
    reviewed: Mapping[str, Any] = field(default_factory=dict)


def reviewed_sections(plan: Plan) -> dict[str, Any]:
    """The parts of a report a human reads, as plain JSON: every work's section, the report-only
    lists, the summary (without the run's own figures) and the archive. The apply renders these
    from its own plan and refuses unless the file holds exactly them (`check_reviewed`)."""
    summary = summarize(plan)
    payload = {"works": plan.sections, "report_only": plan.report_only, "summary": summary, "archive": plan.archive}
    return json.loads(json.dumps(payload, default=str))


def check_reviewed(report: Report, plan: Plan) -> None:
    """Refuse unless the report's reviewed sections are what this plan renders.

    The hash covers only the recorded answers and the operations. Without this, a section shown
    to the reviewer (a `details.new`, a count) could be edited and still be applied, and an edit
    of a recorded answer with its hash recomputed would apply something the sections do not
    show. What remains: the recorded answers are the trusted input, and the SHA-256 the dry run
    printed is what pins them; an edit that changes the answers AND every section to match is a
    different report, which only that pin refuses.

    Raises:
        RepairRefusedError: The file's sections differ from the plan's.
    """
    rendered = reviewed_sections(plan)
    paths = [path for name in rendered for path in _diff_paths(report.reviewed.get(name), rendered[name], name)]
    if paths:
        shown = ", ".join(paths[:REFUSAL_PATHS_SHOWN])
        more = f" and {len(paths) - REFUSAL_PATHS_SHOWN} more" if len(paths) > REFUSAL_PATHS_SHOWN else ""
        raise RepairRefusedError(
            f"the report's sections differ from what was reviewed against what the apply would do, at {shown}{more}; "
            "nothing was changed. The usual cause is a change in the database since the dry run (a logged read, a "
            "new suggestion, To Read or import row, a series link, a new detected_duplicates row, a left-alone "
            "work's details, a renamed style tag); a new dry run with the same checkpoint makes no request. If "
            "nothing changed, the report was edited."
        )


REFUSAL_PATHS_SHOWN = 5


def _diff_paths(file_value: Any, plan_value: Any, path: str) -> list[str]:
    """Where two JSON values differ, as paths (`works[<work id>].kept.suggestions`). A list of
    objects that all carry a `work_id` is compared by work id."""
    if isinstance(file_value, dict) and isinstance(plan_value, dict):
        return [
            p
            for key in sorted(set(file_value) | set(plan_value))
            for p in _diff_paths(file_value.get(key), plan_value.get(key), f"{path}.{key}")
        ]
    if isinstance(file_value, list) and isinstance(plan_value, list):
        keyed = all(isinstance(item, dict) and "work_id" in item for item in [*file_value, *plan_value])
        if keyed and (file_value or plan_value):
            first = {item["work_id"]: item for item in file_value}
            second = {item["work_id"]: item for item in plan_value}
            return [
                p
                for key in sorted(set(first) | set(second))
                for p in _diff_paths(first.get(key), second.get(key), f"{path}[{key}]")
            ]
        if len(file_value) == len(plan_value):
            return [
                p
                for i, (a, b) in enumerate(zip(file_value, plan_value, strict=True))
                for p in _diff_paths(a, b, f"{path}[{i}]")
            ]
    return [] if file_value == plan_value else [path]


def plan_sha256(inputs: PlanInputs, operations: Sequence[Token]) -> str:
    """SHA-256 over the inputs (the named works and the recorded answers) and the sorted tokens."""
    return merge_repair.plan_sha256(inputs.to_json(), operations)


def summarize(plan: Plan, run: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The counts the report states and a test checks against the database."""
    by_class = Counter(entry["class"] for entry in plan.sections)
    rebuilt = [entry for entry in plan.sections if entry["class"] == REBUILD]
    deleted = Counter()
    for entry in rebuilt:
        deleted.update(entry["deleted"])
    summary = {
        "works_named": len(plan.inputs.work_ids),
        "by_class": {name: by_class.get(name, 0) for name in CLASSES},
        "trope_links_deleted": deleted["trope_links"],
        "work_style_tag_links_deleted": deleted["work_style_tag_links"],
        "work_scout_records_deleted": deleted["work_scout_record"],
        "edition_style_tag_links_deleted": deleted["edition_style_tag_links"],
        "edition_scout_records_deleted": deleted["edition_scout_records"],
        "narrator_links_deleted": deleted["narrator_links"],
        "editions_cleared": sum(entry["kept"]["editions"] - len(entry["editions_not_cleared"]) for entry in rebuilt),
        "editions_not_cleared": sum(len(entry["editions_not_cleared"]) for entry in rebuilt),
        "probably_same_book": sum(1 for entry in rebuilt if entry.get("probably_same_book")),
        "planned_with_a_field_cleared": sum(1 for entry in rebuilt if entry["details"]["cleared"]),
        "author_profiles_recomputed": len(plan.recompute),
        "operations": len(plan.tokens),
        "by_operation": plan.counts(),
        "report_only": {name: len(items) for name, items in plan.report_only.items()},
    }
    if run is not None:
        summary["run"] = dict(run)
    return summary


def serialize_report(plan: Plan, *, generated_at: str, database: str, run: Mapping[str, Any] | None = None) -> str:
    """Render the report an operator reviews and `--apply` / `--queue` read back."""
    operations = plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "classes": CLASSES,
        "summary": summarize(plan, run),
        "works": plan.sections,
        "report_only": plan.report_only,
        # Every row the apply deletes or overwrites, in full. Not part of the hash.
        "archive": plan.archive,
        "inputs": plan.inputs.to_json(),
        "plan_sha256": plan_sha256(plan.inputs, operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False, default=str) + "\n"


def parse_report(report_text: str, *, verify_hash: bool = True) -> Report:
    """Read back a report written by `serialize_report`.

    Args:
        report_text: The report.
        verify_hash: Check the recorded answers and operations against the report's own hash
            (always, except for a test that builds an edited report).

    Raises:
        ReportError: Not this tool's report, malformed, or edited after it was written.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a work-rebuild report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (
        ("generated_at", str),
        ("database", str),
        ("inputs", dict),
        ("operations", list),
        ("summary", dict),
    ):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    raw = payload["inputs"]
    try:
        work_ids = raw.get("work_ids")
        answers = raw.get("answers")
        if not isinstance(work_ids, list) or not isinstance(answers, list):
            raise ReportError("the report's inputs are malformed")
        inputs = PlanInputs(
            work_ids=tuple(canonical(w, "a named work") for w in work_ids),
            answers=tuple(Answer.from_json(a) for a in answers),
            accept_other_edition=tuple(
                canonical(w, "a work accepted as the other edition") for w in raw.get("accept_other_edition") or []
            ),
        )
    except (PlanError, ValueError) as error:
        raise ReportError(f"the report's inputs are malformed: {error}") from error
    operations = []
    for index, token in enumerate(payload["operations"]):
        if (
            not (isinstance(token, list) and token and all(isinstance(v, str) for v in token))
            or token[0] not in OPERATIONS
        ):
            raise ReportError(f"operation {index} is malformed: {token!r}")
        operations.append(tuple(token))
    if len(set(operations)) != len(operations):
        raise ReportError("an operation is listed more than once")
    if verify_hash and payload.get("plan_sha256") != plan_sha256(inputs, operations):
        raise ReportError(
            "the inputs and operations do not match the report's own hash: the report was edited after it was "
            "written. Run a new dry run and review that report."
        )
    if verify_hash and payload["summary"].get("operations") != len(operations):
        raise ReportError("the summary's operation count does not match the operations listed")
    summary = {k: v for k, v in payload["summary"].items() if k != "run"}
    reviewed = {
        "works": payload.get("works"),
        "report_only": payload.get("report_only"),
        "summary": summary,
        "archive": payload.get("archive"),
    }
    return Report(payload["generated_at"], payload["database"], inputs, tuple(sorted(operations)), reviewed)


# --- the input file ---------------------------------------------------------------------------------


def parse_works_file(content: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """One work id a line; blank lines and `#` comments ignored. A line may add the one flag
    `accept-other-edition`: the operator states that the work IS the other edition (the
    adaptation, the illustrated edition) the other-edition check would take the record for.

    Returns:
        (the work ids, the ones accepted as the other edition), each sorted.

    Raises:
        PlanError: A line that is not a work id with at most that flag, a work named twice, no
            work, or more than `MAX_WORKS`.
    """
    ids = []
    accepted = []
    for line in input_lines(content):
        fields = line.split()
        if len(fields) == 2 and fields[1] != ACCEPT_OTHER_EDITION:
            raise PlanError(f"the only flag a line may carry is {ACCEPT_OTHER_EDITION!r}: {line!r}")
        if len(fields) == 2:
            accepted.append(canonical(fields[0], f"works line {line!r}"))
        elif len(fields) != 1:
            raise PlanError(
                f"a line names only a work id (the title can follow a #): {line!r}. The work is scouted under its "
                "Author credits as stored; correct a wrong credit with the author-credit repair first"
            )
        ids.append(canonical(fields[0], f"works line {line!r}"))
    if not ids:
        raise PlanError("the works file names no work")
    if len(set(ids)) != len(ids):
        raise PlanError("a work is named more than once in the works file")
    if len(ids) > MAX_WORKS:
        raise PlanError(f"the works file names {len(ids)} works; at most {MAX_WORKS} are rebuilt in one report")
    return tuple(sorted(ids)), tuple(sorted(accepted))


# --- the checkpoint ---------------------------------------------------------------------------------


class Checkpoint:
    """The answers fetched so far, in a local JSON-lines file: a header line, then one line per
    answer, each flushed to disk before the next request. A later line for a work replaces an
    earlier one. Catalog data only."""

    def __init__(self, path: Path, database: str):
        self.path = path
        self.database = database
        self._answers: dict[str, Answer] = {}
        # The Hardcover lookup version each kept answer was given by (None: before versions).
        self._lookup: dict[str, int | None] = {}

    @classmethod
    def open(cls, where: str, database: str, *, accept_database: str | None = None) -> Checkpoint:
        """Open the checkpoint, creating it when it is not there.

        Raises:
            RepairRefusedError: Not a local path, another tool's or another database's file
                (unless `accept_database` names it), or a damaged line other than a torn last one.
        """
        try:
            parsed = report_store.parse_location(where)
        except ValueError as error:
            raise RepairRefusedError(str(error)) from error
        if not isinstance(parsed, Path):
            raise RepairRefusedError("--checkpoint is a local file: it is appended to after every answer")
        checkpoint = cls(parsed, database)
        header = {"tool": TOOL_NAME, "checkpoint_version": CHECKPOINT_VERSION, "database": database}
        try:
            if not parsed.exists():
                parsed.parent.mkdir(parents=True, exist_ok=True)
                with parsed.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(json.dumps(header, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                return checkpoint
            complete, _, tail = parsed.read_bytes().rpartition(b"\n")
            whole = complete.decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise RepairRefusedError(f"cannot use the checkpoint {parsed}: {error}") from error
        lines = whole.split("\n") if whole else []
        try:
            found = json.loads(lines[0]) if lines else None
        except json.JSONDecodeError:
            found = None
        other = {**header, "database": accept_database} if accept_database else None
        if found != header and (other is None or found != other):
            raise RepairRefusedError(
                f"{parsed} is not this tool's checkpoint for {database} (its first line is "
                f"{(lines[0] if lines else '')[:200]!r}); choose another --checkpoint, or, if it was made against a "
                "copy of this database, pass --accept-checkpoint-database '<its database>'"
            )
        checkpoint.database = found["database"]
        for number, line in enumerate(lines[1:], start=2):
            try:
                entry = json.loads(line)
                answer = Answer.from_json(entry["answer"])
            except (ValueError, KeyError, TypeError, PlanError) as error:
                raise RepairRefusedError(
                    f"line {number} of the checkpoint {parsed} is not an answer ({type(error).__name__}); the file is "
                    "damaged. Move it away and start a new one, or remove that line"
                ) from error
            checkpoint._answers[answer.work_id] = answer
            checkpoint._lookup[answer.work_id] = entry.get("hardcover_lookup_version")
        if tail:
            # A run that died mid-write left an incomplete last line: cut it off, so the next
            # answer starts a line of its own. That work is asked about again.
            try:
                with parsed.open("r+b") as handle:
                    handle.truncate(len(complete) + 1)
            except OSError as error:
                raise RepairRefusedError(f"cannot repair the checkpoint {parsed}: {error}") from error
        return checkpoint

    def add(self, answer: Answer) -> None:
        line = json.dumps(
            {
                "work_id": answer.work_id,
                "hardcover_lookup_version": HARDCOVER_LOOKUP_VERSION,
                "answer": answer.to_json(),
            },
            ensure_ascii=False,
        )
        with self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._answers[answer.work_id] = answer
        self._lookup[answer.work_id] = HARDCOVER_LOOKUP_VERSION

    def latest(self, work_id: str) -> Answer | None:
        """The last answer kept for the work, whatever its state (the report shows it). None for
        an answer from an older Hardcover lookup (GH #230): a run that stopped before asking
        again leaves that work unplanned rather than plan from the old scout's record."""
        if self._lookup.get(work_id) != HARDCOVER_LOOKUP_VERSION:
            return None
        return self._answers.get(work_id)

    def reusable(self, row: WorkRow) -> Answer | None:
        """The kept answer, when it is to the question asked now and no source failed."""
        answer = self._answers.get(row.work_id)
        if answer is None or answer.failed:
            return None
        if (answer.title, answer.credits) != (row.title, tuple(row.authors[:MAX_CREDITS])):
            return None
        # GH #230: an answer from an older Hardcover lookup is asked again. The whole work is
        # (one answer a work, all three sources); Google Books' and Open Library's lookups did
        # not change, so for them that is a repeat of the same question.
        if self._lookup.get(row.work_id) != HARDCOVER_LOOKUP_VERSION:
            return None
        return answer

    def older_lookup(self, row: WorkRow) -> bool:
        """Whether the kept answer to this question was given by an older Hardcover lookup."""
        answer = self._answers.get(row.work_id)
        if answer is None or answer.failed or self._lookup.get(row.work_id) == HARDCOVER_LOOKUP_VERSION:
            return False
        return (answer.title, answer.credits) == (row.title, tuple(row.authors[:MAX_CREDITS]))


# --- asking -----------------------------------------------------------------------------------------


def catalog_scouts() -> list:
    """The three catalog sources the fast pass asks, in its order. Nothing here can call a
    model: no web-identify fallback, no grounded scout, no audiobook model scout."""
    return [HardcoverScout(), GoogleBooksScout(), OpenLibraryScout()]


class _Watch:
    """Counts each source's requests and notes the failures its scout swallows.

    Hardcover: through the series backfill's pacer (spaced requests, and every GraphQL answer
    that was not one). Google Books: its session's requests (its scout answers a failed
    request with "nothing"). Open Library: its `_fetch_json` (its search swallows a failure)."""

    def __init__(self, scouts: Sequence, interval: float, sleep: Callable[[float], None], clock: Callable[[], float]):
        self._counts: Counter[str] = Counter()
        self._failures: Counter[str] = Counter()
        self.hardcover: _Paced | None = None
        for scout in scouts:
            name = getattr(scout, "source_name", type(scout).__name__)
            if name == HARDCOVER:
                self.hardcover = _Paced(scout, interval, sleep, clock)
            elif name == GOOGLE_BOOKS:
                self._wrap_session(scout)
            elif name == OPEN_LIBRARY:
                self._wrap_fetch(scout)
            else:
                raise RepairRefusedError(f"{name} is not one of the three catalog sources {list(SOURCES)}")

    def _wrap_session(self, scout) -> None:
        session = scout._session
        inner = session.request

        def watched(method, url, **kwargs):
            self._counts[GOOGLE_BOOKS] += 1
            try:
                response = inner(method, url, **kwargs)
            except Exception:
                self._failures[GOOGLE_BOOKS] += 1
                raise
            if not 200 <= getattr(response, "status_code", 0) < 300:
                self._failures[GOOGLE_BOOKS] += 1
            return response

        session.request = watched

    def _wrap_fetch(self, scout) -> None:
        inner = scout._fetch_json

        def watched(method, url, **kwargs):
            self._counts[OPEN_LIBRARY] += 1
            try:
                return inner(method, url, **kwargs)
            except Exception:
                self._failures[OPEN_LIBRARY] += 1
                raise

        scout._fetch_json = watched

    def requests(self, name: str) -> int:
        if name == HARDCOVER:
            return self.hardcover.requests if self.hardcover else 0
        return self._counts[name]

    def failures(self, name: str) -> int:
        return self._failures[name]

    def refusals(self) -> list[tuple[str, str]]:
        return list(self.hardcover.refusals) if self.hardcover else []


def ask_about(row: WorkRow, scouts: Sequence, watch: _Watch, *, now: Callable[[], str] = _now) -> Answer:
    """One work's answer: each source in turn, under each Author credit in name order. Call
    with NO database session open. The asking of this work stops at the first source that did
    not answer: what the rest would have said is not needed, since the work is not planned."""
    credits = tuple(row.authors[:MAX_CREDITS])
    before = {name: watch.requests(name) for name in SOURCES}
    by_credit: list[CreditAnswer] = []
    stopped = False
    for credit in credits:
        sources: dict[str, SourceAnswer] = {}
        for scout in scouts:
            name = scout.source_name
            failures_before, refusals_before = watch.failures(name), len(watch.refusals())
            try:
                record = scout.search(row.title, credit, format=ASK_FORMAT)
            except Exception as error:  # noqa: BLE001 - one work's failure is recorded, not fatal
                sources[name] = SourceAnswer(FAILED, detail=f"{type(error).__name__}: {error}"[:300])
                stopped = True
                break
            refused = watch.refusals()[refusals_before:]
            said = "; ".join(dict.fromkeys(message for _kind, message in refused))
            if watch.failures(name) > failures_before:
                sources[name] = SourceAnswer(FAILED, detail="a request failed or was not sent")
            elif isinstance(record, dict) and record.get("lookup_incomplete") is True:
                # GH #230: Hardcover's second search got no answer and the scout kept page 1's
                # pick. Not an answer to keep: what the full lookup finds is not known.
                sources[name] = SourceAnswer(
                    FAILED, detail="Hardcover's lookup did not finish (its second search failed)"
                )
            elif any(kind == SEARCH_REQUEST for kind, _m in refused) or (refused and not record):
                sources[name] = SourceAnswer(FAILED, detail=f"Hardcover refused a request ({said})"[:300])
            elif record:
                sources[name] = SourceAnswer(RECORD, record=trim_record(record))
            else:
                sources[name] = SourceAnswer(NO_RECORD)
            if sources[name].status == FAILED:
                stopped = True
                break
        by_credit.append(CreditAnswer(credit, sources))
        if stopped:
            break
    return Answer(
        work_id=row.work_id,
        title=row.title,
        credits=credits,
        by_credit=tuple(by_credit),
        requests={name: watch.requests(name) - before[name] for name in SOURCES},
        asked_at=now(),
    )


@dataclass(frozen=True)
class AskOutcome:
    """How one round of asking went: works asked, Hardcover requests, why it stopped early."""

    asked: int
    requests: int
    stopped: str | None = None
    by_source: Mapping[str, int] = field(default_factory=dict)


def ask_all(
    works: Mapping[str, WorkRow],
    scouts: Sequence,
    *,
    on_answer: Callable[[Answer], None],
    interval: float = DEFAULT_REQUEST_INTERVAL,
    max_requests: int = DEFAULT_MAX_REQUESTS,
    stop_after_failures: int = DEFAULT_STOP_AFTER_FAILURES,
    sleep: Callable[[float], None] | None = None,
    clock: Callable[[], float] | None = None,
    now: Callable[[], str] = _now,
    progress: Callable[[str], None] = print,
) -> AskOutcome:
    """Ask about each work, in id order. Call with NO database session open.

    Args:
        works: The works to ask about (each has an Author credit).
        scouts: The three catalog sources (`catalog_scouts`); their request seams are wrapped.
        on_answer: Called with each answer as soon as it is had (the checkpoint).
        interval: Least seconds between two Hardcover requests.
        max_requests: Stop before a work whose worst case would pass this many Hardcover requests.
        stop_after_failures: Stop after this many works in a row had a source fail.
        sleep: How to wait; `time.sleep` when None.
        clock: A clock that only moves forward; `time.monotonic` when None.
    """
    sleep = sleep or time.sleep
    watch = _Watch(scouts, interval, sleep, clock or time.monotonic)
    asked = failures = 0
    for work_id in sorted(works):
        row = works[work_id]
        if failures:
            # Open Library pauses itself after a failed request and refuses every request
            # until then; asking the next work at once would only fail it too.
            sleep(FAILURE_PAUSE_SECONDS + 1)
        worst = WORST_HARDCOVER_REQUESTS_PER_CREDIT * len(row.authors[:MAX_CREDITS])
        spent = watch.requests(HARDCOVER)
        if spent + worst > max_requests:
            return AskOutcome(
                asked,
                spent,
                f"the request budget (--max-requests {max_requests}) is used up",
                {name: watch.requests(name) for name in SOURCES},
            )
        answer = ask_about(row, scouts, watch, now=now)
        on_answer(answer)
        asked += 1
        failures = failures + 1 if answer.failed else 0
        progress(f"  {asked} of {len(works)}: {row.title!r} ({watch.requests(HARDCOVER)} Hardcover requests so far)")
        if failures >= stop_after_failures:
            return AskOutcome(
                asked,
                watch.requests(HARDCOVER),
                f"a source failed for {failures} works in a row",
                {name: watch.requests(name) for name in SOURCES},
            )
    return AskOutcome(asked, watch.requests(HARDCOVER), None, {name: watch.requests(name) for name in SOURCES})


# --- database ---------------------------------------------------------------------------------------


def catalog_statements(work_ids: Sequence[str | UUID]) -> dict[str, Any]:
    """The reads a plan is made from; every one names its columns."""
    ids = [UUID(str(w)) for w in work_ids]
    edition_of_work = select(Edition.id).where(Edition.work_id.in_(ids))
    return {
        "works": select(
            Work.id,
            Work.title,
            Work.original_publication_year,
            Work.description,
            Work.genres,
            Work.moods,
            Work.deep_enriched_at,
        ).where(Work.id.in_(ids)),
        "contributors": select(WorkContributor.work_id, WorkContributor.author_id, Author.name, WorkContributor.role)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(ids)),
        "editions": select(
            Edition.id,
            Edition.work_id,
            Edition.format,
            Edition.isbn_13,
            Edition.page_count,
            Edition.audio_minutes,
            Edition.publication_date,
        ).where(Edition.work_id.in_(ids)),
        "narrators": select(edition_narrators.c.edition_id, edition_narrators.c.narrator_id, Narrator.name)
        .join(Narrator, Narrator.id == edition_narrators.c.narrator_id)
        .where(edition_narrators.c.edition_id.in_(edition_of_work)),
        "tropes": select(
            WorkTrope.work_id,
            WorkTrope.trope_id,
            Trope.name,
            Trope.status,
            WorkTrope.relevance_score,
            WorkTrope.justification,
        )
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(ids)),
        "reading_history": select(Edition.work_id, func.count(ReadingHistory.id))
        .join(Edition, Edition.id == ReadingHistory.edition_id)
        .where(Edition.work_id.in_(ids))
        .group_by(Edition.work_id),
        "to_read": select(ToRead.work_id, func.count(ToRead.id))
        .where(ToRead.work_id.in_(ids))
        .group_by(ToRead.work_id),
        "suggestions": select(Suggestions.work_id, func.count(Suggestions.id))
        .where(Suggestions.work_id.in_(ids))
        .group_by(Suggestions.work_id),
        "import_rows": select(ImportRow.work_id, func.count(ImportRow.id))
        .where(ImportRow.work_id.in_(ids))
        .group_by(ImportRow.work_id),
        # Every contributor (any role) of every work whose title is one of the named works': the
        # deep pass's write matches on exactly these (`twins_of`).
        "same_titles": select(Work.id, Work.title, Author.name)
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(Work.title.in_(select(Work.title).where(Work.id.in_(ids)))),
        "detected_duplicates": select(DetectedDuplicate.work_id_a, DetectedDuplicate.work_id_b).where(
            or_(DetectedDuplicate.work_id_a.in_(ids), DetectedDuplicate.work_id_b.in_(ids))
        ),
        "series_links": select(WorkSeries.work_id, func.count(WorkSeries.series_id))
        .where(WorkSeries.work_id.in_(ids))
        .group_by(WorkSeries.work_id),
        "work_style_tags": select(
            WorkStyleTag.work_id, WorkStyleTag.vocabulary_id, WorkStyleTag.provenance, WorkStyleTag.scouted_at
        ).where(WorkStyleTag.work_id.in_(ids)),
        "work_style_records": select(
            StyleScoutRecord.work_id,
            StyleScoutRecord.outcome,
            StyleScoutRecord.scouted_at,
            StyleScoutRecord.attempts,
            StyleScoutRecord.last_failed_at,
        ).where(StyleScoutRecord.work_id.in_(ids)),
        "edition_style_tags": select(
            EditionStyleTag.edition_id,
            EditionStyleTag.vocabulary_id,
            EditionStyleTag.provenance,
            EditionStyleTag.scouted_at,
        ).where(EditionStyleTag.edition_id.in_(edition_of_work)),
        "edition_style_records": select(
            StyleScoutRecord.edition_id,
            StyleScoutRecord.outcome,
            StyleScoutRecord.scouted_at,
            StyleScoutRecord.attempts,
            StyleScoutRecord.last_failed_at,
        ).where(StyleScoutRecord.edition_id.in_(edition_of_work)),
    }


def _style_of(session: Session, statements: Mapping[str, Any], tags_key: str, records_key: str) -> dict[str, tuple]:
    """Owner id -> (tag links, record outcome, fingerprint of what a scout left)."""
    links: Counter[str] = Counter()
    records: dict[str, str] = {}
    parts: dict[str, list] = defaultdict(list)
    for row in session.execute(statements[tags_key]):
        owner = str(row[0])
        links[owner] += 1
        parts[owner].append(["tag", str(row.vocabulary_id), row.provenance, str(row.scouted_at)])
    for row in session.execute(statements[records_key]):
        owner = str(row[0])
        records[owner] = row.outcome
        parts[owner].append(["record", row.outcome, str(row.scouted_at), str(row.attempts), str(row.last_failed_at)])
    return {owner: (links[owner], records.get(owner), _digest(sorted(items))) for owner, items in parts.items()}


def load_catalog(session: Session, work_ids: Sequence[str]) -> Catalog:
    """Read the named works and everything about them the plan and the report need."""
    if not work_ids:
        return Catalog(works={})
    statements = catalog_statements(work_ids)
    contributors: dict[str, list] = defaultdict(list)
    for row in session.execute(statements["contributors"]):
        contributors[str(row.work_id)].append((str(row.author_id), row.name, row.role))
    narrators: dict[str, list] = defaultdict(list)
    for row in session.execute(statements["narrators"]):
        narrators[str(row.edition_id)].append((str(row.narrator_id), row.name))
    tropes: dict[str, list] = defaultdict(list)
    for row in session.execute(statements["tropes"]):
        tropes[str(row.work_id)].append(
            (str(row.trope_id), row.name, row.status, float(row.relevance_score), row.justification)
        )
    survivors: dict[str, dict[str, int]] = defaultdict(dict)
    same_titles = [(str(row.id), row.title, row.name) for row in session.execute(statements["same_titles"])]
    pending: dict[str, set[str]] = defaultdict(set)
    for a, b in session.execute(statements["detected_duplicates"]):
        pending[str(a)].add(str(b))
        pending[str(b)].add(str(a))
    for key in ("reading_history", "to_read", "suggestions", "import_rows", "series_links"):
        for work_id, count in session.execute(statements[key]):
            survivors[str(work_id)][key] = int(count)
    work_style: dict[str, tuple] = {}
    edition_style: dict[str, tuple] = {}
    if style_tag_merge.has_style_tables(session):
        work_style = _style_of(session, statements, "work_style_tags", "work_style_records")
        edition_style = _style_of(session, statements, "edition_style_tags", "edition_style_records")
    editions: dict[str, list[EditionRow]] = defaultdict(list)
    for row in session.execute(statements["editions"]):
        edition_id = str(row.id)
        links, record, fingerprint = edition_style.get(edition_id, (0, None, ""))
        editions[str(row.work_id)].append(
            EditionRow(
                edition_id=edition_id,
                format=row.format,
                isbn_13=row.isbn_13,
                page_count=row.page_count,
                audio_minutes=row.audio_minutes,
                publication_date=row.publication_date.isoformat() if row.publication_date else None,
                narrators=tuple(sorted(narrators.get(edition_id, []))),
                style_links=links,
                style_record=record,
                style_fingerprint=fingerprint,
            )
        )
    works: dict[str, WorkRow] = {}
    for row in session.execute(statements["works"]):
        work_id = str(row.id)
        links, record, fingerprint = work_style.get(work_id, (0, None, ""))
        authors = [name for _id, name, role in contributors.get(work_id, []) if role == AUTHOR_ROLE]
        works[work_id] = WorkRow(
            work_id=work_id,
            title=row.title,
            details=Details(
                year=row.original_publication_year,
                description=row.description,
                genres=tuple(row.genres or ()),
                moods=tuple(row.moods or ()),
            ),
            deep_enriched_at=row.deep_enriched_at.isoformat() if row.deep_enriched_at else None,
            contributors=tuple(sorted(contributors.get(work_id, []))),
            editions=tuple(sorted(editions.get(work_id, []), key=lambda e: e.edition_id)),
            tropes=tuple(sorted(tropes.get(work_id, []))),
            style_links=links,
            style_record=record,
            style_fingerprint=fingerprint,
            survivors=dict(survivors.get(work_id, {})),
            twins=tuple((other, row.title) for other in twins_of(work_id, row.title, authors, same_titles)),
            pending_merges=tuple(sorted(pending.get(work_id, ()))),
        )
    return Catalog(works=works)


def build_plan(session: Session, inputs: PlanInputs) -> Plan:
    """Plan from the database as this session sees it."""
    return plan_rebuild(load_catalog(session, inputs.work_ids), inputs)


_RECORD_COLUMNS = (
    "id",
    "scouted_at",
    "outcome",
    "outcome_reason",
    "search_fired",
    "search_queries",
    "research_attempts",
    "source_count",
    "verified",
    "memory_gate",
    "memory_gate_reason",
    "evidence_fields",
    "memory_fields",
    "empty_fields",
    "thin",
    "research_note",
    "attempts",
    "last_failed_at",
    "last_failure_reason",
    "prompt_versions",
)


def archive_statements(work_ids: Sequence[UUID], edition_ids: Sequence[UUID]) -> dict[str, Any]:
    """The reads that copy the style rows the apply deletes; every one names its columns."""

    def tags(model, owner):
        return (
            select(
                getattr(model, owner),
                model.vocabulary_id,
                model.entity,
                model.field,
                model.kind,
                StyleVocabularyTag.name.label("tag_name"),
                StyleVocabularyTag.status,
                model.provenance,
                model.scouted_at,
            )
            .join(StyleVocabularyTag, StyleVocabularyTag.id == model.vocabulary_id)
            .where(getattr(model, owner).in_(work_ids if owner == "work_id" else edition_ids))
        )

    def records(owner, ids):
        columns = [getattr(StyleScoutRecord, owner), *(getattr(StyleScoutRecord, name) for name in _RECORD_COLUMNS)]
        return select(*columns).where(getattr(StyleScoutRecord, owner).in_(ids))

    return {
        "work_style_tags": tags(WorkStyleTag, "work_id"),
        "work_scout_records": records("work_id", work_ids),
        "edition_style_tags": tags(EditionStyleTag, "edition_id"),
        "edition_scout_records": records("edition_id", edition_ids),
    }


def load_archive(session: Session, plan: Plan) -> dict[str, Any]:
    """Copy in full everything the plan's apply deletes or overwrites, read in the dry run's
    own snapshot. The work's old details, trope links, editions and narrator links come from
    the rows the plan was made from; the style rows are read here."""
    rows = [plan.rows[work_id] for work_id in sorted(plan.rebuilds)]
    archive: dict[str, Any] = {
        "works": [
            {
                "work_id": row.work_id,
                "title": row.title,
                **row.details.to_json(),
                "deep_enriched_at": row.deep_enriched_at,
            }
            for row in rows
        ],
        "trope_links": [
            {
                "work_id": row.work_id,
                "trope_id": trope_id,
                "trope_name": name,
                "trope_status": status,
                "relevance_score": score,
                "justification": why,
            }
            for row in rows
            for trope_id, name, status, score, why in row.tropes
        ],
        "editions": [{"work_id": row.work_id, **_edition_json(e)} for row in rows for e in row.cleared_editions],
        "narrator_links": [
            {"edition_id": e.edition_id, "narrator_id": narrator_id, "narrator_name": name}
            for row in rows
            for e in row.cleared_editions
            for narrator_id, name in e.narrators
        ],
    }
    for name in ("work_style_tags", "work_scout_records", "edition_style_tags", "edition_scout_records"):
        archive[name] = []
    work_ids = [UUID(row.work_id) for row in rows if row.has_style]
    edition_ids = [UUID(e.edition_id) for row in rows for e in row.cleared_editions if e.has_style]
    if (work_ids or edition_ids) and style_tag_merge.has_style_tables(session):
        for name, statement in archive_statements(work_ids, edition_ids).items():
            items = [{key: plain(value) for key, value in row.items()} for row in session.execute(statement).mappings()]
            archive[name] = sorted(items, key=lambda item: json.dumps(item, sort_keys=True, default=str))
    return archive


def details_update(work_id: str, new: Details):
    """The statement that writes a work's fresh details and clears its deep-pass stamp."""
    return (
        update(Work)
        .where(Work.id == UUID(work_id))
        .values(
            original_publication_year=new.year,
            description=new.description,
            genres=list(new.genres),
            moods=list(new.moods),
            deep_enriched_at=None,
        )
    )


def edition_clear(edition_id: str, work_id: str):
    """The statement that clears an edition's ISBN, page count, length and date (the row stays)."""
    return (
        update(Edition)
        .where(Edition.id == UUID(edition_id), Edition.work_id == UUID(work_id))
        .values(isbn_13=None, page_count=None, audio_minutes=None, publication_date=None)
    )


def _changed(session: Session, statement, expected: int, what: str, *, orm: bool = True) -> int:
    if orm:
        statement = statement.execution_options(synchronize_session=False)
    changed = session.execute(statement).rowcount
    if changed != expected:
        raise RepairRefusedError(f"{what} changed {changed} rows, not {expected}; rolled back, nothing was changed")
    return changed


def _delete_style(session: Session, entity: Entity, owner_id: str, expected: bool) -> int:
    done = service.delete_style_tags(session, entity, UUID(owner_id))
    if done.operation != (DROP if expected else NOTHING):
        raise RepairRefusedError(
            f"the style rows of {entity.value} {owner_id} changed since the plan; rolled back, nothing was changed"
        )
    return done.links_deleted + done.records_deleted


def execute_plan(session: Session, plan: Plan) -> dict[str, int]:
    """Carry out a plan in the caller's transaction. The caller commits.

    Returns:
        How many of each thing was written or deleted.
    """
    counts: Counter[str] = Counter()
    styled = style_tag_merge.has_style_tables(session)
    for work_id in sorted(plan.rebuilds):
        row, new = plan.rows[work_id], plan.rebuilds[work_id]
        counts["works_rebuilt"] += _changed(session, details_update(work_id, new), 1, f"the details of work {work_id}")
        counts["trope_links_deleted"] += _changed(
            session,
            delete(WorkTrope).where(WorkTrope.work_id == UUID(work_id)),
            len(row.tropes),
            f"trope links of {work_id}",
        )
        if styled:
            counts["work_style_rows_deleted"] += _delete_style(session, Entity.WORK, work_id, row.has_style)
        for edition in row.cleared_editions:
            counts["editions_cleared"] += _changed(
                session, edition_clear(edition.edition_id, work_id), 1, f"edition {edition.edition_id}"
            )
            counts["narrator_links_deleted"] += _changed(
                session,
                delete(edition_narrators).where(edition_narrators.c.edition_id == UUID(edition.edition_id)),
                len(edition.narrators),
                f"narrator links of edition {edition.edition_id}",
                orm=False,
            )
            if styled:
                counts["edition_style_rows_deleted"] += _delete_style(
                    session, Entity.EDITION, edition.edition_id, edition.has_style
                )
    counts["author_profiles_recomputed"] = style_tag_merge.recompute_author_profiles(
        session, [UUID(author_id) for author_id in plan.recompute]
    )
    return dict(counts)


def apply_report(session: Session, report: Report) -> tuple[Plan, dict[str, int]]:
    """Apply exactly the reviewed operations, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Not PostgreSQL; another apply of this tool or a style re-scout
            apply is running; the locks were not had in time; or the plan made now differs
            from the report (`DriftError`). Nothing was changed.
    """
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    session.execute(IDLE_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another work-rebuild apply is running; nothing was changed")
    if not session.execute(NO_RESCOUT_RUNNING, {"namespace": RESCOUT_LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("a style re-scout apply is running against this database; nothing was changed")
    try:
        session.execute(LOCK_TABLES)
        work_ids = [UUID(w) for w in report.inputs.work_ids]
        session.execute(select(Work.id).where(Work.id.in_(work_ids)).with_for_update())
        if style_tag_merge.has_style_tables(session):
            # Lock, then plan, then write: a style store landing while this waits is seen by the plan.
            for token in report.operations:
                if token[0] == SET_DETAILS:
                    service.lock_entity(session, Entity.WORK, UUID(token[1]))
            for token in report.operations:
                if token[0] == CLEAR_EDITION:
                    service.lock_entity(session, Entity.EDITION, UUID(token[1]))
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error
    plan = build_plan(session, report.inputs)
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    plan.archive = load_archive(session, plan)
    # What the human read is what is applied (the hash covers only the answers and the operations).
    check_reviewed(report, plan)
    return plan, execute_plan(session, plan)


# --- the queue --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class DueFill:
    """An edition fill to queue."""

    work_id: str
    edition_id: str
    format: str


@dataclass(frozen=True)
class DueDeepPass:
    """A deep pass to queue."""

    work_id: str


@dataclass(frozen=True)
class EditionNow:
    """An edition the apply cleared, as it is now."""

    work_id: str
    format: str | None
    empty: bool


@dataclass(frozen=True)
class QueueState:
    """What the queue run reads: the rebuilt works and the cleared editions, as they are now."""

    details: Mapping[str, str]  # work id -> fingerprint of its details now
    deep_enriched_at: Mapping[str, str | None]
    real_trope_links: Mapping[str, int]  # links to a trope the shared predicate does not call a fallback
    editions: Mapping[str, EditionNow]
    # Read again at queue time: the deep pass can run long after the apply.
    twins: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    pending_merges: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@dataclass
class QueuePlan:
    fills: list[DueFill] = field(default_factory=list)
    deep_passes: list[DueDeepPass] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def count_real_tropes(names: Iterable[str], genres: Sequence[str], moods: Sequence[str]) -> int:
    """How many trope names are real ones: not a re-encoding of the work's own genres or moods,
    by the shared predicate the deep pass's retry and the requeue sweep use."""
    return sum(1 for name in names if is_fallback_trope_name(name, list(genres), list(moods)) is False)


def plan_queue(operations: Sequence[Token], state: QueueState) -> QueuePlan:
    """What to queue for a reviewed report, judged on what each task needs, not on the details:
    a fill for each edition its apply cleared that is still empty, has a format and is on the
    same work; a deep pass for each rebuilt work with no deep-pass stamp and no real trope link.
    A work whose details are no longer the ones the report wrote (an import's persist can
    change them) is noted, and still gets its tasks: it needs its tropes either way."""
    new = {token[1]: token[3] for token in operations if token[0] == SET_DETAILS}
    editions_of: dict[str, list[str]] = defaultdict(list)
    for token in operations:
        if token[0] == CLEAR_EDITION:
            editions_of[token[2]].append(token[1])
    out = QueuePlan()
    for work_id in sorted(new):
        if work_id not in state.details:
            out.skipped.append((f"work {work_id}", "no longer exists"))
            continue
        if state.details.get(work_id) != new[work_id]:
            out.notes.append(
                f"work {work_id}: its details are not the ones this report wrote (the apply was not run, or "
                "something changed them since); its tasks are judged on their own"
            )
        for edition_id in sorted(editions_of[work_id]):
            now = state.editions.get(edition_id)
            what = f"edition {edition_id}"
            if now is None:
                out.skipped.append((what, "is gone"))
            elif now.work_id != work_id:
                out.skipped.append((what, "is on another work now"))
            elif now.format is None:
                out.skipped.append((what, "has no format, so the fill cannot run"))
            elif not now.empty:
                out.skipped.append((what, "already has an ISBN, page count or length again"))
            else:
                out.fills.append(DueFill(work_id, edition_id, now.format))
        if state.twins.get(work_id):
            out.skipped.append(
                (
                    f"work {work_id}",
                    f"has a twin now ({', '.join(state.twins[work_id])}): the deep pass could land on it; run the "
                    "works merge first",
                )
            )
        elif state.pending_merges.get(work_id):
            out.skipped.append(
                (f"work {work_id}", "is named in detected_duplicates now; the works merge decides first")
            )
        elif state.deep_enriched_at.get(work_id) is not None:
            out.skipped.append((f"work {work_id}", "a deep pass has completed (it has a deep-pass stamp)"))
        elif state.real_trope_links.get(work_id, 0):
            out.skipped.append((f"work {work_id}", "has real trope links already"))
        else:
            out.deep_passes.append(DueDeepPass(work_id))
    return out


def schedule(
    start: datetime,
    fills: Sequence[DueFill],
    deep_passes: Sequence[DueDeepPass],
    *,
    fill_interval: int,
    deep_delay: int,
    deep_interval: int,
) -> list[tuple[DueFill | DueDeepPass, datetime]]:
    """When each task may first run: fills from `start`, one every `fill_interval` seconds;
    deep passes from `deep_delay` seconds after the last fill (or after `start`), one every
    `deep_interval` seconds."""
    out: list[tuple[DueFill | DueDeepPass, datetime]] = [
        (fill, start + timedelta(seconds=index * fill_interval)) for index, fill in enumerate(fills)
    ]
    last_fill = out[-1][1] if out else start
    out += [
        (deep, last_fill + timedelta(seconds=deep_delay + index * deep_interval))
        for index, deep in enumerate(deep_passes)
    ]
    return out


def read_queue_state(session: Session, operations: Sequence[Token]) -> QueueState:
    """Read the works and editions a report's apply wrote; every statement names its columns."""
    work_ids = [UUID(t[1]) for t in operations if t[0] == SET_DETAILS]
    edition_ids = [UUID(t[1]) for t in operations if t[0] == CLEAR_EDITION]
    details: dict[str, str] = {}
    stamps: dict[str, str | None] = {}
    tags: dict[str, tuple] = {}
    for row in session.execute(
        select(
            Work.id, Work.original_publication_year, Work.description, Work.genres, Work.moods, Work.deep_enriched_at
        ).where(Work.id.in_(work_ids))
    ):
        work_id = str(row.id)
        details[work_id] = Details(
            row.original_publication_year, row.description, tuple(row.genres or ()), tuple(row.moods or ())
        ).fingerprint()
        stamps[work_id] = row.deep_enriched_at.isoformat() if row.deep_enriched_at else None
        tags[work_id] = (tuple(row.genres or ()), tuple(row.moods or ()))
    names: dict[str, list[str]] = defaultdict(list)
    for work_id, name in session.execute(
        select(WorkTrope.work_id, Trope.name)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .where(WorkTrope.work_id.in_(work_ids))
    ):
        names[str(work_id)].append(name)
    real = {work_id: count_real_tropes(names[work_id], *tags.get(work_id, ((), ()))) for work_id in names}
    editions = {
        str(row.id): EditionNow(
            str(row.work_id), row.format, row.isbn_13 is None and row.page_count is None and row.audio_minutes is None
        )
        for row in session.execute(
            select(
                Edition.id, Edition.work_id, Edition.format, Edition.isbn_13, Edition.page_count, Edition.audio_minutes
            ).where(Edition.id.in_(edition_ids))
        )
    }
    # The same twin and pending-merge reads the dry run makes (`load_catalog`).
    now = load_catalog(session, [str(w) for w in work_ids]).works
    return QueueState(
        details=details,
        deep_enriched_at=stamps,
        real_trope_links=real,
        editions=editions,
        twins={w: tuple(other for other, _title in row.twins) for w, row in now.items() if row.twins},
        pending_merges={w: row.pending_merges for w, row in now.items() if row.pending_merges},
    )


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _utc_now() -> datetime:
    """The time, in UTC (a seam for tests)."""
    return datetime.now(UTC)


def _enqueue(task: DueFill | DueDeepPass, when: datetime | None) -> None:
    """Queue one task through the app's own enqueue, with no reader attached. Looked up at
    call time: those attributes are the ones the test suite replaces."""
    if isinstance(task, DueFill):
        queued = edition_fill.enqueue_edition_completion(task.work_id, task.format, user_id=None, schedule_time=when)
    else:
        queued = tasks.enqueue_enrichment(task.work_id, user_id=None, schedule_time=when)
    if not queued:
        raise RuntimeError("the enqueue reported that no queue is configured")


# --- CLI ----------------------------------------------------------------------------------------------


def _read_report(where: str, pin: str) -> tuple[Report, str]:
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    sha = report_store.sha256(data)
    check_report_pin(sha, pin)
    try:
        return parse_report(data.decode("utf-8")), sha
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error


def _check_database(report: Report, target: str, accept: str | None, *, what: str) -> None:
    if report.database == target:
        return
    if accept != report.database:
        raise RepairRefusedError(
            f"the report was generated against {report.database}, not {target}; nothing was {what}. If that is this "
            f"database through another address, pass --accept-report-database '{report.database}'"
        )
    print(f"NOTE: using a report generated against {report.database} (--accept-report-database).")


def _read_catalog(db_manager: DatabaseManager, work_ids: Sequence[str], *, archive: bool = False, inputs=None):
    """One REPEATABLE READ, READ ONLY transaction: the catalog, and with `inputs` the plan and
    its archive made from it."""
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        catalog = load_catalog(session, work_ids)
        plan = None
        if inputs is not None:
            plan = plan_rebuild(catalog, inputs)
            if archive:
                plan.archive = load_archive(session, plan)
        session.rollback()
    return catalog, plan


def format_summary(plan: Plan, database: str, run: Mapping[str, Any]) -> str:
    """The dry run's printed summary: counts only."""
    summary = summarize(plan)
    lines = [
        "GH #230 rebuild a work's details - dry run (nothing was changed)",
        f"Database: {database}",
        f"Works named: {summary['works_named']}",
        "By class:",
        *(f"  {name}: {count}" for name, count in summary["by_class"].items() if count),
        f"Trope links to delete: {summary['trope_links_deleted']}",
        f"Style tag links to delete: work {summary['work_style_tag_links_deleted']}, edition "
        f"{summary['edition_style_tag_links_deleted']}; scout records: work {summary['work_scout_records_deleted']}, "
        f"edition {summary['edition_scout_records_deleted']}",
        f"Editions to clear (rows kept): {summary['editions_cleared']}; narrator links to delete: "
        f"{summary['narrator_links_deleted']}",
        f"Requests this run: Hardcover {run['requests'].get(HARDCOVER, 0)}, Google Books "
        f"{run['requests'].get(GOOGLE_BOOKS, 0)}, Open Library {run['requests'].get(OPEN_LIBRARY, 0)} "
        f"({run['asked']} works asked, {run['kept']} answers kept from the checkpoint, "
        f"{run.get('asked_again_older_lookup', 0)} asked again because they predate the current Hardcover lookup)",
    ]
    if summary["probably_same_book"]:
        lines.append(
            f"Planned works that are PROBABLY THE SAME BOOK already (same year, the descriptions overlap): "
            f"{summary['probably_same_book']}; drop their lines to keep their tropes and style:"
        )
        lines += [f"  {item['work_id']} {item['title']!r}" for item in plan.report_only["probably_same_book"]]
    lines.append(f"Planned works with a field cleared: {summary['planned_with_a_field_cleared']}")
    lines += [
        f"  {entry['work_id']} {entry['title']!r}: {', '.join(entry['details']['cleared'])}"
        for entry in plan.sections
        if entry["class"] == REBUILD and entry["details"]["cleared"]
    ]
    if run.get("stopped"):
        lines.append(f"STOPPED EARLY: {run['stopped']}. Run the same command again to ask the rest.")
    lines.append("Report only (never applied):")
    lines += [f"  {name}: {count}" for name, count in summary["report_only"].items()]
    return "\n".join(lines)


def _require_hardcover_key(scouts: Sequence) -> None:
    """Refuse to ask without a Hardcover key: the scout then answers nothing for every book,
    which would read as "no record" and plan from the other two sources alone."""
    for scout in scouts:
        if getattr(scout, "source_name", "") == HARDCOVER and not getattr(scout, "api_key", "set"):
            raise RepairRefusedError("HARDCOVER_API_KEY is not set; nothing was asked")


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    where = location(args.report)
    work_ids, accepted = parse_works_file(read_text(args.works, "works file"))
    database = database_label(db_manager.engine)
    checkpoint = Checkpoint.open(args.checkpoint, database, accept_database=args.accept_checkpoint_database)
    first, _ = _read_catalog(db_manager, work_ids)
    missing = sorted(set(work_ids) - set(first.works))
    if missing:
        raise PlanError(f"these work ids are not in the catalog: {', '.join(missing)}; nothing was asked")
    # A twin or a work waiting for the works merge is left alone whatever the sources say.
    askable = {w: r for w, r in first.works.items() if r.authors and not r.twins and not r.pending_merges}
    older = sum(checkpoint.older_lookup(row) for row in askable.values())
    to_ask = {work_id: row for work_id, row in askable.items() if checkpoint.reusable(row) is None}
    kept = len(askable) - len(to_ask)
    print(
        f"Asking about {len(to_ask)} works ({kept} answers kept from the checkpoint {checkpoint.path}; {older} kept "
        "answers predate the current Hardcover lookup and are asked again)."
    )
    if to_ask:
        worst = sum(WORST_HARDCOVER_REQUESTS_PER_CREDIT * len(r.authors[:MAX_CREDITS]) for r in to_ask.values())
        print(f"Hardcover requests at most {worst}, one every {args.request_interval} s.")
        scouts = catalog_scouts()
        _require_hardcover_key(scouts)
        outcome = ask_all(
            to_ask,
            scouts,
            on_answer=checkpoint.add,
            interval=args.request_interval,
            max_requests=args.max_requests,
            stop_after_failures=args.stop_after_failures,
        )
    else:
        outcome = AskOutcome(0, 0, None, dict.fromkeys(SOURCES, 0))
    # Read again: asking takes minutes and the catalog may have changed meanwhile.
    answers = tuple(a for w in work_ids if (a := checkpoint.latest(w)) is not None)
    inputs = PlanInputs(work_ids=work_ids, answers=answers, accept_other_edition=accepted)
    _catalog, plan = _read_catalog(db_manager, work_ids, archive=True, inputs=inputs)
    run = {
        "asked": outcome.asked,
        "kept": kept,
        "asked_again_older_lookup": older,
        "requests": dict(outcome.by_source),
        "stopped": outcome.stopped,
        "request_interval_seconds": args.request_interval,
        "checkpoint_database": checkpoint.database,
    }
    data = serialize_report(plan, generated_at=_now(), database=database, run=run).encode("utf-8")
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, database, run))
    print(f"Report written to: {where}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --expect-report-sha256 <sha>"
    )


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    where = location(args.report)
    report, sha = _read_report(where, args.expect_report_sha256)
    target = database_label(db_manager.engine)
    print(f"GH #230 rebuild a work's details - apply ({len(report.operations)} operations in the report)")
    print(f"Report: {where}  SHA-256 {sha}")
    print(f"Report generated at {report.generated_at} against {report.database}")
    print(f"Database: {target}")
    _check_database(report, target, args.accept_report_database, what="changed")
    with db_manager.get_session() as session:
        plan, counts = apply_report(session, report)
    print("APPLIED:")
    for name, count in counts.items():
        print(f"  {name}: {count}")
    for work_id in sorted(plan.rebuilds):
        print(f"  rebuilt {work_id} {plan.rows[work_id].title!r}")
    print(
        "Next: queue the edition fills and the deep passes with --queue --report <the same report> "
        "--expect-report-sha256 <the same SHA-256> (the runbook's step 6)."
    )


def _queue(db_manager: DatabaseManager, args: argparse.Namespace) -> int:
    where = location(args.report)
    report, sha = _read_report(where, args.expect_report_sha256)
    settings = require_queue()
    target = database_label(db_manager.engine)
    print(f"GH #230 rebuild a work's details - queue (report {where}, SHA-256 {sha})")
    print(f"Database: {target}")
    for label, name in zip(("Queue", "Target", "Invoker", "Audience"), QUEUE_ENV, strict=True):
        print(f"{label} ({name}): {settings[name]}")
    _check_database(report, target, args.accept_report_database, what="queued")
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the read transaction is not READ ONLY; nothing was queued")
        state = read_queue_state(session, report.operations)
        there = session.execute(select(func.now())).scalar()
        session.rollback()
    queue = plan_queue(report.operations, state)
    here = _utc_now()
    start = (max(here, there) if isinstance(there, datetime) and there.tzinfo else here).astimezone(UTC)
    if isinstance(there, datetime) and there.tzinfo and abs((here - there).total_seconds()) > CLOCK_NOTE_SECONDS:
        print(
            f"NOTE: this machine's clock ({_stamp(here)}) and the database's ({_stamp(there)}) differ; the later is used."
        )
    times = schedule(
        start,
        queue.fills,
        queue.deep_passes,
        fill_interval=args.interval_seconds,
        deep_delay=args.deep_delay_seconds,
        deep_interval=args.deep_interval_seconds,
    )
    for note in queue.notes:
        print(f"NOTE: {note}")
    for what, reason in queue.skipped:
        print(f"NOT QUEUED: {what}: {reason}")
    if not times:
        print("Nothing to queue.")
        return 0
    print(
        f"Schedule: {len(queue.fills)} edition fill(s), one every {args.interval_seconds} s; then {len(queue.deep_passes)} "
        f"deep pass(es) from {args.deep_delay_seconds} s after the last fill, one every {args.deep_interval_seconds} s. "
        f"The last task starts at {_stamp(times[-1][1])} ({span(int((times[-1][1] - start).total_seconds()))} from now)."
    )
    queued: list[tuple[DueFill | DueDeepPass, datetime]] = []
    failure: tuple[DueFill | DueDeepPass, Exception] | None = None
    for index, (task, when) in enumerate(times):
        try:
            # The first fill goes as the app's own task (no start time), as the edition sweep sends it.
            _enqueue(task, when if index or not isinstance(task, DueFill) else None)
        except Exception as error:  # noqa: BLE001 - the operator needs the reason and what was queued before it
            failure = (task, error)
            break
        queued.append((task, when))
    for task, when in queued:
        name = f"fill {task.edition_id} ({task.format})" if isinstance(task, DueFill) else "deep pass"
        print(f"QUEUED {name} for work {task.work_id}, runs at {_stamp(when)}")
    if failure is not None:
        task, error = failure
        print(f"STOPPED at work {task.work_id}: {type(error).__name__}: {error}")
        print("  That task MAY OR MAY NOT have been queued; the ones after it were not. Check the queue first.")
        return 1
    print(
        "A rebuilt work has no tropes until its deep pass has run. Do not run --queue again before the last time "
        "above (plus about 15 minutes): each task would be queued twice."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        prog="rebuild_work_details.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "GH #230: rebuild the details of works that hold another book's details (year, description,\n"
            "genres, moods, tropes, style tags, edition details) from a fresh scout under the work's own\n"
            "Author credits. Contributors are never changed. Dry run by default."
        ),
        epilog=(
            "Three steps, each its own run (docs/runbooks/work-rebuild-230.md):\n"
            "  1. dry run (read-only; asks Hardcover, Google Books and Open Library; no model):\n"
            "       --works <file> --checkpoint <local .jsonl> --report <new report>\n"
            "     The works file names one work id a line (a # comment may follow). The work is scouted under\n"
            "     its Author credits as stored. Read the report, above all each work's 'details' side by side.\n"
            "  2. apply (one transaction; no request to any source; refuses on any drift):\n"
            "       --apply --report <the reviewed report> --expect-report-sha256 <its SHA-256>\n"
            "  3. queue the edition fills, then the deep passes (paced, through the app's Cloud Tasks settings):\n"
            "       --queue --report <the same report> --expect-report-sha256 <the same SHA-256>\n"
            "Reads DATABASE_URL; the queue step also CLOUD_TASKS_QUEUE, ENRICH_TARGET_BASE_URL, ENRICH_INVOKER_SA\n"
            "and ENRICH_OIDC_AUDIENCE. A report is a local path or gs://bucket/object and is never overwritten."
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Apply exactly the operations of --report.")
    mode.add_argument("--queue", action="store_true", help="After the apply: queue the fills and deep passes.")
    parser.add_argument(
        "--report",
        required=True,
        help="Dry run: the report to create (local path or gs://; never overwritten). Apply and queue: the reviewed "
        "report.",
    )
    parser.add_argument("--works", help="Dry run: the file of work ids to rebuild, one a line (local or gs://).")
    parser.add_argument("--checkpoint", help="Dry run: the local JSON-lines file the answers are kept in.")
    parser.add_argument(
        "--accept-checkpoint-database",
        help="Dry run: the 'database' in the checkpoint's first line, when it was made against a copy of this one.",
    )
    parser.add_argument(
        "--request-interval",
        type=float,
        default=DEFAULT_REQUEST_INTERVAL,
        help=f"Dry run: least seconds between two Hardcover requests (default {DEFAULT_REQUEST_INTERVAL}, at least "
        f"{MIN_REQUEST_INTERVAL}; the key allows 60 a minute and production shares it).",
    )
    parser.add_argument(
        "--max-requests",
        type=int,
        default=DEFAULT_MAX_REQUESTS,
        help=f"Dry run: stop before passing this many Hardcover requests in this run (default {DEFAULT_MAX_REQUESTS}).",
    )
    parser.add_argument(
        "--stop-after-failures",
        type=int,
        default=DEFAULT_STOP_AFTER_FAILURES,
        help="Dry run: stop after this many works in a row had a source fail (default 3).",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help="Apply and queue, required: the SHA-256 of the approved report (the dry run prints it).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply and queue: the report's 'database' value, when that is this database reached another way.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=DEFAULT_FILL_INTERVAL,
        help=f"Queue: start one edition fill every N seconds (default {DEFAULT_FILL_INTERVAL}, at least "
        f"{MIN_FILL_INTERVAL}).",
    )
    parser.add_argument(
        "--deep-delay-seconds",
        type=int,
        default=DEFAULT_DEEP_DELAY,
        help=f"Queue: start the first deep pass N seconds after the last fill (default {DEFAULT_DEEP_DELAY}, at least "
        f"{MIN_DEEP_DELAY}).",
    )
    parser.add_argument(
        "--deep-interval-seconds",
        type=int,
        default=DEFAULT_DEEP_INTERVAL,
        help=f"Queue: start one deep pass every N seconds (default {DEFAULT_DEEP_INTERVAL}, at least "
        f"{MIN_DEEP_INTERVAL}).",
    )
    return parser


def check_arguments(args: argparse.Namespace) -> None:
    """Refuse arguments that do not belong together, before anything is read.

    Raises:
        RepairRefusedError: The arguments say why.
    """
    if args.apply or args.queue:
        if args.works or args.checkpoint or args.accept_checkpoint_database:
            raise RepairRefusedError(
                "--works, --checkpoint and --accept-checkpoint-database are dry-run inputs; an apply or a queue run "
                "uses what the report recorded"
            )
        if not args.expect_report_sha256:
            raise RepairRefusedError(
                "an apply or a queue run needs --expect-report-sha256 <the approved report's SHA-256>"
            )
        if args.queue:
            for value, least, flag in (
                (args.interval_seconds, MIN_FILL_INTERVAL, "--interval-seconds"),
                (args.deep_delay_seconds, MIN_DEEP_DELAY, "--deep-delay-seconds"),
                (args.deep_interval_seconds, MIN_DEEP_INTERVAL, "--deep-interval-seconds"),
            ):
                if value < least:
                    raise RepairRefusedError(f"{flag} must be at least {least}")
        return
    if not args.works:
        raise RepairRefusedError("a dry run needs --works <file of work ids>")
    if not args.checkpoint:
        raise RepairRefusedError("a dry run needs --checkpoint <local .jsonl file>")
    if args.expect_report_sha256 or args.accept_report_database:
        raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply and --queue only")
    if args.request_interval < MIN_REQUEST_INTERVAL:
        raise RepairRefusedError(f"--request-interval must be at least {MIN_REQUEST_INTERVAL} seconds")
    if args.max_requests < 1 or args.stop_after_failures < 1:
        raise RepairRefusedError("--max-requests and --stop-after-failures must be 1 or more")


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Returns:
        0 when the run did what was asked; 1 when it refused (nothing was changed or queued),
        or a queue run stopped at a failed enqueue (the output says what was queued before it).
    """
    args = build_parser().parse_args(argv)
    db_manager: DatabaseManager | None = None
    try:
        check_arguments(args)
        db_manager = DatabaseManager()
        if db_manager.engine.dialect.name != "postgresql":
            raise RepairRefusedError("this tool only runs against PostgreSQL")
        if args.apply:
            _apply(db_manager, args)
        elif args.queue:
            return _queue(db_manager, args)
        else:
            _dry_run(db_manager, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        if db_manager is not None:
            db_manager.engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
