"""Open Library as a third catalog source and an ISBN verifier (GH #201, ADR-083).

Open Library is free and needs no key, and it keeps works apart from editions with a language
per edition. Its records go through the same record guard as Hardcover and Google Books
(`catalog_record`), and it is the first source asked to look up an ISBN for the cross-check
(scouts/isbn_check.py).

Requests (checked 2026-12-13 against https://openlibrary.org/developers/api,
https://openlibrary.org/dev/docs/api/search and live responses, test/data/open_library):

- search: `GET /search.json?title=&author=&fields=&limit=`. One doc per WORK: `key`
  ("/works/OL..W"), `title`, `subtitle`, `author_name`, `first_publish_year`.
  The work's title can be any edition's language.
- editions: `GET /works/{id}/editions.json?limit=`. Each entry: `title`, `subtitle`,
  `isbn_13` (a list), `languages` ([{"key": "/languages/eng"}], often absent),
  `physical_format` (free text, often absent, never seen for an ebook), `number_of_pages`,
  `publish_date` (free text), `description` (a string or {"type", "value"}).
- ISBN: `GET /search.json?isbn=` gives the work and, under `editions.docs`, the edition that
  holds the ISBN. Used instead of `/isbn/{isbn}.json`, which redirects to the edition and
  names authors by key only.

Limits: the docs give 1 request a second to an unidentified client and 3 to one whose
User-Agent names the application and a contact email or phone number (their example:
`MyLibraryApp (contact@example.org)`), and say violations "may result in aggressive rate
limiting or blocking". The contact comes from configuration only (`OPEN_LIBRARY_CONTACT`, set
on Cloud Run from a repo Variable; the repo is public and never holds it). `identity()` turns
it into the User-Agent AND the pace together, so the two cannot drift: set, 3 a second; unset,
empty or not an address, the app's name and site alone and 1 a second. The pace is
process-wide (`_Gate`).

Failure handling, so a slow or refusing Open Library costs one short wait and not one per
call: a request that would wait more than `MAX_WAIT_SECONDS` for its turn is not sent; a
timeout, refused connection, 5xx, 401 or 403 pauses every Open Library call in the process for
`FAILURE_PAUSE_SECONDS`, and so does an answer that took longer than `SLOW_CALL_SECONDS`; a
429 pauses for its Retry-After (bounded) or `RATE_LIMIT_PAUSE_SECONDS`. Another 4xx fails that
call only. A call never sent raises `SourceSkippedError`, a failed one `SourceUnavailableError`:
the search then returns nothing (or the work without an edition), and after a skipped lookup
the cross-check asks no other source about that ISBN.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date

import requests

from agentic_librarian.core import background
from agentic_librarian.core.formats import canonical_format
from agentic_librarian.scouts.errors import SourceSkippedError, SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import _LIGHT_RETRY, APIScout, _retries_spent_on_timeouts
from agentic_librarian.scouts.record_guard import (
    DIRECT,
    candidate_rank,
    english_isbn,
    is_derivative,
    is_direct_candidate,
    medium,
    record_title,
    search_title,
    title_tier,
)

logger = logging.getLogger(__name__)

BASE_URL = "https://openlibrary.org"
CONTACT_ENV = "OPEN_LIBRARY_CONTACT"
_APP = "Shelfwright"
_SITE = "https://shelfwright.app"
UNIDENTIFIED_INTERVAL_SECONDS = 1.0
# 3 a second allowed when identified; 0.34 s keeps a little margin under it.
IDENTIFIED_INTERVAL_SECONDS = 0.34
# An address and nothing else: no space, comma (the deploy's --set-env-vars splits on commas),
# parenthesis, semicolon, angle bracket, quote or line break can reach the header.
_CONTACT = re.compile(r"^[^\s@(),;<>\"]+@[^\s@(),;<>\".]+(?:\.[^\s@(),;<>\".]+)+$")
MAX_WAIT_SECONDS = 2.0
FAILURE_PAUSE_SECONDS = 30.0
# A request that answers, but only after this long, pauses Open Library like a failure: the
# read timeout bounds each socket read, not the whole response.
SLOW_CALL_SECONDS = 6.0
RATE_LIMIT_PAUSE_SECONDS = 60.0
MAX_RATE_LIMIT_PAUSE_SECONDS = 300.0
SEARCH_LIMIT = 10
MAX_PAGES = 100_000
EDITIONS_LIMIT = 50

# series_*: the work's own series link (GH #300), which the search returns as parallel lists.
_SEARCH_FIELDS = "key,title,subtitle,author_name,first_publish_year,series_key,series_name,series_position"
_ISBN_FIELDS = "key,title,subtitle,author_name,editions,editions.key,editions.title,editions.subtitle,editions.isbn"
_ENGLISH = "/languages/eng"
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_WORK_KEY = re.compile(r"^/works/OL\d+W$")
# Bounds on what one record carries of free text it does not interpret itself.
MAX_SERIES_TEXTS = 20
MAX_SERIES_TEXT_CHARS = 300


@dataclass(frozen=True)
class Identity:
    """What Open Library is told about us and the pace that earns: one value, so the
    User-Agent and the interval cannot disagree."""

    user_agent: str
    min_interval: float
    identified: bool


def identity(environ: Mapping[str, str] | None = None) -> Identity:
    """The User-Agent and pace for the configured contact (`OPEN_LIBRARY_CONTACT`)."""
    contact = ((os.environ if environ is None else environ).get(CONTACT_ENV) or "").strip()
    if contact and _CONTACT.match(contact):
        return Identity(f"{_APP} ({_SITE}; {contact})", IDENTIFIED_INTERVAL_SECONDS, True)
    if contact:
        # The value is not logged: it is configuration, kept out of logs as out of the repo.
        logger.warning("%s is set but is not an email address; Open Library calls stay unidentified", CONTACT_ENV)
    return Identity(f"{_APP} ({_SITE})", UNIDENTIFIED_INTERVAL_SECONDS, False)


class _Gate:
    """Process-wide pacing and pause for Open Library. Thread-safe: the API serves requests
    from a thread pool, and the import and enrich queues run several passes at once.

    It carries the `Identity` whose pace it keeps; the scout sends that identity's User-Agent.
    `min_interval` overrides the pace for tests only."""

    def __init__(
        self,
        *,
        who: Identity | None = None,
        min_interval: float | None = None,
        max_wait: float = MAX_WAIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.identity = who or identity()
        self.min_interval = self.identity.min_interval if min_interval is None else min_interval
        self.max_wait = max_wait
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0
        self._paused_until = 0.0

    def now(self) -> float:
        return self._clock()

    def acquire(self) -> None:
        """Wait for this request's turn.

        Raises:
            SourceSkippedError: Open Library is paused, or the turn is more than `max_wait`
                away (nothing is reserved then). A subclass of `SourceUnavailableError`.
        """
        with self._lock:
            now = self._clock()
            if now < self._paused_until:
                raise SourceSkippedError(f"OpenLibraryScout: paused for {self._paused_until - now:.0f}s more")
            slot = max(now, self._next_slot)
            wait = slot - now
            if wait > self.max_wait:
                raise SourceSkippedError(f"OpenLibraryScout: next turn is {wait:.1f}s away")
            self._next_slot = slot + self.min_interval
        if wait > 0:
            self._sleep(wait)

    def pause(self, seconds: float) -> None:
        """Refuse every request for `seconds` (an earlier, longer pause stands)."""
        with self._lock:
            self._paused_until = max(self._paused_until, self._clock() + seconds)


_GATE = _Gate()


def _retry_after(response: object) -> float:
    headers = getattr(response, "headers", None) or {}
    try:
        seconds = float(headers.get("Retry-After"))
    except (TypeError, ValueError):
        return RATE_LIMIT_PAUSE_SECONDS
    return min(max(seconds, 1.0), MAX_RATE_LIMIT_PAUSE_SECONDS)


def _text(value: object) -> str | None:
    """A description as Open Library gives it: a string, or {"type": "/type/text", "value": ...}."""
    if isinstance(value, dict):
        value = value.get("value")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _languages(edition: dict) -> set[str]:
    return {lang.get("key") for lang in edition.get("languages") or [] if isinstance(lang, dict)}


def _isbn(edition: dict) -> str | None:
    """The edition's first ISBN-13 in an English-language registration group."""
    for value in edition.get("isbn_13") or []:
        if found := english_isbn(value):
            return found
    return None


