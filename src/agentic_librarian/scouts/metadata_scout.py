"""Grab additional metadata to flesh out reading list"""

import html
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Collection
from concurrent.futures import wait as wait_for_all
from contextlib import suppress

import requests
from pydantic import ValidationError
from requests.adapters import HTTPAdapter
from urllib3.exceptions import TimeoutError as Urllib3TimeoutError
from urllib3.util.retry import Retry

from agentic_librarian.core import background, request_tally
from agentic_librarian.core.api_keys import gemini_api_key
from agentic_librarian.core.formats import canonical_format
from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.core.publication_dates import (
    is_plausible_edition_date,
    plausible_edition_date,
    plausible_publication_year,
)
from agentic_librarian.core.search_log import log_audiobook_discarded, log_scout_request_failed
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.scouts import narrators, scout_prompts
from agentic_librarian.scouts.errors import RequiredSourceUnavailableError, SourceUnavailableError
from agentic_librarian.scouts.errors import SourceSkippedError as SourceSkippedError
from agentic_librarian.scouts.grounded_llm import (
    GroundedLLM,
    SchemaUnsupportedError,
    generate_with_grounding,
    get_grounded_llm,
    record_proves_no_search,
)
from agentic_librarian.scouts.isbn_check import cross_check
from agentic_librarian.scouts.record_guard import (
    AUDIO,
    DIRECT,
    EBOOK,
    ENGLISH_SPEAKING_COUNTRIES,
    NO_MATCH,
    PRINT,
    author_listed,
    candidate_rank,
    contradiction,
    contributor_names,
    english_isbn,
    is_derivative,
    is_direct_candidate,
    judge_record,
    medium,
    names_another_language,
    person_key,
    record_title,
    search_title,
    title_tier,
)
from agentic_librarian.scouts.schemas import AudiobookFacts, TropeList

# Load environment variables from .env if present (for local dev)
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# --- CORE ABSTRACTIONS ---


class _RetryInTime(Retry):
    """urllib3's retry, given up when the caller's time runs out before the next try (`core.background.within`,
    GH #347). Without such a limit, which is so for imports and everything else, it is urllib3's own."""

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        """As in urllib3; also raises what it raises when the tries are spent if no time is left for another."""
        retries = super().increment(method, url, response, error, _pool, _stacktrace)
        left = background.seconds_left_here()
        if left is not None and left <= retries.get_backoff_time():
            return self.new(total=0).increment(method, url, response, error, _pool, _stacktrace)
        return retries


# Retry transient HTTP failures (429 + 5xx) with bounded exponential backoff. Google Books
# rate-limits the per-discovery enrichment burst with 429s (REC-016/REC-020); without this, a burst
# of discoveries silently loses all REST metadata. Bounded (total=3: four tries, with waits of
# 0+2+4s, since urllib3 sends the first retry at once) and Retry-After is NOT
# honored on purpose: a single rate-limited lookup must not stall an interactive recommendation by
# the server-dictated delay — transient blips recover, sustained limits degrade gracefully (skip).
_API_RETRY = _RetryInTime(
    total=3,
    backoff_factor=1.0,
    status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=frozenset({"GET", "POST"}),
    respect_retry_after_header=False,
)

_gbooks_nokey_warned = False

# For calls added on top of a source's own search (the ISBN cross-check, every Open Library
# request; GH #201): one retry of a refused connection or a 5xx, none of a slow read or a 429.
# urllib3 sends a first retry at once (no backoff). Worst case per call: a 5 s read, then the
# retry's 3.05 s connect and 5 s read, about 13 s; the search retry above allows four attempts
# of 10 seconds each. Open Library overrides this with no status retry (see its scout).
_LIGHT_RETRY = Retry(
    total=1,
    connect=1,
    read=0,
    status=1,
    backoff_factor=0.5,
    status_forcelist=(500, 502, 503, 504),
    allowed_methods=frozenset({"GET"}),
    respect_retry_after_header=False,
    raise_on_status=False,
)
# (connect, read) in seconds.
LIGHT_TIMEOUT = (3.05, 5)

logger = logging.getLogger(__name__)

# The kinds of failed request a `scout_request_failed` line names (core/search_log; GH #322).
# The log-based metric `hardcover_request_failed` counts Hardcover's lines by kind, and the
# alert `hardcover-key-refused` fires on AUTH_REFUSED alone, so a rate limit must never be
# given that kind (infra/monitoring; test_monitoring_wiring.py reads these names).
AUTH_REFUSED = "auth_refused"  # 401 or 403: the key is expired, revoked or wrong
RATE_LIMITED = "rate_limited"  # 429 on every try the session's retry allows
SERVER_ERROR = "server_error"  # 5xx, on every try when it is one the session retries
HTTP_ERROR = "http_error"  # any other status outside 200-299
TIMEOUT = "timeout"  # connect or read, on every try the session's retry allows
CONNECTION = "connection"  # refused, reset, DNS, TLS
BAD_BODY = "bad_body"  # an answer whose body is not JSON
NOT_GRAPHQL = "not_graphql"  # a JSON body with neither `data` nor `errors` (Hardcover only)
OTHER = "other"

# urllib3's text when the retries were spent on answers with a retried status
# (`ResponseError.SPECIFIC_ERROR`). `requests` raises a RetryError that carries no response,
# so this text is the only place the status survives.
_RETRIES_SPENT_ON = re.compile(r"too many (\d{3}) error responses")


def _failure_text(error: requests.RequestException) -> str:
    """What `APIScout._make_request` prints for a failed request: the HTTP status it ended on
    and the error's class. Never the error's own text: `requests` and urllib3 put the request
    URL in it, and the Google Books URL holds the API key and the title asked for. Built from
    those two parts, not by removing things from the text, so no wording of an error can
    carry the URL into the log."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    if not isinstance(status, int):
        spent_on = _RETRIES_SPENT_ON.search(str(error))
        status = int(spent_on.group(1)) if spent_on else None
    name = type(error).__name__
    return f"HTTP {status} ({name})" if status is not None else name


def _status_kind(status: int) -> str:
    """The kind of failure an HTTP status outside 200-299 is."""
    if status in (401, 403):
        return AUTH_REFUSED
    if status == 429:
        return RATE_LIMITED
    if status >= 500:
        return SERVER_ERROR
    return HTTP_ERROR


def _request_failure(error: requests.RequestException, response: object) -> tuple[str, int | None]:
    """The kind of a failed request and the HTTP status it ended on.

    Args:
        error: What the request, its status check or its body parse raised.
        response: The answer when one was received before the error, else None.

    Returns:
        (kind, status). The status is None when the source sent no answer.
    """
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        # An answer was received: its status was refused, or its body did not parse.
        if isinstance(error, requests.HTTPError):
            return _status_kind(status), status
        return (BAD_BODY if isinstance(error, requests.exceptions.InvalidJSONError) else OTHER), status
    if isinstance(error, requests.exceptions.RetryError):
        spent_on = _RETRIES_SPENT_ON.search(str(error))
        if spent_on:
            status = int(spent_on.group(1))
            return _status_kind(status), status
        return OTHER, None
    # Timeout first: a ConnectTimeout is also a ConnectionError.
    if isinstance(error, requests.exceptions.Timeout) or _retries_spent_on_timeouts(error):
        return TIMEOUT, None
    if isinstance(error, requests.exceptions.ConnectionError):
        return CONNECTION, None
    return OTHER, None


def _retries_spent_on_timeouts(error: requests.RequestException) -> bool:
    """Whether a ConnectionError is a read timeout that outlasted the session's retries.

    The session retries a read timeout (`_API_RETRY`), so the last one reaches `requests` as
    urllib3's MaxRetryError, which it raises as a plain ConnectionError and never as a
    ReadTimeout. The timeout is the wrapped error's `reason`.
    """
    wrapped = error.args[0] if error.args else None
    return isinstance(getattr(wrapped, "reason", None), Urllib3TimeoutError)


# Audio editions that are another production of the book, not a reading of it: a fallback
# edition's narrators must not come from one (GH #193). "Unabridged" has no word break before
# "abridged", so it does not match.
_OTHER_PRODUCTION = re.compile(
    r"\bdramati[sz](?:ation|ed)\b|\bfull[\s-]+cast\b|\bbbc\s+radio\b|\bradio\s+(?:play|drama)\b|\babridged\b",
    re.IGNORECASE,
)
_ADAPTER_ROLE = re.compile(r"\badapt|\bdramati[sz]", re.IGNORECASE)


# Where an audiobook record's narrators came from (`HardcoverScout._edition_narrators`).
SELECTED_EDITION = "selected_edition"
OTHER_EDITION = "other_edition"
BOOK_CREDIT = "book_credit"


def is_other_production(edition: dict, asked: str) -> bool:
    """Whether a Hardcover audio edition is a production other than a reading of the book: a
    dramatisation, full-cast or radio production, or an abridgement (ADR-090).

    Its title or format names one (unless the title asked for names it too), or it credits an
    adapter. A dramatisation often keeps the plain title and only the credit shows it (seen
    live: Good Omens, BBC Radio 4, "Dirk Maggs: Adapter").
    """
    for text in (edition.get("title"), edition.get("edition_format")):
        found = _OTHER_PRODUCTION.search(text) if isinstance(text, str) else None
        if found and found.group(0).casefold() not in (asked or "").casefold():
            return True
    credits = edition.get("contributions") if isinstance(edition.get("contributions"), list) else []
    return any(isinstance(c, dict) and _ADAPTER_ROLE.search(str(c.get("contribution") or "")) for c in credits)


class BaseScout(ABC):
    """Abstract base class for all metadata scouts."""

    # True for a source that answers with ONE catalog record of a book (title, contributors,
    # ISBN, pages). ScoutManager discards such a record whole when it is not the book asked
    # for (GH #145). The LLM scouts stay False: the trope scout returns no title to judge,
    # and the audiobook scout's titles come from a model and often carry
    # "Book 1" or "Unabridged", which the title rule would refuse.
    catalog_record = False

    # Where this source stands among those asked to look up an ISBN for the cross-check
    # (scouts/isbn_check.py, GH #201); lower is asked first. None: it does not look ISBNs up.
    isbn_lookup_order: int | None = None
    # True for a source that holds no audiobook editions: it is not asked about an audiobook's
    # ISBN, which it could only answer with "no record".
    isbn_lookup_skips_audio = False

    # Where this source's `narrator_names` come from (scouts/narrators.py): a catalog record's
    # credits win over a model's memory. A source that does not say counts as a model.
    narrator_source = narrators.MODEL

    def __init__(self, api_key: str = None):
        self.api_key = api_key
        self.source_name = self.__class__.__name__

    @abstractmethod
    def search(self, title: str, author: str, **kwargs) -> dict:
        """
        Standardized search interface.
        Returns a dictionary of metadata or an empty dict if not found.
        """
        pass

    def lookup_isbn(self, isbn: str) -> dict | None:
        """The record this source files under `isbn`, shaped for `record_guard.judge_record`
        (title, subtitle, contributors, alternative_titles), or None when it has none.

        Raises:
            SourceUnavailableError: the source did not answer.
        """
        raise NotImplementedError(f"{self.source_name} does not look up ISBNs")

    def _extract_year(self, date_str: str | None) -> int | None:
        """Helper to extract a 4-digit year from a string robustly."""
        if not date_str:
            return None
        match = re.search(r"\b(\d{4})\b", str(date_str))
        if match:
            with suppress(ValueError):
                return int(match.group(1))
        return None


class APIScout(BaseScout):
    """Abstract base class for scouts interacting with structured REST/GraphQL APIs."""

    catalog_record = True
    _light_retry = _LIGHT_RETRY

    def __init__(self, api_key: str = None, timeout: int = 10):
        super().__init__(api_key)
        self.timeout = timeout
        # A Session with a retrying adapter so transient 429/5xx (e.g. the Google Books enrichment
        # burst) back off and retry instead of silently dropping a book's metadata.
        self._session = requests.Session()
        adapter = HTTPAdapter(max_retries=_API_RETRY)
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

    def _make_request(self, method: str, url: str, *, light: bool = False, **kwargs) -> dict:
        """Shared request logic with error handling.

        `light`: one try with `LIGHT_TIMEOUT` instead of the search session's retries (four
        tries of 10 s with backoff): a request added on top of a lookup whose wall time is
        bounded (`ScoutManager.corroborate`, GH #230).

        Under a time limit (`core.background.within`, GH #347) a try has no longer than what is left of it, and
        with nothing left no request is sent: a search that a reader waits for, or has left, goes on to no
        further source."""
        left = background.seconds_left_here()
        if left is not None and left <= 0:
            return {}
        response = None
        with suppress(Exception):  # a count must never cost the request
            self._count()  # before the answer: a slow request has used the key's capacity already
        try:
            if light:
                response = self._single_try_session().request(method, url, timeout=LIGHT_TIMEOUT, **kwargs)
            else:
                timeout = self.timeout if left is None else min(self.timeout, left)
                response = self._session.request(method, url, timeout=timeout, **kwargs)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as e:
            with suppress(Exception):
                self._count_trouble(_request_failure(e, response)[0])
            print(f"Warning: {self.source_name} request failed: {_failure_text(e)}")
            # The countable line beside the text one (GH #322): kind and status only, never
            # the error's text, which for Google Books holds the URL and so its key. Naming
            # the kind must not turn a failed request into a raised one.
            with suppress(Exception):
                kind, status = _request_failure(e, response)
                log_scout_request_failed(source=self.source_name, kind=kind, status=status)
            return {}

    def _count(self) -> None:
        """Count a Hardcover request for the search that sends it (`core.request_tally`, GH #360); others are not."""
        if isinstance(self, HardcoverScout):
            request_tally.sent()

    def _count_trouble(self, kind: str) -> None:
        """Count how a Hardcover request that was counted as sent went wrong: refused with a 429, or failed."""
        if isinstance(self, HardcoverScout):
            request_tally.went_wrong("refused" if kind == RATE_LIMITED else "failed")

    def _single_try_session(self) -> requests.Session:
        session = getattr(self, "_one_try_session", None)
        if session is None:
            session = requests.Session()
            adapter = HTTPAdapter(max_retries=0)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            self._one_try_session = session
        return session

    def _request_headers(self) -> dict:
        """Headers sent on every light request (`_send`)."""
        return {}

    def _send(self, method: str, url: str, **kwargs) -> requests.Response:
        """One light request (`_LIGHT_RETRY`, `LIGHT_TIMEOUT`). The single seam for network
        I/O of the ISBN lookups and of Open Library; unit tests replace it (test/conftest.py)."""
        session = getattr(self, "_light_session", None)
        if session is None:
            session = requests.Session()
            session.headers.update(self._request_headers())
            adapter = HTTPAdapter(max_retries=self._light_retry)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            self._light_session = session
        return session.request(method, url, timeout=LIGHT_TIMEOUT, **kwargs)

    def _check_time(self) -> None:
        """Raise `SourceSkippedError` when whoever waits for this has no time left (`core.background.within`). That
        says nothing about the source."""
        left = background.seconds_left_here()
        if left is not None and left <= 0:
            raise SourceSkippedError(f"{self.source_name}: no time is left")

    def _fetch_json(self, method: str, url: str, **kwargs) -> dict | None:
        """A light request's JSON body; None for a 404.

        Raises:
            SourceSkippedError: not sent, as in `_check_time`.
            SourceUnavailableError: no answer, any other non-2xx status, or a body that is not a
                JSON object. The response, when there is one, is on the exception's
                `response` attribute.
        """
        self._check_time()
        try:
            response = self._send(method, url, **kwargs)
        except requests.RequestException as error:
            raise SourceUnavailableError(f"{self.source_name}: {type(error).__name__}") from error
        if response.status_code == 404:
            return None
        if not 200 <= response.status_code < 300:
            unavailable = SourceUnavailableError(f"{self.source_name}: HTTP {response.status_code}")
            unavailable.response = response
            raise unavailable
        try:
            body = response.json()
        except ValueError as error:
            raise SourceUnavailableError(f"{self.source_name}: the body is not JSON") from error
        if not isinstance(body, dict):
            raise SourceUnavailableError(f"{self.source_name}: the body is not a JSON object")
        return body


class LLMScout(BaseScout):
    """Abstract base class for scouts using LLMs for unstructured data."""

    def __init__(self, api_key: str = None, model_name: str = None, llm: GroundedLLM | None = None):
        key = api_key or gemini_api_key()
        if not key:
            raise ValueError(f"{self.__class__.__name__} requires a Gemini API key (GEMINI_API_KEY).")
        super().__init__(key)
        # Backend-selectable grounding LLM (Gemini default; Claude when AGENT_BACKEND=claude). Injectable
        # for tests. model_name is threaded into the Gemini provider (so it isn't silently ignored).
        self.model_name = model_name or grounding_model_name()
        self._llm = llm or get_grounded_llm(self.api_key, model_name=self.model_name)

    def _safe_extract_json(self, response_text: str, title: str, author: str, retry_count: int = 0) -> dict | None:
        """Cleans and parses LLM JSON output with descriptive error logging."""
        if not response_text:
            # The model can return no text part (e.g. a blocked response). Surface it as
            # a retry rather than crashing on .strip().
            print(f"Warning: empty LLM response for '{title}' by '{author}'.")
            return None

        text = json_payload(response_text)

        try:
            data = json.loads(text)
            if not isinstance(data, dict):
                raise ValueError("LLM returned non-dictionary JSON")
            return data
        except (json.JSONDecodeError, ValueError) as e:
            msg = f"Failed to parse LLM JSON for '{title}' by '{author}'."
            if retry_count == 0:
                print(f"Warning: {msg} Retrying... Error: {e}")
                return None
            raise ValueError(f"{msg} Output did not follow valid JSON after retry: {text[:100]}...") from e


# --- IMPLEMENTATIONS ---


class GoogleBooksScout(APIScout):
    """Scout for Google Books API."""

    # Asked after Open Library: these lookups count against the Google Books daily quota.
    isbn_lookup_order = 1
    isbn_lookup_skips_audio = True

    def __init__(self, api_key: str = None):
        key = api_key or os.environ.get("GOOGLE_BOOKS_API_KEY")
        super().__init__(key)

    def search(self, title: str, author: str, **kwargs) -> dict:
        global _gbooks_nokey_warned
        if not self.api_key and not _gbooks_nokey_warned:
            print(
                "Warning: GoogleBooksScout has no GOOGLE_BOOKS_API_KEY — using the very low "
                "unauthenticated quota; expect 429s on enrichment bursts. Get a free key: "
                "https://developers.google.com/books/docs/v1/using#APIKey"
            )
            _gbooks_nokey_warned = True
        base_url = "https://www.googleapis.com/books/v1/volumes"
        # search_title: a Goodreads-style "(Series, #1)" in the query finds boxed sets (GH #145).
        query = f"intitle:{search_title(title)} inauthor:{author}"
        params = {
            "q": query,
            # Several, not one: the first hit for a sequel is often its series opener (GH #145).
            "maxResults": 5,
            "langRestrict": "en",
            "printType": "books",
        }
        if self.api_key:
            params["key"] = self.api_key

        data = self._make_request("GET", base_url, params=params)
        if not data or not data.get("items"):
            return {}

        ranks = [self._rank(candidate, title, author) for candidate in data["items"]]
        # max() keeps the first of equals, so with no better match this is still the first hit.
        best = max(range(len(ranks)), key=lambda index: ranks[index])
        item = data["items"][best]
        book = item.get("volumeInfo") or {}
        isbn_13 = ""
        fits = self._edition_fits(item, kwargs.get("format", "Paperback"))
        if fits:
            for id_obj in book.get("industryIdentifiers", []):
                if id_obj.get("type") == "ISBN_13":
                    isbn_13 = english_isbn(id_obj.get("identifier")) or ""
                    break

        contributors = [{"name": a, "role": "Author"} for a in book.get("authors", [])]

        return {
            "google_id": item.get("id"),
            "isbn_13": isbn_13,
            "title": book.get("title"),
            "subtitle": book.get("subtitle"),
            "contributors": contributors,
            "published_date": book.get("publishedDate"),
            "description": book.get("description", ""),
            # GH #304: a caller filling ONE existing edition (`edition_only`) gets the count
            # only from a volume of that edition's medium, as it gets the ISBN.
            "page_count": book.get("pageCount") if fits or kwargs.get("edition_only") is not True else None,
            "genres": book.get("categories", []),
            "average_rating": book.get("averageRating"),
            "thumbnail": book.get("imageLinks", {}).get("thumbnail"),
            # What the record guard needs from selection (scouts/record_guard.py): a weaker,
            # subtitle-only title match is usable only if no result matched directly.
            "direct_candidate": any(is_direct_candidate(rank) for rank in ranks),
        }

    def lookup_isbn(self, isbn: str) -> dict | None:
        """The volume Google Books files under `isbn` (GH #201 cross-check). Only a volume that
        lists this ISBN-13 among its identifiers counts: the `isbn:` query is a search."""
        params = {"q": f"isbn:{isbn}", "maxResults": 3}
        if self.api_key:
            params["key"] = self.api_key
        data = self._fetch_json("GET", "https://www.googleapis.com/books/v1/volumes", params=params)
        for item in (data or {}).get("items") or []:
            info = item.get("volumeInfo") or {}
            identifiers = info.get("industryIdentifiers") or []
            if any(i.get("type") == "ISBN_13" and i.get("identifier") == isbn for i in identifiers):
                return {
                    "title": info.get("title"),
                    "subtitle": info.get("subtitle"),
                    "contributors": [{"name": a, "role": "Author"} for a in info.get("authors") or []],
                }
        return None

    @staticmethod
    def _rank(item: dict, title: str, author: str) -> tuple:
        info = item.get("volumeInfo") or {}
        return candidate_rank(
            info.get("title"), info.get("subtitle"), info.get("authors") or [], asked=title, author=author
        )

    @staticmethod
    def _edition_fits(item: dict, format_val: str) -> bool:
        """Whether this volume is an English edition in the medium asked for. A volume is one
        edition; its ISBN belongs on an edition row of the same medium only. Google Books has
        no audiobook volumes, so an audiobook never takes an ISBN from here."""
        language = (item.get("volumeInfo") or {}).get("language")
        if language not in (None, "en"):
            return False
        is_ebook = (item.get("saleInfo") or {}).get("isEbook") is True
        return medium(format_val) == (EBOOK if is_ebook else PRINT)


# Which version of the Hardcover lookup (search and selection) produced an answer. A tool that
# keeps answers between runs (the series backfill's and the work rebuild's checkpoints) stamps
# each with it and asks again for an answer of another version. Bump it whenever a change to
# the lookup can change which book is found. 2: GH #230 (the second search, no pick the guard
# would refuse, the empty-duplicate rule).
HARDCOVER_LOOKUP_VERSION = 2


class HardcoverScout(APIScout):
    """Scout for Hardcover.app GraphQL API."""

    narrator_source = narrators.CATALOG

    def __init__(self, api_key: str = None):
        key = api_key or os.environ.get("HARDCOVER_API_KEY")
        super().__init__(key)

    def search(self, title: str, author: str, **kwargs) -> dict:
        if not self.api_key:
            return {}
        hit, direct_candidate, incomplete = self._find_hit(title, author)
        record = self._record(hit, direct_candidate, title, **kwargs)
        if record and incomplete:
            # The second search got no answer: this is page 1's pick. A caller that cannot do
            # without Hardcover is told (`ScoutManager.collect(must_answer=...)`).
            record["lookup_incomplete"] = True
        return record

    def lookup_by_isbn(self, held_isbn: str, title: str, **kwargs) -> dict:
        """The record of the Hardcover book that holds an edition with ISBN-13 `held_isbn`, for
        the title asked for (`ScoutManager.corroborate`, GH #230), or {} when none does.
        `kwargs` are `search`'s: an `isbn` there is the caller's own edition, used, as in
        `search`, to pick the edition of the book found.

        One search for the ISBN and, when a hit holds it, the book request. Hardcover's search
        answers an ISBN it does not hold with its nearest match (live, 2026-12-25), so only a
        hit whose own `isbns` list the ISBN counts.

        Raises:
            SourceUnavailableError: Hardcover did not answer.
        """
        isbn = english_isbn(held_isbn)
        if not self.api_key or not isbn:
            return {}
        data = self._graphql(self._ISBN_SEARCH, {"q": isbn}, light=True)
        hits = (((data.get("search") or {}).get("results") or {}).get("hits")) or []
        docs = [h.get("document") or {} for h in hits if isinstance(h, dict)]
        holding = [d for d in docs if isinstance(d.get("isbns"), list) and isbn in d["isbns"]]
        if len(holding) != 1:
            return {}
        hit = holding[0]
        rank = self._rank(hit, kwargs.pop("author", None), title)
        record = self._record(hit, is_direct_candidate(rank), title, light=True, **kwargs)
        if record:
            record["found_by_isbn"] = isbn
        return record

    def _record(self, hit: dict | None, direct_candidate: bool, title: str, *, light: bool = False, **kwargs) -> dict:
        """The scout's record of the book a search hit names; {} when there is none."""
        format_val = kwargs.get("format", "Paperback")
        try:
            book_id = int(hit.get("id")) if hit else None
        except (TypeError, ValueError):
            book_id = None
        if book_id is None:
            return {}
        book = self._fetch_book(book_id, audio=medium(format_val) == AUDIO, light=light)
        if not book:
            return {}
        # What the record guard needs from selection (scouts/record_guard.py), all from the
        # search hit. Its `subtitle` is left out on purpose: live it holds edition text
        # ("Chapters 1-5" on Cinder, "The Illustrated Edition" on Harry Potter).
        return {
            # isbn: the edition the caller already holds (the narrator repair passes it), so
            # that exact edition is selected when Hardcover lists it.
            **self._book_to_metadata(
                book,
                format_val,
                asked=title,
                isbn=kwargs.get("isbn"),
                edition_only=kwargs.get("edition_only") is True,
            ),
            # Not defaulted: a hit that carries no series data must not read as "in no series".
            "series_names": hit.get("series_names"),
            "series_position": hit.get("featured_series_position"),
            # GH #300: EVERY series the book is in, each with its own position (the two keys
            # above name series without ids and give one position without saying whose).
            # None when the series part of the request had to be dropped: no answer.
            "series_links": self._series_links(book),
            # Hardcover's own id of the book. Read only by the links backfill's report (two
            # works that resolve to one book are listed there); the merge does not keep it.
            "hardcover_book_id": book_id,
            "alternative_titles": hit.get("alternative_titles"),
            "compilation": hit.get("compilation"),
            "direct_candidate": direct_candidate,
        }

    def _graphql(self, query: str, variables: dict, *, light: bool = False) -> dict:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"}
        url = "https://api.hardcover.app/v1/graphql"
        body = {"query": query, "variables": variables}
        # Sent as before unless light: the request seam's replacements in tests and tools
        # (`_Paced`) take no such keyword for the ordinary lookup.
        data = (
            self._make_request("POST", url, headers=headers, json=body, light=True)
            if light
            else self._make_request("POST", url, headers=headers, json=body)
        )
        if not isinstance(data, dict) or ("data" not in data and "errors" not in data):
            # `_make_request` answers {} for a timeout, a refused connection, a 401, and a 429
            # or 5xx that outlasted the session's retries. Every GraphQL answer carries `data`
            # or `errors`, so this one is no answer at all: raised, not read as "no record" or
            # retried as a thinner query. ScoutManager catches it per scout, so enrichment
            # carries on without Hardcover; only a caller that names Hardcover in
            # `collect(must_answer=...)` is told (the edition fill, GH #304).
            if data != {}:
                # `_make_request` has written the line for every failure it answers {} for.
                # This is the one it cannot see: a 2xx JSON body that is no GraphQL answer.
                # (A body of exactly `{}` is the same case and is not counted: it cannot be
                # told from a failure already counted.)
                log_scout_request_failed(source=self.source_name, kind=NOT_GRAPHQL, status=None)
            raise SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")
        if errors := data.get("errors"):
            # Hasura answers a rejected query with HTTP 200 and `errors`; without this line the
            # record is silently empty. Messages only: never the request or its headers.
            messages = [e.get("message") for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
            logger.warning("Hardcover GraphQL errors: %s", "; ".join(str(m) for m in messages) or "(no message)")
        return data.get("data") or {}

    # GH #230. The title alone first: Hardcover orders hits by how well the words match, then
    # by readers, so for a title several books share, the page holds the most-read ones and
    # can lack the asked author's ("Relentless" by R. A. Salvatore: 340 matches, ten Relentless
    # by others on the page). Without a Goodreads-style "(Series, #1)": with it the boxed
    # sets rank first.
    _TITLE_SEARCH = 'query($q: String!) { search(query: $q, query_type: "Book", per_page: 10) { results } }'
    # Then, unless the first page held the book by its own title and the author, the title and
    # the author in one query, most-read first. Every word must match somewhere, so the set is
    # the author's books of that title (1 to 3 for four of the five #230 cases); by readers,
    # because by word match the novel "The Eye of the World" ranked below 25 or more issues of
    # its comic adaptation (whose titles, series and alternative titles repeat the words) and
    # by readers it is first. 25 is the most Hardcover returns on one page. The companion
    # "workbook" that once kept the author out of the query is still found (live, 2026-12-25:
    # "Workbook on The Spanish Love Deception ..." among three hits) and still ranked below
    # the book by `candidate_rank`.
    _AUTHOR_SEARCH = (
        'query($q: String!) { search(query: $q, query_type: "Book", per_page: 25, sort: "users_count:desc") '
        "{ results } }"
    )
    _ISBN_SEARCH = 'query($q: String!) { search(query: $q, query_type: "Book", per_page: 5) { results } }'

    def _hits(self, query: str, words: str) -> tuple[list, bool]:
        """The hits of one search, and whether Hardcover holds more matches than it returned."""
        data = self._graphql(query, {"q": words})
        results = (data.get("search") or {}).get("results") or {}
        hits = [h for h in (results.get("hits") or []) if isinstance(h, dict)] if isinstance(results, dict) else []
        found = results.get("found") if isinstance(results, dict) else None
        more = not isinstance(found, int) or isinstance(found, bool) or found > len(hits)
        return hits, bool(hits) and more

    def _find_hit(self, title: str, author: str) -> tuple[dict | None, bool, bool]:
        asked = search_title(title)
        hits, more_held = self._hits(self._TITLE_SEARCH, asked)
        # Every word of the title must match in both searches, so when the first returned every
        # match it has (or none), the second can find nothing the first did not.
        if more_held and isinstance(author, str) and author.strip() and not self._found_outright(hits, author, title):
            seen = {str((h.get("document") or {}).get("id")) for h in hits}
            try:
                more, _ = self._hits(self._AUTHOR_SEARCH, f"{asked} {author.strip()}")
            except SourceUnavailableError:
                # Keep what page 1 gave rather than lose it to a transient failure; with
                # nothing usable there, the lookup did not answer.
                best, direct_candidate = self._select(hits, author, title)
                if best is None:
                    raise
                return best, direct_candidate, True
            hits += [h for h in more if str((h.get("document") or {}).get("id")) not in seen]
        best, direct_candidate = self._select(hits, author, title)
        return best, direct_candidate, False

    @classmethod
    def _found_outright(cls, hits: list, author: str, title: str) -> bool:
        """Whether the best hit is the book by its own title, by the author: not a match by
        an alternative title or a series position (the comic adaptation of "The Eye of the
        World" carries the novel's title as an alternative one), nor a subtitle match; and not
        a record with no reader and no ISBN, which may be an empty duplicate of the book
        (`_empty_duplicates`)."""
        for hit in hits:
            doc = hit.get("document") or {}
            genuine, authors, tier, by_title, _plain = cls._rank(doc, author, title)
            outright = genuine and authors == 2 and tier == DIRECT and by_title
            if outright and ((doc.get("users_read_count") or 0) or doc.get("isbns")):
                return True
        return False

    @staticmethod
    def _rank(doc: dict, author: str | None, title: str | None) -> tuple:
        return candidate_rank(
            doc.get("title"),
            None,
            doc.get("author_names") or [],
            asked=title or "",
            author=author,
            alternative_titles=doc.get("alternative_titles"),
            compilation=doc.get("compilation"),
            series_names=doc.get("series_names"),
            series_position=doc.get("featured_series_position"),
        )

    @classmethod
    def _select_hit(cls, hits: list, author: str, title: str | None = None) -> int | None:
        """The id of the hit `_select` picks."""
        best, _direct_candidate = cls._select(hits, author, title)
        try:
            return int(best.get("id")) if best else None
        except (TypeError, ValueError):
            return None

    @classmethod
    def _select(cls, hits: list, author: str, title: str | None = None) -> tuple[dict | None, bool]:
        """Pick the hit for the book asked for (GH #145).

        Hits are ordered by `record_guard.candidate_rank` — a real book before a study guide
        or boxed set, the author's before another author's, a direct title match before a
        subtitle match — and by readers only between equals. By readers alone a sequel lost
        to its more-read series opener.

        GH #230: no hit is picked when the best one is a record the guard always refuses: a
        study guide or set, another author's book, or another title. The lookup then answers
        "no record" without asking for that book, and never settles for a more-read book of
        the same title by someone else. An empty duplicate by the author ranks below the book
        (`_empty_duplicates`).

        Residual, named (PR #331 review): the authors judged here are the search index's
        `author_names`; the guard reads the fetched book's `contributions`. Live the two list
        the same people (illustrators and colourists included), but a record whose index entry
        lacks a credit the book carries is declined here where it used to be fetched and
        accepted.

        Returns:
            The hit's document (None when there is none), and whether ANY hit was a direct
            match for the title and author asked for.
        """
        docs = [h.get("document") or {} for h in hits]
        if not docs:
            return None, False
        ranks = [cls._rank(d, author, title) for d in docs]
        demoted = cls._empty_duplicates(docs, ranks)
        best = max(
            range(len(docs)),
            key=lambda index: (
                ranks[index][:2],
                index not in demoted,
                ranks[index][2:],
                docs[index].get("users_read_count") or 0,
            ),
        )
        direct_candidate = any(is_direct_candidate(rank) for index, rank in enumerate(ranks) if index not in demoted)
        genuine, authors, tier, _by_title, _plain = ranks[best]
        if not genuine or authors == 0 or tier == NO_MATCH:
            return None, direct_candidate
        return docs[best], direct_candidate

    @staticmethod
    def _empty_duplicates(docs: list[dict], ranks: list[tuple]) -> set[int]:
        """The hits by the asked author that are empty duplicates (PR #331 review): no reader and
        no ISBN, while another hit by the author that the guard can accept (a direct or
        subtitle match) has readers or ISBNs: the review's "Harry Potter and the Sorcerer's
        Stone" and "Sapiens" shapes. Such a hit ranks below that book and is not counted as a
        direct match among the results (if it were, the guard would refuse the subtitled book).
        A new release with ISBNs and no reader yet is not empty, and neither, by that rule, is
        John Ferling's 0-reader "Whirlwind" (book 933297), whose index entry holds ISBNs: it
        still beats his "Whirlwind: The American Revolution and the War That Won It"."""

        def empty(doc: dict) -> bool:
            return not (doc.get("users_read_count") or 0) and not doc.get("isbns")

        by_author = [index for index, rank in enumerate(ranks) if rank[0] and rank[1] == 2]
        if not any(ranks[index][2] != NO_MATCH and not empty(docs[index]) for index in by_author):
            return set()
        return {index for index in by_author if empty(docs[index])}

    # GH #300. Every series link of the book, in the book request itself (no extra call). The
    # field names answered live on 2026-12-24. `canonical` is the series a duplicate series
    # row points at ("Mistborn" -> "The Mistborn Saga"): the canonical one is the series.
    _SERIES_LINKS = """
                    book_series {
                        position
                        details
                        featured
                        compilation
                        series {
                            id
                            name
                            books_count
                            primary_books_count
                            is_completed
                            canonical_id
                            canonical { id name books_count primary_books_count is_completed }
                        }
                    }"""

    # How many editions with no language are asked for beside the 40 English ones. They come
    # most-used first, and the books that need them have few editions (GH #304).
    _UNLABELLED_EDITIONS = 20

    def _fetch_book(
        self, book_id: int, *, audio: bool = False, series: bool = True, unlabelled: bool = True, light: bool = False
    ) -> dict | None:
        """The book, its tags, its series links, its most-used English editions and its
        most-used editions with no language set, in one request.

        Args:
            book_id: Hardcover's book id.
            audio: The request is for an audiobook. Hardcover credits narrators on the audio
                edition, not on the book (GH #193), so the query then also asks for each
                edition's credits and, as `audio_editions`, for the book's most-used audio
                editions whatever their language field says (it is often empty on audio).
            series: Ask for the book's series links (GH #300). The returned book has no
                `book_series` key when this part was left out.
            unlabelled: Ask for the editions with no language (GH #304). The returned book
                has no `unlabelled_editions` key when this part was left out.
        """
        # Editions: English only, most-used first, bounded. Unfiltered, a popular book returns
        # hundreds of editions in no useful order (582 for Harry Potter, the first one
        # Portuguese), and the old "first edition" fallback stored a translation's ISBN.
        #
        # GH #304: and, as a list of their own, the most-used editions whose language is not
        # set. Hardcover leaves it empty on many editions (live, 2026-12-24: the only ebook
        # edition of "A Bargain So Bloody", with 74 of the book's 75 users), and the English
        # filter never returns those. A list of their own, so that no English edition is
        # pushed out of the 40 by one of them; `_pick_edition` decides which of them may be
        # used. `language_id: {_is_null: true}` answered live on 2026-12-24.
        edition_credits = "contributions { author { name } contribution }" if audio else ""
        # `audio_editions` below also asks for `isbn_13` and `country`: the narrator fallback
        # judges an audio edition with no language by them (`_reads_as_english`). Both are
        # fields of the same type the list above already asks for.
        edition_fields = f"""
                        title
                        isbn_13
                        edition_format
                        pages
                        audio_seconds
                        release_date
                        users_count
                        country {{ name }}
                        language {{ code2 }}
                        reading_format {{ format }}
                        {edition_credits}"""
        # reading_format_id 2 is Hardcover's "Listened" class.
        audio_editions = (
            """
                    audio_editions: editions(
                        where: {reading_format_id: {_eq: 2}}
                        order_by: {users_count: desc}
                        limit: 10
                    ) {
                        title
                        isbn_13
                        edition_format
                        users_count
                        country { name }
                        language { code2 }
                        reading_format { format }
                        contributions { author { name } contribution }
                    }"""
            if audio
            else ""
        )
        unlabelled_editions = (
            f"""
                    unlabelled_editions: editions(
                        where: {{language_id: {{_is_null: true}}}}
                        order_by: {{users_count: desc}}
                        limit: {self._UNLABELLED_EDITIONS}
                    ) {{{edition_fields}
                    }}"""
            if unlabelled
            else ""
        )
        query = f"""
            query GetBook($id: Int!) {{
                books(where: {{id: {{_eq: $id}}}}) {{
                    title
                    description
                    pages
                    release_date
                    contributions {{ author {{ name }} contribution }}
                    moods: cached_tags(path: "Mood")
                    genres: cached_tags(path: "Genre")
                    editions(
                        where: {{language: {{code2: {{_eq: "en"}}}}}}
                        order_by: {{users_count: desc}}
                        limit: 40
                    ) {{{edition_fields}
                    }}{unlabelled_editions}{audio_editions}{self._SERIES_LINKS if series else ""}
                }}
            }}
        """
        data = self._graphql(query, {"id": book_id}, light=light)
        if unlabelled and not isinstance(data.get("books"), list):
            # Hardcover answered, but refused the query (GraphQL `errors`) or held no data.
            # The newest optional part goes first: a change at Hardcover to how an edition
            # with no language is asked for then costs those editions, not the record, its
            # series links or its narrators. The requests below are all sent without it.
            # Worst case: one request more than before #304 (five for an audiobook).
            logger.warning(
                "Hardcover book %s: the query returned no data; retrying without the editions that have no language",
                book_id,
            )
            return self._fetch_book(book_id, audio=audio, series=series, unlabelled=False, light=light)
        if series and audio and not isinstance(data.get("books"), list):
            # Hardcover answered, but refused the query (GraphQL `errors`) or held no data,
            # and the query had both optional parts. The series part goes first: a change to
            # it at Hardcover then costs the series, not the record, and the audio part is
            # still asked for. If THAT request fails too, the audio part was the cause (or
            # both were), and the branch below asks for the series part again without it.
            logger.warning("Hardcover book %s: the query returned no data; retrying with fewer parts", book_id)
            return self._fetch_book(book_id, audio=True, series=False, unlabelled=False, light=light)
        if audio and not isinstance(data.get("books"), list):
            # The audio fields were refused (or there was no data): ask once more without
            # them, so the ISBN, length, description and tags still arrive (no narrators),
            # and WITH the series links, which the request above was sent without. A request
            # that got no answer at all raised in `_graphql` and is never retried as a
            # thinner query. Worst case for an audiobook: five requests (every part,
            # without the unlabelled editions, without series, without audio, plain).
            logger.warning("Hardcover book %s: the audiobook query returned no data; retrying without it", book_id)
            return self._fetch_book(book_id, audio=False, series=True, unlabelled=False, light=light)
        if series and not isinstance(data.get("books"), list):
            logger.warning("Hardcover book %s: the query returned no data; retrying without its series links", book_id)
            return self._fetch_book(book_id, audio=False, series=False, unlabelled=False, light=light)
        books = data.get("books") or []
        return books[0] if books else None

    @staticmethod
    def _series_links(book: dict) -> list[dict] | None:
        """Every series link of the book as plain values, in Hardcover's order, or None when
        the book was fetched without its links (`_fetch_book(series=False)`).

        A link to a duplicate series row is given as a link to its canonical series: the
        canonical id, name and sizes. Only when the canonical series itself came back: live
        (2026-12-24) some series carry a `canonical_id` that points at no series Hardcover
        returns ("The Perfect Marriage", series 132709, state "active"), and such a link keeps
        the series' own id. `featured` is passed on for the record only: it marks the universe
        list on one book and the plot line on another (seen live), so no rule may read it.
        """
        raw = book.get("book_series")
        if not isinstance(raw, list):
            return None
        links = []
        for link in raw:
            series = link.get("series") if isinstance(link, dict) else None
            if not isinstance(series, dict):
                continue
            canonical = series.get("canonical")
            if isinstance(canonical, dict) and canonical.get("id") is not None:
                series = canonical
            links.append(
                {
                    "series_id": series.get("id"),
                    "name": series.get("name"),
                    "position": link.get("position"),
                    "details": link.get("details"),
                    "compilation": link.get("compilation") is True,
                    "featured": link.get("featured") is True,
                    "books_count": series.get("books_count"),
                    "primary_books_count": series.get("primary_books_count"),
                    "is_completed": series.get("is_completed"),
                }
            )
        return links

    @staticmethod
    def _pick_edition(book: dict, format_val: str, asked: str, *, isbn: str | None = None) -> dict:
        """The English edition in the medium asked for (audio, ebook or print), or {}.

        An edition with the ISBN asked for wins outright: a reader who has that exact edition
        keeps it, even a dramatisation. Otherwise, for an audiobook, a reading of the book is
        preferred: a dramatisation, full-cast or radio production or an abridgement
        (`is_other_production`) is chosen only when no other audio edition exists, since its
        length, ISBN and cast describe another recording (GH #236 follow-up to ADR-090; live,
        Good Omens' most-used audio edition is the BBC Radio 4 dramatisation). Then: one that
        has an ISBN first, then the exact format ("Paperback" over "Hardcover"), then a US
        edition, then the most used. No fallback to another medium or language: its ISBN,
        pages-as-printed and date would describe a different edition.

        GH #304: the editions with NO language (`unlabelled_editions`) are a FALLBACK. They
        are looked at only when no edition of the English list fits the medium, so a book
        that had such an edition gets the pick it got before. One of them is a candidate only
        when everything it says reads as this book in English (`_reads_as_english`), and
        among them the order is: an ISBN first, then the most used, then the exact format,
        then a US edition. Use comes before format text here because most of these editions
        carry no format text at all. `english_isbn` on the stored value is not enough for
        them: live (2026-12-24), Harry Potter's unlabelled editions include a Russian ebook
        (9781781109571) and a German edition (9780685360958) under 978-1 and 978-0, and an
        edition's pages and date are never checked by it.

        Residuals, all only when the book has no English-labelled edition in the medium: a
        translation with no language and no country, and no ISBN or one in an English group,
        is taken when its title is the book's exactly, or the book's with a bracket that
        holds the translation's own series name or subtitle ("Cinder (Luna-Chroniken, Band
        1)": the bracket names no language and is dropped when titles are compared), or a
        language or word `record_guard.names_another_language` does not know. So is an
        unlabelled large-print or library-binding edition, as a labelled one would be. An
        ISBN taken this way still goes through the second-source check
        (scouts/isbn_check.py); pages, date and length do not. `_book_to_metadata` writes
        one warning for every such pick.
        """
        want = medium(format_val)
        if not want:
            return {}

        def same_format(edition_format: object, asked_format: object) -> bool:
            # "Trade Paperback" is the paperback asked for (core.formats, ADR-074).
            known = canonical_format(edition_format)
            if known is not None:
                return known == canonical_format(asked_format)
            return str(edition_format or "").casefold() == str(asked_format or "").casefold()

        def fits(e: dict) -> bool:
            language = e.get("language")
            if isinstance(language, dict) and language.get("code2") not in (None, "en"):
                return False
            if medium(e.get("edition_format"), (e.get("reading_format") or {}).get("format")) != want:
                return False
            # An edition row of a book can be a boxed set that contains it (seen live under
            # Harry Potter: "Harry Potter Books 1-7 Special Edition Boxed Set").
            return not is_derivative(e.get("title"), asked)

        def has_isbn(e: dict) -> bool:
            return bool(english_isbn(e.get("isbn_13")))

        def exact_format(e: dict) -> bool:
            return same_format(e.get("edition_format"), format_val)

        def from_the_us(e: dict) -> bool:
            return ((e.get("country") or {}).get("name")) == "United States of America"

        def users(e: dict) -> int:
            return e.get("users_count") or 0

        def rank(e: dict) -> tuple:
            return (has_isbn(e), exact_format(e), from_the_us(e), users(e))

        def unlabelled_rank(e: dict) -> tuple:
            return (has_isbn(e), users(e), exact_format(e), from_the_us(e))

        candidates = [e for e in (book.get("editions") or []) if fits(e)]
        if not candidates:
            names = HardcoverScout._book_names(book, asked)
            candidates = [
                e
                for e in (book.get("unlabelled_editions") or [])
                if fits(e) and HardcoverScout._reads_as_english(e, want, names)
            ]
            rank = unlabelled_rank
        wanted_isbn = english_isbn(isbn)
        if matched := [e for e in candidates if wanted_isbn and english_isbn(e.get("isbn_13")) == wanted_isbn]:
            return max(matched, key=rank)
        if want == AUDIO:
            candidates = [e for e in candidates if not is_other_production(e, asked)] or candidates
        return max(candidates, key=rank) if candidates else {}

    @staticmethod
    def _book_names(book: dict, asked: object) -> list[str]:
        """The titles an edition of the book may carry: the title asked for, as asked and as
        searched, and Hardcover's own."""
        asked_as = (asked, search_title(asked) if isinstance(asked, str) else None, book.get("title"))
        return [name for name in dict.fromkeys(asked_as) if isinstance(name, str) and name.strip()]

    @staticmethod
    def _reads_as_english(edition: dict, want: str, names: list[str]) -> bool:
        """Whether an edition Hardcover gives no language reads as the book in English. All of:

        - It has no language at all (one with a language belongs to the English list).
        - Its medium does not rest on the reading format "Read" alone. Hardcover files an
          edition nobody described as "Read": live, the Russian Pottermore ebook
          (9781781109571; Pottermore publishes no print) is "Read" with no format text, and so
          are most of Harry Potter's unlabelled editions. A print edition must say so in its
          format text. "Ebook" and "Listened" are set by someone and are taken as given.
        - Its ISBN, if it has one, is in an English-language registration group.
        - Its country, if it has one, is an English-speaking one
          (`record_guard.ENGLISH_SPEAKING_COUNTRIES`).
        - Its title does not name another language in a bracket ("Dune (German Edition)":
          the title comparison drops a trailing bracket).
        - Its title is one of `names` (the title asked for, as asked and as searched, and
          the book's own), a direct match (`record_guard.title_tier`). A subtitle match is not
          enough: "Dune: Der Wüstenplanet" has that shape. The Open Library scout has the
          same title rule for such editions (`OpenLibraryScout._is_this_book`).

        Args:
            edition: An edition of `unlabelled_editions` that is in the medium asked for.
            want: The medium asked for.
            names: The titles the edition may carry.
        """
        if edition.get("language") is not None:
            return False
        if want == PRINT and medium(edition.get("edition_format")) != PRINT:
            return False
        if edition.get("isbn_13") and not english_isbn(edition.get("isbn_13")):
            return False
        country = (edition.get("country") or {}).get("name")
        if country and country not in ENGLISH_SPEAKING_COUNTRIES:
            return False
        title = edition.get("title")
        if names_another_language(title):
            return False
        return any(title_tier(title, name)[0] == DIRECT for name in names)

    @staticmethod
    def _narrator_credits(contributions: object) -> list[str]:
        """The real narrators among Hardcover credits ("Narrator", "Reader", "Performer"; no
        "Various" or "Full Cast"), once each, in credit order."""
        names = [
            (credit.get("author") or {}).get("name")
            for credit in (contributions if isinstance(contributions, list) else [])
            if isinstance(credit, dict) and narrators.is_narrator_role(credit.get("contribution"))
        ]
        return narrators.usable_narrators(names)

    @classmethod
    def _edition_narrators(
        cls, book: dict, selected: dict, asked: str, *, fallback: bool = True
    ) -> tuple[list[str], str | None]:
        """Narrators for an audiobook request, and where they came from: the selected
        edition's own credits (SELECTED_EDITION); else, with `fallback`, those of the most-used
        English audio edition of this book that credits one (OTHER_EDITION; one with no
        language counts only when it reads as the book in English, `_reads_as_english`);
        else a narrator the book itself credits (BOOK_CREDIT). A fallback edition must be a
        reading of this book: not a boxed set or other derivative (as `_pick_edition` skips its
        ISBN), and not a dramatisation, full-cast or radio production or an abridgement, whose
        cast is not the reading's narrator.

        `fallback` is False when the ISBN asked for selected the edition: that is the reader's
        own recording, and another recording's reader is not its narrator (review of PR #237:
        the BBC Radio 4 CD, which credits only its adapter, took Martin Jarvis's reading)."""
        if names := cls._narrator_credits(selected.get("contributions")):
            return names, SELECTED_EDITION
        if not fallback:
            return [], None

        names_of_the_book = cls._book_names(book, asked)

        def usable(edition: dict) -> bool:
            language = edition.get("language")
            if isinstance(language, dict) and language.get("code2") not in (None, "en"):
                return False
            reading_format = (edition.get("reading_format") or {}).get("format")
            if medium(edition.get("edition_format"), reading_format) != AUDIO:
                return False
            # GH #304: an audio edition with no language lends its narrator only when the
            # picker would take it: a translation's reader is not this reading's narrator.
            if language is None and not cls._reads_as_english(edition, AUDIO, names_of_the_book):
                return False
            return not is_derivative(edition.get("title"), asked) and not is_other_production(edition, asked)

        audio_editions = [e for e in book.get("audio_editions") or [] if isinstance(e, dict) and usable(e)]
        for edition in sorted(audio_editions, key=lambda e: e.get("users_count") or 0, reverse=True):
            if names := cls._narrator_credits(edition.get("contributions")):
                return names, OTHER_EDITION
        names = cls._narrator_credits(book.get("contributions"))
        return names, (BOOK_CREDIT if names else None)

    def _book_to_metadata(
        self,
        book: dict,
        format_val: str,
        *,
        asked: str | None = None,
        isbn: str | None = None,
        edition_only: bool = False,
    ) -> dict:
        """The scout's record of a Hardcover book, for the format asked for.

        Args:
            book: The book as `_fetch_book` returned it.
            format_val: The format asked for.
            asked: The title asked for; the book's own when None.
            isbn: The ISBN of the edition the caller already holds, if any (`_pick_edition`).
            edition_only: The caller is filling ONE edition that already exists (the
                completion pass, GH #304). The page count is then the selected edition's or
                nothing. Otherwise (a new work's first edition) the book's own count stands
                in when no edition was selected or the selected one has none (ADR-075). The
                book's count is some edition's, often another medium's: live, the 497 pages
                of "A Bargain So Bloody" are the paperback's and were stored on the ebook.
        """
        asked_title = asked if asked is not None else (book.get("title") or "")
        selected = self._pick_edition(book, format_val, asked_title, isbn=isbn)

        audio_seconds = selected.get("audio_seconds")
        # A narrator credit ("Narrator", "Reader", "Performer") is never a work credit: persist
        # would store it as one (GH #193).
        contributors = []
        for c in book.get("contributions") or []:
            name = (c.get("author") or {}).get("name")
            role = c.get("contribution") or "Author"
            if name and not narrators.is_narrator_role(role):
                contributors.append({"name": name, "role": role})
        audio = medium(format_val) == AUDIO
        wanted_isbn = english_isbn(isbn)
        selected_isbn = english_isbn(selected.get("isbn_13"))
        by_isbn = bool(wanted_isbn) and selected_isbn == wanted_isbn
        # Only an audiobook edition has narrators: a print or ebook request takes none.
        names, names_from = (
            self._edition_narrators(book, selected, asked_title, fallback=not by_isbn) if audio else ([], None)
        )

        edition_release = selected.get("release_date")
        unlabelled = any(selected is e for e in book.get("unlabelled_editions") or [])
        if unlabelled:
            # GH #304: taken on its title, ISBN group and country, not on a language Hardcover
            # states. One line for every such pick, so a stored one leaves a trail (catalog
            # data only).
            logger.warning(
                "Hardcover: %r as %s took an edition with no language, as a fallback: ISBN %s (GH #304)",
                asked_title,
                format_val,
                selected_isbn or "none",
            )
        return {
            "title": book.get("title"),
            "contributors": contributors,
            "narrator_names": names,
            # Provenance, for a caller that must know which recording it is told about (the
            # narrator repair): where the narrators came from (SELECTED_EDITION, OTHER_EDITION,
            # BOOK_CREDIT or None), the selected edition's own ISBN (before any cross-check),
            # whether the ISBN asked for selected it, whether it is another production, and
            # (GH #304) whether Hardcover gives it no language: such an edition was taken on
            # its title, ISBN group and country, which the narrator repair does not treat as
            # verified.
            "narrators_from": names_from,
            "selected_edition_isbn": selected_isbn,
            "selected_by_isbn": by_isbn,
            "selected_is_production": bool(audio and selected and is_other_production(selected, asked_title)),
            "selected_is_unlabelled": unlabelled,
            "edition_format": selected.get("edition_format"),
            "page_count": selected.get("pages") or (None if edition_only else book.get("pages")),
            "publication_date": edition_release,
            # The edition's date stands in for the work's only when it is a believable edition
            # date (GH #241): "0006-01-01" would otherwise become the work's year 6. The
            # book's own date is taken as given, since a work may be ancient.
            "original_publication_date": book.get("release_date")
            or (edition_release if is_plausible_edition_date(edition_release) else None),
            "isbn_13": english_isbn(selected.get("isbn_13")),
            "moods": {m.get("tagSlug") for m in (book.get("moods") or []) if m.get("tagSlug")},
            "genres": {g.get("tagSlug") for g in (book.get("genres") or []) if g.get("tagSlug")},
            "description": book.get("description", ""),
            "audio_minutes": audio_seconds // 60 if audio_seconds else None,
        }


# 500 hours. The longest real listings (complete-works collections) run to a few hundred hours;
# anything past this is a unit mix-up (seconds) or garbage, and a wrong length is never repaired.
MAX_AUDIO_MINUTES = 500 * 60


class DirectKnowledgeScout(LLMScout):
    """Scouts audiobook metadata using direct LLM knowledge and search grounding."""

    def search(self, title: str, author: str, **kwargs) -> dict:
        return self.scout_audiobook(title, author)

    caller = "metadata_scout.direct_knowledge"

    def scout_audiobook(self, title: str, author: str) -> dict:
        """Ask the grounded model for an audiobook's narrators and length, as an enforced schema.

        An answer whose record PROVES no search ran is not used (and is logged as
        ``audiobook_answer_discarded_no_search``): narrators and lengths from the model's memory
        were wrong for indie and Audible-exclusive titles (GH #193). Only the Interactions
        record can prove that. On the generateContent rollback transport and the Claude
        provider the record cannot tell, so the rule cannot be enforced there and the answer
        is used, as before ADR-093.

        Returns:
            ``{"title", "narrator_names", "audio_minutes"}``, cleaned, or ``{}`` when nothing
            usable came back. Provider errors (key, quota, outage) propagate; ScoutManager
            prints a "scout failed" warning and carries on with the other scouts.
        """
        prompt = scout_prompts.render(scout_prompts.AUDIOBOOK_FACTS, title=title, author=author)
        try:
            answer = self._llm.generate_json(prompt, AudiobookFacts, grounded=True, caller=self.caller)
        except SchemaUnsupportedError:
            logger.warning("%s: schema refused; falling back to prompt JSON", self.caller, exc_info=True)
            return self._prompt_json_fallback(title, author)
        if answer.data is None:
            return {}
        if answer.searched is False:
            log_audiobook_discarded(caller=self.caller, title=title, path="schema")
            return {}
        return self._facts(answer.data)

    def _prompt_json_fallback(self, title: str, author: str) -> dict:
        """The pre-schema prompt, sent once through the path that reports the search record."""
        prompt = scout_prompts.render(scout_prompts.AUDIOBOOK_FACTS_JSON, title=title, author=author)
        answer = generate_with_grounding(self._llm, prompt)
        if record_proves_no_search(answer):
            log_audiobook_discarded(caller=self.caller, title=title, path="prompt_json_fallback")
            return {}
        data = self._safe_extract_json(answer.text, title, author)
        if not data:
            return {}
        try:
            # Prompt JSON has no enforced shape: a key the model left out is an empty fact here,
            # as it was before the schema, not a reason to lose the rest of the answer.
            facts = AudiobookFacts.model_validate({"narrators": [], "audio_minutes": None, **data})
        except ValidationError:
            logger.warning("%s: fallback answer did not validate", self.caller)
            return {}
        return self._facts(facts)

    @staticmethod
    def _facts(facts: AudiobookFacts) -> dict:
        """The answer as ScoutManager takes it, cleaned: HTML entities unescaped (the trial
        returned "Esm&eacute; Creed-Miles", which persist would store as a second narrator),
        placeholder and repeated narrators dropped (`narrators.usable_narrators`), and an
        implausible length treated as missing."""
        names = narrators.usable_narrators([html.unescape(n) for n in facts.narrators])
        minutes = facts.audio_minutes
        if minutes is not None and not 0 < minutes <= MAX_AUDIO_MINUTES:
            minutes = None
        # Judged after cleaning: an answer with neither narrators nor a length says nothing
        # about the audiobook, and a truthy dict would count the scout as a contributing
        # source (GH #98).
        if not names and minutes is None:
            return {}
        title = html.unescape(facts.title).strip() if facts.title else None
        return {"title": title or None, "narrator_names": names, "audio_minutes": minutes}


class LLMTropeScout(LLMScout):
    """Scouts deep literary tropes for a work using LLM knowledge."""

    caller = "metadata_scout.tropes"

    def search(self, title: str, author: str, **kwargs) -> dict:
        """Ask the grounded model for a work's tropes, as an enforced schema.

        A search is offered but not required: tropes of a well-known book are fine from the
        model's memory. ``generate_json`` still logs what the search tool did, under
        ``caller``.

        Returns:
            ``{"tropes": [{"trope_name", "description", "relevance_score", "justification"}]}``,
            or ``{}`` when there are none (GH #98: empty must be falsy so ScoutManager does not
            count the scout as a contributing source). Provider errors propagate.
        """
        prompt = scout_prompts.render(scout_prompts.TROPES, title=title, author=author)
        try:
            answer = self._llm.generate_json(prompt, TropeList, grounded=True, caller=self.caller)
        except SchemaUnsupportedError:
            logger.warning("%s: schema refused; falling back to prompt JSON", self.caller, exc_info=True)
            return self._prompt_json_fallback(title, author)
        return self._tropes(answer.data)

    def _prompt_json_fallback(self, title: str, author: str) -> dict:
        """The pre-schema prompt, sent once."""
        prompt = scout_prompts.render(scout_prompts.TROPES_JSON, title=title, author=author)
        data = self._safe_extract_json(self._llm.generate(prompt, grounded=True), "Tropes", title)
        if not data:
            return {}
        try:
            return self._tropes(TropeList.model_validate(data))
        except ValidationError:
            logger.warning("%s: fallback answer did not validate", self.caller)
            return {}

    @staticmethod
    def _tropes(tropes: TropeList | None) -> dict:
        if tropes is None or not tropes.tropes:
            return {}
        return {"tropes": [item.model_dump() for item in tropes.tropes]}


# --- THE MANAGER ---


# GH #399: the sources whose credits name a role, by `source_name` (as `work_rebuild`'s
# recorded stand-ins are named too). Every other source's names are judged as names with no
# role (the safe default, review of PR #400): Google Books' `authors` and Open Library's
# `author_name` list every name on a volume, and the scouts call each an Author; recorded
# live, publishers ("Aethon", "Perfection Learning Corporation"), a narrator, a translator,
# and the author again in another spelling. The model scouts list no contributors. A
# Hardcover credit with no role is read as an Author (`HardcoverScout._book_to_metadata`),
# its convention for the main credit.
SOURCES_WITH_ROLES = frozenset({"HardcoverScout"})
AUTHOR_ROLE = "Author"
# What a role-carrying source's role says about a name a source without roles lists as an
# Author. Whole words of the role, case ignored, in this order: a foreword, introduction or
# afterword vetoes ("Foreword Writer", "Author of the Foreword"); then an author or writer
# vouches ("Translator and Author", "Co-Author", "coauthor", "Ghostwriter": a word ending in
# "writer"); then a translator, editor, narrator or cover artist vetoes ("Editor-in-Chief");
# anything else is neutral ("Creditor", "Authorized by", "Illustrator", words in other
# languages).
VOUCHES, VETOES, NEUTRAL = "vouches", "vetoes", "neutral"
_PIECE_WORDS = frozenset({"foreword", "forewords", "introduction", "introductions", "afterword", "afterwords"})
_AUTHOR_WORDS = frozenset({"author", "authors", "coauthor", "coauthors"})
_NOT_AUTHOR_WORDS = frozenset(
    {"translator", "translators", "translation", "editor", "editors", "narrator", "narrators"}
)


def _role_says(role: object) -> str:
    """Whether a role-carrying source's role for a person vouches for them as an Author
    (`VOUCHES`), says they are not one (`VETOES`), or neither (`NEUTRAL`). No role, or an
    empty one, vouches: Hardcover's convention for the main credit. See the rule above."""
    if role is None:
        return VOUCHES
    if not isinstance(role, str):
        return NEUTRAL
    words = re.findall(r"[a-z]+", role.casefold())
    if not words:
        return VOUCHES
    if _PIECE_WORDS.intersection(words):
        return VETOES
    if _AUTHOR_WORDS.intersection(words) or any(word.endswith("writer") for word in words):
        return VOUCHES
    cover_artist = any(a == "cover" and b == "artist" for a, b in zip(words, words[1:], strict=False))
    if cover_artist or _NOT_AUTHOR_WORDS.intersection(words) or narrators.is_narrator_role(role):
        return VETOES
    return NEUTRAL


def _same_person(a: str, b: str) -> bool:
    """The merge's comparison of two names (`ScoutManager._merge_contributors`), not widened
    by GH #399: "Darrin P. Lunde" is not "Darrin Lunde" to it."""
    # Imported here: persist imports the scouts package.
    from agentic_librarian.etl.persist import same_author_spelling

    if not isinstance(a, str) or not isinstance(b, str):
        # An Author asked as None (no caller does; persist's rule takes text only).
        return person_key(a) == person_key(b)
    return person_key(a) == person_key(b) or same_author_spelling(a, b)


def _asked_parts(author: str) -> tuple[str, ...]:
    """The people a credit asked for names: each part of a joined credit ("A and B", "A & B",
    "A, B") by the author-credit repair's own splitter (`credit_shape`), else the credit."""
    # Imported here: etl imports the scouts package.
    from agentic_librarian.etl.author_credit_names import COMBINED, credit_shape

    shape = credit_shape(author)
    return shape.parts if shape.kind == COMBINED else (author,)


def _the_asked_author_means(name: str, credits: list[tuple[str, dict]], author: str) -> bool:
    """Whether `name` is a source's spelling of (a part of) the Author asked for.

    For a part of the asked credit, the people the sources list are compared to it by the
    record guard's own check (`author_listed`). The name counts only when it is the ONE such
    person (distinct by `_same_person`), it is not a shorter name than the part ("Neil" for
    "Neil Gaiman" says less than the reader did). A source listing the part's own spelling is
    one such person, so another's variant of it makes two and is not vouched for ("Darrin P.
    Lunde" beside a listed "Darrin Lunde"). "Brandon Sanderson" for "Sanderson" counts; "Will
    Smith" beside "Zadie Smith" for "Smith" does not.
    """
    for part in _asked_parts(author):
        matching: list[str] = []
        for _source, credit in credits:
            listed = credit["name"]
            if author_listed(part, [listed]) is True and not any(_same_person(listed, m) for m in matching):
                matching.append(listed)
        if len(matching) != 1 or not _same_person(matching[0], name):
            continue
        name_words, part_words = person_key(name), person_key(part)
        if isinstance(name_words, frozenset) and isinstance(part_words, frozenset) and name_words < part_words:
            continue
        return True
    return False


def _why_not_vouched(name: str, source: str, credits: list[tuple[str, dict]], author: str) -> str | None:
    """Why a name that `source`, a source without roles, lists is NOT an Author (GH #399);
    None when it is one. In this order:

    1. A source with roles lists the person: a role that vouches makes them an Author; one
       that vetoes (`_role_says`) keeps them out, whatever else says otherwise (Hardcover's
       "Christopher Tolkien", Editor, for a book asked as "Tolkien"). A neutral role counts
       for neither.
    2. They are the source's spelling of the Author asked for (`_the_asked_author_means`).
    3. Another source without roles lists them too. A name one source lists twice is still
       one source.
    """
    others = [(other, credit) for other, credit in credits if other != source and _same_person(credit["name"], name)]
    roles = [credit.get("role") for other, credit in others if other in SOURCES_WITH_ROLES]
    said = [_role_says(role) for role in roles]
    if VOUCHES in said:
        return None
    if VETOES in said:
        return f"Hardcover lists them as {roles[said.index(VETOES)]}"
    if _the_asked_author_means(name, credits, author):
        return None
    if any(other not in SOURCES_WITH_ROLES for other, _credit in others):
        return None
    return "no second source confirms"


class ScoutManager:
    """Orchestrates multiple scouts and merges their results."""

    def __init__(self):
        self.scouts: list[tuple[BaseScout, int]] = []

    def register_scout(self, scout: BaseScout, priority: int = 1):
        """Registers a scout with a given priority (lower = higher priority)."""
        self.scouts.append((scout, priority))
        self.scouts.sort(key=lambda x: x[1])

    @staticmethod
    def _merge_contributors(held: list[dict], credits: list[tuple[str, dict]], *, title: str, author: object) -> None:
        """Add the sources' credits to `held` (the Author asked for), one per person and role.

        A person is their name's words, ignoring case, accents and punctuation (`person_key`:
        Open Library writes "R. F. Kuang" where Hardcover and the reader write "R.F. Kuang"),
        or the same spelling in other spacing or punctuation (persist's author-row rule,
        `same_author_spelling`: the guard accepts a record by "C.G. Drews" for a book asked
        under "CG Drews", GH #300). The FIRST spelling held is kept: the one asked for, which
        the lookup and persist find the work and its author row by, then the higher-priority
        source's.

        GH #399: a credit from a source not in `SOURCES_WITH_ROLES` is kept only when
        `_why_not_vouched` has no reason against it. The rest are dropped, under no role, and
        counted in one warning that says why. `held`'s first entry, the Author asked for, is
        never dropped: it is not a credit here. With no Author asked for (an import row with
        a blank author), nothing is judged: the sources' names are then the book's only
        credits, as before the rule.

        Args:
            held: The merged row's contributors so far; extended in place.
            credits: (source name, contributor with a usable name) of every merged record, in
                priority order.
            title: The title asked for, for the warning.
            author: The Author asked for.
        """
        judged = isinstance(author, str) and bool(author.strip())
        dropped: list[tuple[str, str, str]] = []
        for source, credit in credits:
            name, role = credit["name"], credit.get("role")
            if any(c.get("role") == role and _same_person(c["name"], name) for c in held):
                continue
            why = (
                _why_not_vouched(name, source, credits, author) if judged and source not in SOURCES_WITH_ROLES else None
            )
            if why is not None:
                # Counted once per person and source: Open Library repeats names.
                if not any(other == source and _same_person(listed, name) for other, listed, _why in dropped):
                    dropped.append((source, name, why))
                continue
            held.append(credit)
        if dropped:
            # Catalog data only: the title asked for and the names a source listed.
            logger.warning(
                "%r: %d name(s) from a source without roles left out of the credits: %s (GH #399)",
                title,
                len(dropped),
                "; ".join(f"{name!r} ({source}: {why})" for source, name, why in dropped),
            )

    @staticmethod
    def _merge_narrators(merged_data: dict, names: object, source: str) -> None:
        """Catalog narrators win (scouts/narrators.py): a catalog source's names replace a
        model's, a model's are taken only while no catalog source has supplied any, and
        sources of the same kind are merged one per person. Placeholders never count."""
        new = narrators.usable_narrators(names)
        if not new:
            return
        held = merged_data["narrator_source"]
        if held == narrators.CATALOG and source != narrators.CATALOG:
            return
        if source == narrators.CATALOG and held != narrators.CATALOG:
            merged_data["narrator_names"] = []
        merged_data["narrator_names"] = narrators.usable_narrators(merged_data["narrator_names"] + new)
        merged_data["narrator_source"] = narrators.CATALOG if source == narrators.CATALOG else narrators.MODEL

    def collect(
        self,
        title: str,
        author: str,
        format: str = "Paperback",
        *,
        catalog: bool | None = None,
        must_answer: Collection[str] = (),
        bounce: bool = True,
        at_once: bool = False,
        **kwargs,
    ) -> list[tuple[BaseScout, dict]]:
        """Ask the registered scouts and return each one's answer, unjudged and unmerged.

        Args:
            title: The title asked for.
            author: The author asked for.
            format: The format asked for. An audiobook-only scout is not asked for another.
            catalog: True: only the catalog sources (`catalog_record`). False: only the
                others (the model scouts). None: every scout.
            must_answer: Names (`source_name`) of sources the caller cannot do without
                (GH #304). Empty, the default: every failure is reported and left out.
            bounce: When another source contradicts Hardcover's record (`corroborate`), ask
                Hardcover again for the book holding that source's ISBN. False: only drop
                the contradicted record (the edition sweep's paced arithmetic counts no
                such request).
            at_once: Ask every scout at the same time, each in a thread of its own, and wait
                for them as long as the caller's time limit allows (`core.background.within`).
                A scout that has not answered by then is left out, as one that failed is.
                Only the chat's look-up asks so (GH #347). The answers come in priority order
                all the same, and `corroborate` runs after all of them, as without it.
            **kwargs: Passed to each scout's `search` (`isbn`, `edition_only`).

        Returns:
            (scout, answer) in priority order, for every scout that answered with something.
            A scout that failed is reported and left out, as one that found nothing is.
            Hardcover's record is replaced or left out when another source contradicts it
            (`corroborate`).

        Raises:
            RequiredSourceUnavailableError: A source named in `must_answer` did not answer
                (its `search` raised `SourceUnavailableError`). The asking ends there: no
                scout after it in priority order is asked. A named source that has no
                record, or whose scout failed in any other way, does not raise.
            ValueError: `at_once` with `must_answer`. Stopping at the first required
                source that did not answer needs the scouts asked one after the other.
        """
        if at_once and must_answer:
            raise ValueError("at_once cannot keep must_answer: the scouts after a missing one would already be asked")
        asked = [
            scout
            for scout, _ in self.scouts
            if (catalog is None or scout.catalog_record is catalog)
            # An audiobook-only scout is asked for an audiobook alone.
            and not (isinstance(scout, DirectKnowledgeScout) and "audiobook" not in format.lower())
        ]
        if at_once:
            found = self._ask_at_once(asked, title, author, format, **kwargs)
            return self.corroborate(found, title=title, author=author, format=format, bounce=bounce, **kwargs)
        found: list[tuple[BaseScout, dict]] = []
        for scout in asked:
            try:
                res = scout.search(title, author, format=format, **kwargs)
            except Exception as e:  # noqa: BLE001 - one scout's failure must not discard the others' data
                if isinstance(e, SourceUnavailableError) and scout.source_name in must_answer:
                    raise RequiredSourceUnavailableError(scout.source_name) from e
                print(f"Warning: {scout.source_name} scout failed: {e}")
                continue
            if res and res.get("lookup_incomplete") is True and scout.source_name in must_answer:
                # The scout kept a partial answer (GH #230: its second search got no answer).
                raise RequiredSourceUnavailableError(scout.source_name)
            if res:
                found.append((scout, res))
        return self.corroborate(
            found, title=title, author=author, format=format, must_answer=must_answer, bounce=bounce, **kwargs
        )

    @staticmethod
    def _ask_at_once(
        asked: list[BaseScout], title: str, author: str, format: str, **kwargs
    ) -> list[tuple[BaseScout, dict]]:
        """`collect`'s answers with every scout asked at the same time, in priority order (GH #347).

        Each scout runs in a thread of its own that carries a copy of the caller's context
        (`core.background.start`): the time limit and the turn that the requests look at, and
        the count of Hardcover's requests. A scout still asking when the time is up is left
        behind: its answer is never read, and its next request is not sent (`_make_request`,
        `_check_time`). A source that does not answer cannot be stopped, only left.
        """
        limit = background.time_left_here()
        if limit is not None and limit.is_up():
            return []
        asking = [
            (
                scout,
                background.start(
                    lambda scout=scout: scout.search(title, author, format=format, **kwargs),
                    f"source-{scout.source_name}",
                ),
            )
            for scout in asked
        ]
        if limit is None:
            wait_for_all([answer for _, answer in asking])
        else:
            limit.wait(*(answer for _, answer in asking))
        found: list[tuple[BaseScout, dict]] = []
        for scout, answer in asking:
            if not answer.done():
                print(f"Warning: {scout.source_name} scout did not answer in time; left behind")
                continue
            if (error := answer.exception()) is not None:
                print(f"Warning: {scout.source_name} scout failed: {error}")
                continue
            if res := answer.result():
                found.append((scout, res))
        return found

    def corroborate(
        self,
        found: list[tuple[BaseScout, dict]],
        *,
        title: str,
        author: str,
        format: str = "Paperback",
        must_answer: Collection[str] = (),
        bounce: bool = True,
        **kwargs,
    ) -> list[tuple[BaseScout, dict]]:
        """Check Hardcover's record against the other catalog sources' (GH #230).

        Another source's record that the guard accepts and that lists the author contradicts
        Hardcover's record by `record_guard.contradiction` (an adaptation: a comics genre on
        Hardcover's side only and a contributor only Hardcover lists; never when the two share
        an ISBN). Then, with `bounce`, Hardcover is asked for the book that holds the other
        record's ISBN (`HardcoverScout.lookup_by_isbn`: a search and the book request, each
        sent once with the light timeout). That record holds the other source's edition, so it
        is corroborated by that ISBN: it replaces the contradicted one when the guard accepts
        it and it lists the author, whatever edition it then picks for the format. Otherwise
        Hardcover's record is kept when it names the asked title by its own title (a graphic
        novel the reader asked for), and left out when it matched only by an alternative title
        or a subtitle (the adaptation's shape).

        Costs nothing unless a contradiction is found. When no other source answered, or
        none has genres (Open Library gives none), Hardcover's record stands unchecked.

        Raises:
            RequiredSourceUnavailableError: Hardcover is in `must_answer` and did not answer
                the second lookup.
        """
        at = next((index for index, (scout, _) in enumerate(found) if isinstance(scout, HardcoverScout)), None)
        if at is None:
            return found
        scout, record = found[at]
        if judge_record(record, title=title, author=author) is not None:
            return found  # `merge` discards it anyway
        others = [
            res
            for other, res in found
            if other is not scout
            and other.catalog_record
            and judge_record(res, title=title, author=author) is None
            and author_listed(author, contributor_names(res)) is True
        ]
        reasons = [why for res in others if (why := contradiction(record, res, title=title))]
        if not reasons:
            return found
        logger.warning(
            "%s record %r contradicted by another source for %r by %r: %s (GH #230)",
            scout.source_name,
            record.get("title"),
            title,
            author,
            reasons[0],
        )
        isbn = next((value for res in others if (value := english_isbn(res.get("isbn_13")))), None)
        if bounce and isbn:
            try:
                again = scout.lookup_by_isbn(isbn, title, author=author, format=format, **kwargs)
            except SourceUnavailableError as error:
                if scout.source_name in must_answer:
                    raise RequiredSourceUnavailableError(scout.source_name) from error
                print(f"Warning: {scout.source_name} lookup by ISBN failed: {error}")
                again = {}
            # Found through the other source's ISBN, the record holds that source's edition: it
            # shares the ISBN, which says one book. It is not compared again on the evidence it
            # was found by (the edition then picked by format may carry another ISBN).
            if (
                again
                and judge_record(again, title=title, author=author) is None
                and author_listed(author, contributor_names(again)) is True
            ):
                logger.warning(
                    "%s: took %r, the book holding ISBN %s, in its place (GH #230)",
                    scout.source_name,
                    again.get("title"),
                    isbn,
                )
                return [*found[:at], (scout, again), *found[at + 1 :]]
        # Not corroborated. A record that names the asked title by its own title (a real graphic
        # novel the reader asked for) is kept; one that matched only by an alternative title or
        # a subtitle (the adaptation's shape) is left out.
        if title_tier(record_title(record.get("title"), record.get("subtitle")), title)[0] == DIRECT:
            logger.warning("%s record kept: it is the title asked for by its own title (GH #230)", scout.source_name)
            return found
        logger.warning("%s record left out: no record of the book that another source stands behind", scout.source_name)
        return [*found[:at], *found[at + 1 :]]

    def supporting(self, found: list[tuple[BaseScout, dict]], *, title: str, author: str) -> list[tuple[int, str]]:
        """The catalog sources that stand behind `author` as an author of `title` (GH #304).

        A source counts when its record is accepted as the book (`judge_record`) AND lists
        `author` among its contributors. The second part matters: the guard accepts a record
        that lists no contributors under any author, which says nothing about a credit.

        Args:
            found: What `collect` returned when asked under `author`.
            title: The title asked for.
            author: The Author credit asked under.

        Returns:
            (place in this manager's priority order, source name), best first, each source
            name once.
        """
        places = {id(scout): place for place, (scout, _) in enumerate(self.scouts)}
        support: dict[str, int] = {}
        for scout, res in found:
            if not scout.catalog_record or judge_record(res, title=title, author=author) is not None:
                continue
            if author_listed(author, contributor_names(res)) is not True:
                continue
            place = places.get(id(scout), len(places))
            support[scout.source_name] = min(place, support.get(scout.source_name, place))
        return sorted((place, name) for name, place in support.items())

    def enrich(self, title: str, author: str, format: str = "Paperback", **kwargs) -> dict:
        """Aggregates metadata from all registered scouts. `**kwargs` go to `collect`:
        `must_answer` is its own, the rest reach each scout's `search`."""
        found = self.collect(title, author, format, **kwargs)
        return self.merge(found, title=title, author=author, format=format)

    def merge(self, found: list[tuple[BaseScout, dict]], *, title: str, author: str, format: str = "Paperback") -> dict:
        """Judge and merge the scouts' answers into one row.

        Args:
            found: (scout, answer) pairs from `collect`, from one call or several (the
                completion pass asks the catalog sources and the model scouts apart, GH #304).
                Merged in this manager's priority order whatever order they arrive in.
            title: The title asked for.
            author: The author asked for.
            format: The format asked for.

        Returns:
            The merged row, or {} when no answer was merged (GH #98). Its contributors start
            with `author` as an Author; the sources' credits follow (`_merge_contributors`).
        """
        places = {id(scout): place for place, (scout, _) in enumerate(self.scouts)}
        found = sorted(found, key=lambda pair: places.get(id(pair[0]), len(places)))
        merged_data = {
            "title": title,
            "contributors": [{"name": author, "role": "Author"}],
            "genres": set(),
            "moods": set(),
            "source_priority": [],
            "narrator_names": [],
            # narrators.CATALOG or narrators.MODEL once a source supplied narrators: persist adds
            # a model's narrators only to an edition that has none.
            "narrator_source": None,
            "enriched_tropes": [],
        }
        isbn_candidates: list[tuple[str, str]] = []
        # (source name, contributor) of every merged record, in priority order.
        credits: list[tuple[str, dict]] = []

        for scout, res in found:
            refusal = judge_record(res, title=title, author=author)
            agrees = refusal is None
            if scout.catalog_record and not agrees:
                # Nothing of another book's record may reach the work: not its ISBN, and not
                # its pages, description, genres or contributors either.
                logger.warning(
                    "%s record discarded (%s): it is %r by %r, the book asked for is %r by %r (GH #145)",
                    scout.source_name,
                    refusal,
                    record_title(res.get("title"), res.get("subtitle")),
                    contributor_names(res),
                    title,
                    author,
                )
                continue

            merged_data["source_priority"].append(scout.source_name)

            # GH #300. The series data of the first accepted record that has any; a refused
            # record never gets here. `series_links` is Hardcover's (a list, possibly empty;
            # None means it was not heard on series and is left out). Open Library's series
            # and work key are kept as its second opinion (series/compare.py).
            if "series_links" not in merged_data and isinstance(res.get("series_links"), list):
                merged_data["series_links"] = res["series_links"]
            if "open_library_series" not in merged_data and isinstance(res.get("open_library_series"), dict):
                merged_data["open_library_series"] = res["open_library_series"]
            if "open_library_key" not in merged_data and isinstance(res.get("open_library_key"), str):
                merged_data["open_library_key"] = res["open_library_key"]

            # Prioritized Merge Logic:
            # Only update fields if they are currently empty (None, "", 0, or default title)
            # Since we iterate in priority order, the first valid value found stays.

            # An ISBN identifies one book, so even a record that is not judged as a whole
            # (catalog_record False) supplies one only when it is the book asked for.
            # english_isbn: the backstop for every source and medium (record_guard). Which
            # candidate is stored is the cross-check's decision, after the loop.
            if agrees and (isbn := english_isbn(res.get("isbn_13"))):
                # The record was accepted as this book, so its own titles are names of it too.
                aliases = [record_title(res.get("title"), res.get("subtitle"))]
                if isinstance(res.get("alternative_titles"), list):
                    aliases.extend(res["alternative_titles"])
                isbn_candidates.append((isbn, scout.source_name, [a for a in aliases if isinstance(a, str)]))

            if merged_data["title"] == title and (t := res.get("title")):
                merged_data["title"] = t

            # Additive fields (Sets)
            merged_data["genres"].update(res.get("genres", []))
            merged_data["moods"].update(res.get("moods", []))

            # Merge Tropes (LLMTropeScout specific)
            if new_tropes := res.get("tropes"):
                merged_data["enriched_tropes"].extend(new_tropes)

            # Contributors are merged after the loop: whether a name from a source without
            # roles is kept depends on what the other sources list (GH #399).
            for new_c in res.get("contributors") or []:
                name = new_c.get("name") if isinstance(new_c, dict) else None
                if isinstance(name, str) and name.strip():
                    credits.append((scout.source_name, new_c))

            self._merge_narrators(
                merged_data, res.get("narrator_names"), getattr(scout, "narrator_source", narrators.MODEL)
            )

            # Single-value fields loop
            for key in [
                "page_count",
                "description",
                "average_rating",
                "thumbnail",
                "audio_minutes",
            ]:
                if val := res.get(key):
                    merged_data[key] = merged_data.get(key) or val

            # GH #241: an impossible date is refused here, where its source is known, so it
            # is neither stored nor keeps a later source's date out. Kept as ISO text, the
            # shape this key has always had.
            if not merged_data.get("publication_date") and (
                published := plausible_edition_date(res.get("publication_date"), source=scout.source_name, title=title)
            ):
                merged_data["publication_date"] = published.isoformat()

            # Special handling for publication year
            if not merged_data.get("original_publication_year"):
                orig_date = res.get("original_publication_date") or res.get("published_date")
                year = plausible_publication_year(scout._extract_year(orig_date), source=scout.source_name, title=title)
                if year:
                    merged_data["original_publication_year"] = year

        self._merge_contributors(merged_data["contributors"], credits, title=title, author=author)

        # Final clean up
        merged_data["genres"] = list(merged_data["genres"])
        merged_data["moods"] = list(merged_data["moods"])

        # GH #98: merged_data is seeded from raw caller input, so it is ALWAYS truthy even
        # when every scout failed or returned nothing. If no scout contributed, return {} so
        # callers' not-found paths (books.py 404, import outcome, _run_scouts -> None) work.
        if not merged_data["source_priority"]:
            return {}

        if isbn_candidates:
            verifiers = [
                scout for scout, _ in self.scouts if isinstance(getattr(scout, "isbn_lookup_order", None), int)
            ]
            decision = cross_check(isbn_candidates, verifiers, title=title, author=author, fmt=format)
            if decision.isbn:
                merged_data["isbn_13"] = decision.isbn

        return merged_data