def _authors(doc: dict) -> list[dict]:
    names = doc.get("author_name")
    if not isinstance(names, list):
        return []
    return [{"name": name.strip(), "role": "Author"} for name in names if isinstance(name, str) and name.strip()]


def _work_series(doc: dict) -> list[dict]:
    """The work's series link as the search gives it: `series_name` and `series_position`,
    two lists. A position is paired with a name only when there is one per name: a series
    with no position would shift the others onto the wrong name."""
    given = doc.get("series_name") if isinstance(doc.get("series_name"), list) else []
    names = [name for name in given if isinstance(name, str) and name.strip()]
    positions = doc.get("series_position") if isinstance(doc.get("series_position"), list) else []
    paired = len(positions) == len(names) == len(given)
    return [
        {"name": name.strip(), "position": positions[index] if paired else None} for index, name in enumerate(names)
    ]


def _pages(value: object) -> int | None:
    # A string, float or bool, or a number no book has, would reach an integer column.
    if isinstance(value, int) and not isinstance(value, bool) and 0 < value < MAX_PAGES:
        return value
    return None


def _iso_date(value: object) -> str | None:
    """An ISO date that is a real date, else None. The column is a date and Open Library's is
    free text ("Apr 30, 2012", "2012"); an ISO-shaped non-date ("2012-02-30") would fail the
    write every time, a repeatable 500."""
    if not isinstance(value, str) or not _ISO_DATE.match(value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


class OpenLibraryScout(APIScout):
    """Scout for the Open Library search and editions APIs (no key)."""

    isbn_lookup_order = 0
    # No resend on a 5xx: it would go out at once and outside the gate; a 5xx pauses instead.
    _light_retry = _LIGHT_RETRY.new(total=1, connect=1, read=0, status=0)
    isbn_lookup_skips_audio = False  # it lists "Audio CD" and "Audio book" editions

    def __init__(self, gate: _Gate | None = None, *, pause_when_slow: bool = True):
        """
        Args:
            gate: The pace and pause; the process-wide one when None.
            pause_when_slow: Whether this scout's timeouts and slow answers pause Open Library for every caller. The chat's
                finding scouts (GH #360, ADR-131) say no: a reader's search gives up after a few seconds, and its
                slowness must not stop the imports for 30. A refusal (5xx, 401, 403, a refused connection) and a 429
                still pause it.
                Under a reader's time limit it never does, whatever this says (`_pauses_when_slow`, GH #347).
        """
        super().__init__(api_key=None)
        self._gate = gate or _GATE
        self._pause_when_slow = pause_when_slow

    def _request_headers(self) -> dict:
        return {"User-Agent": self._gate.identity.user_agent, "Accept": "application/json"}

    def _fetch_json(self, method: str, url: str, **kwargs) -> dict | None:
        self._check_time()  # before a turn is taken that others wait for
        self._gate.acquire()
        started = self._gate.now()
        try:
            body = super()._fetch_json(method, url, **kwargs)
        except SourceSkippedError:
            raise  # one reader's time ran out: no reason to pause Open Library for everybody
        except SourceUnavailableError as error:
            response = getattr(error, "response", None)
            # 404 is "no record" and never reaches here. A refusal of the client (401, 403: a
            # User-Agent policy change) repeats on every call; one of this request (400, 414:
            # an odd title) does not, and pausing on it would silence Open Library for everyone
            # each time that import row is retried.
            status = getattr(response, "status_code", None)
            cause = error.__cause__
            # Without a read retry, requests raises a read timeout as a ConnectionError around urllib3's MaxRetryError.
            timed_out = isinstance(cause, requests.Timeout) or (
                isinstance(cause, requests.ConnectionError) and _retries_spent_on_timeouts(cause)
            )
            if status == 429:
                self._gate.pause(_retry_after(response))
            elif status is None and timed_out and not self._pauses_when_slow():
                pass
            elif status is None or status >= 500 or status in (401, 403):
                self._gate.pause(FAILURE_PAUSE_SECONDS)
            raise
        elapsed = self._gate.now() - started
        if elapsed > SLOW_CALL_SECONDS and self._pauses_when_slow():
            logger.warning("Open Library answered in %.1fs; pausing it for %.0fs", elapsed, FAILURE_PAUSE_SECONDS)
            self._gate.pause(FAILURE_PAUSE_SECONDS)
        return body

    def _pauses_when_slow(self) -> bool:
        """Whether a timeout or a slow answer of this request pauses Open Library for every caller.

        Never under a reader's time limit (`core.background.within`: the chat's look-up, GH #347): that request gives up
        by itself, and a thread it left behind may answer long after. Its slowness must not stop the imports for 30
        seconds, as ADR-131 decided for the finding scouts. A refusal still pauses."""
        return self._pause_when_slow and background.seconds_left_here() is None

    def search(self, title: str, author: str, **kwargs) -> dict:
        format_val = kwargs.get("format", "Paperback")
        params = {"title": search_title(title), "fields": _SEARCH_FIELDS, "limit": SEARCH_LIMIT}
        if author:
            params["author"] = author
        try:
            data = self._fetch_json("GET", f"{BASE_URL}/search.json", params=params)
        except SourceSkippedError as error:
            logger.info("Open Library search skipped for %r: %s", title, error)
            return {}
        except SourceUnavailableError as error:
            logger.warning("Open Library search failed for %r: %s", title, error)
            return {}
        docs = [doc for doc in (data or {}).get("docs") or [] if isinstance(doc, dict)]
        if not docs:
            return {}
        ranks = [
            candidate_rank(
                doc.get("title"), doc.get("subtitle"), doc.get("author_name") or [], asked=title, author=author
            )
            for doc in docs
        ]
        # max() keeps the first of equals: Open Library's own relevance order between equals.
        doc = docs[max(range(len(docs)), key=lambda index: ranks[index])]
        # None: the editions were not fetched (the request failed, or was not sent).
        fetched = self._editions(doc.get("key"))
        editions = fetched or []
        edition = self._pick_edition(editions, format_val, asked=title, work=doc.get("title"))
        year = doc.get("first_publish_year")
        published = edition.get("publish_date")
        return {
            "open_library_key": doc.get("key"),
            "title": doc.get("title"),
            "subtitle": doc.get("subtitle"),
            "contributors": _authors(doc),
            "isbn_13": _isbn(edition) or "",
            # The chosen edition's only. Not the work's median: live, the work "Mistborn" by
            # Brandon Sanderson has a median of 1712 pages (omnibus editions filed under it).
            "page_count": _pages(edition.get("number_of_pages")),
            "publication_date": _iso_date(published),
            "original_publication_date": str(year) if isinstance(year, int) else None,
            "description": _text(edition.get("description")) or "",
            # GH #300: what Open Library says of the book's series, from the two requests
            # above. Read only to settle a disagreement between the title's label and
            # Hardcover (series/compare.py), never as a source of series on its own.
            # `editions` is None when they were not fetched: a failed request must never
            # read as "no edition names a series".
            "open_library_series": {
                "work_key": doc.get("key"),
                "work": _work_series(doc),
                "editions": (
                    None if fetched is None else self._series_texts(editions, asked=title, work=doc.get("title"))
                ),
            },
            # No genres: Open Library's subjects are free text ("nyt:young-adult=2012-01-22").
            "direct_candidate": any(is_direct_candidate(rank) for rank in ranks),
        }

    def _editions(self, work_key: object) -> list[dict] | None:
        """The work's editions, or None when they were not fetched: no usable work key, or
        the request failed or was not sent (the gate). An empty list is an answer."""
        if not isinstance(work_key, str) or not work_key.startswith("/works/"):
            return None
        try:
            data = self._fetch_json("GET", f"{BASE_URL}{work_key}/editions.json", params={"limit": EDITIONS_LIMIT})
        except SourceUnavailableError as error:
            # The work is still a record; it just brings no edition (no ISBN or page count).
            logger.warning("Open Library editions skipped for %s: %s", work_key, error)
            return None
        return [entry for entry in (data or {}).get("entries") or [] if isinstance(entry, dict)]

    @staticmethod
    def _pick_edition(editions: list[dict], format_val: str, *, asked: str, work: object) -> dict:
        """The edition in the medium asked for whose title is this book's, or {}.

        Open Library's edition titles are often not the book's ("Cinder 6-Copy Floor
        Display" and "Cinder: Chapters 1-5" sit under the novel), so the title must equal
        (`title_tier` DIRECT) the title asked for, as asked or as searched, or the work's own,
        and not be a derivative. A subtitle match is not enough: "Saga: Volume 2" under the
        work "Saga" is another volume, and the work's record would carry its ISBN past the
        record guard, which sees only the work's title. Language: an explicit
        non-English edition is refused; one with no language is allowed (common, and its ISBN
        must still be in an English-language group), behind an explicitly English one.
        """
        want = medium(format_val)
        if not want:
            return {}
        names = OpenLibraryScout._book_names(asked, work)

        def fits(edition: dict) -> bool:
            if medium(edition.get("physical_format")) != want:
                return False
            return OpenLibraryScout._is_this_book(edition, asked, names)

        def rank(edition: dict) -> tuple:
            return (
                _isbn(edition) is not None,
                canonical_format(edition.get("physical_format")) == canonical_format(format_val),
                _ENGLISH in _languages(edition),
                bool(edition.get("number_of_pages")),
            )

        candidates = [edition for edition in editions if fits(edition)]
        return max(candidates, key=rank) if candidates else {}

    @staticmethod
    def _book_names(asked: str, work: object) -> list[str]:
        """The titles an edition of the book may carry: as asked, as searched, and the work's."""
        return [name for name in dict.fromkeys((asked, search_title(asked), work)) if isinstance(name, str) and name]

    @staticmethod
    def _is_this_book(edition: dict, asked: str, names: list[str]) -> bool:
        """Whether an edition filed under the work is the book itself, in English or with no
        language given: the title and language rule of `_pick_edition`, whatever the medium."""
        languages = _languages(edition)
        if languages and _ENGLISH not in languages:
            return False
        full = record_title(edition.get("title"), edition.get("subtitle"))
        if not full or is_derivative(full, asked):
            return False
        return any(title_tier(full, name)[0] == DIRECT for name in names)

    @classmethod
    def _series_texts(cls, editions: list[dict], *, asked: str, work: object) -> list[str]:
        """The free-text series of the editions that are this book (`_is_this_book`), each
        text once, in edition order: "The Empyrean (#1)", "Cradle, Volume 1". Not from an
        omnibus or a translation filed under the novel: its series text is another volume's
        or another language's. Bounded, and not interpreted here (series/names.py does)."""
        names = cls._book_names(asked, work)
        texts: dict[str, None] = {}
        for edition in editions:
            if not cls._is_this_book(edition, asked, names):
                continue
            series = edition.get("series")
            for text in [series] if isinstance(series, str) else series if isinstance(series, list) else []:
                if isinstance(text, str) and text.strip() and len(text) <= MAX_SERIES_TEXT_CHARS:
                    texts.setdefault(" ".join(text.split()))
        return list(texts)[:MAX_SERIES_TEXTS]

    def work_subjects(self, work_key: object) -> list[str]:
        """The subjects of a work record: `GET /works/{id}.json` (GH #300). Some works carry
        their series there and nowhere else ("series:The Mistborn Saga"). One request through
        the gate. The fast pass makes it only when a title's label names a series Hardcover
        does not list for the book and nothing else Open Library returned is about that
        series or one of Hardcover's (`two_phase._series_links`); never for a disputed
        position, which a subject cannot settle.

        Returns:
            The subjects that are text; empty for a work with none, or a work that is gone.

        Raises:
            ValueError: `work_key` is not a work key ("/works/OL...W"). Nothing is sent.
            SourceUnavailableError: Open Library did not answer, or the call was not sent
                (`SourceSkippedError`). Never read that as "no subjects".
        """
        if not isinstance(work_key, str) or not _WORK_KEY.match(work_key):
            raise ValueError(f"not an Open Library work key: {work_key!r}")
        data = self._fetch_json("GET", f"{BASE_URL}{work_key}.json")
        subjects = (data or {}).get("subjects")
        return [subject for subject in subjects if isinstance(subject, str)] if isinstance(subjects, list) else []

    def lookup_isbn(self, isbn: str) -> dict | None:
        """The edition Open Library files under `isbn`, with its work's title as an
        alternative title and the work's authors (GH #201 cross-check), or None.

        None also when the work is found but no listed edition holds the ISBN: the work's title
        can be any edition's language, and judged alone it could refute a correct ISBN."""
        data = self._fetch_json("GET", f"{BASE_URL}/search.json", params={"isbn": isbn, "fields": _ISBN_FIELDS})
        docs = [doc for doc in (data or {}).get("docs") or [] if isinstance(doc, dict)]
        if not docs:
            return None
        doc = docs[0]
        work_title = record_title(doc.get("title"), doc.get("subtitle"))
        editions = [e for e in ((doc.get("editions") or {}).get("docs") or []) if isinstance(e, dict)]
        edition = next((e for e in editions if isbn in (e.get("isbn") or [])), None)
        record = {"contributors": _authors(doc)}
        if not edition or not record_title(edition.get("title"), edition.get("subtitle")):
            return None
        # Judged by the edition's own title (an excerpt filed under the novel is refused as a
        # derivative); the work's title answers for an edition titled oddly.
        record.update(
            title=edition.get("title"),
            subtitle=edition.get("subtitle"),
            alternative_titles=[work_title] if work_title else [],
        )
        return record
