"""Identify a book on the web when every catalog source missed it (GH #201 part 3, ADR-084).

Two model calls, in this order, because asked to fill a form the grounded model did not
search at all (#201 evidence, 2026-12-11):

1. RESEARCH (grounded): a plain question about the book the reader typed, which may be
   misspelled. Never asks for an ISBN or a page count. Ends with a `VERIFIED: true|false` line.
2. EXTRACT (no search): the research note turned into a small JSON record (title, author,
   year, genres, description). Nothing is added that the note does not say.

What the search did is read from the provider's own grounding record, never from the model's
claims: the queries it ran and the web sources it used. On the Gemini API a source's URI is a
`vertexaisearch.cloud.google.com` redirect and its page `title` is the site's domain
("goodreads.com", per the API docs' example); `GroundingChunkWeb.domain` is documented as not
supported there. `grounded_llm.GroundedAnswer` keeps only the redirect URIs, so the research
call is this module's own Gemini call (generateContent), reusing grounded_llm's helpers (usage
metering included). The extraction goes through the grounded provider with an enforced
schema (GH #193).

The decision rules live here and are pure: `identification` (may the corrected names be used to
retry the catalog sources?) and `verification` (may a book be created from the web record
alone?). See ADR-084 for the bar and why each part of it is structural.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Protocol
from urllib.parse import urlparse

from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.scouts.record_guard import author_listed, is_derivative, search_title, title_tier

logger = logging.getLogger(__name__)

RECORD_PRESENT = "present"
# A corrected name must be this close to the typed one (folded, SequenceMatcher ratio) unless
# the guard's own title or author rule already matches them: a spelling fix, not another book.
MIN_NAME_SIMILARITY = 0.75
MIN_DISTINCT_DOMAINS = 2
MAX_GENRES = 5
MAX_DESCRIPTION_CHARS = 2000

# Sites whose listing of a title means "this is a book": retailers, library catalogues and
# union catalogues, reader databases, the large publishers. Matched on the registered domain
# or any subdomain. A forum, a blog or a social post is not on it. Small on purpose; an indie
# book's own publisher or author site counts toward the two domains but not as this source.
BOOK_DOMAINS = frozenset(
    {
        # retailers
        "amazon.com",
        "amazon.co.uk",
        "amazon.ca",
        "amazon.com.au",
        "barnesandnoble.com",
        "bookshop.org",
        "books.apple.com",
        "play.google.com",
        "books.google.com",
        "kobo.com",
        "audible.com",
        "audible.co.uk",
        "waterstones.com",
        "indigo.ca",
        "booksamillion.com",
        "powells.com",
        "thriftbooks.com",
        "abebooks.com",
        "smashwords.com",
        "everand.com",
        "scribd.com",
        "hoopladigital.com",
        "overdrive.com",
        "libbyapp.com",
        # library and union catalogues
        "worldcat.org",
        "openlibrary.org",
        "archive.org",
        "loc.gov",
        "catalog.loc.gov",
        "bl.uk",
        "isbndb.com",
        # reader databases and review sites
        "goodreads.com",
        "thestorygraph.com",
        "app.thestorygraph.com",
        "librarything.com",
        "hardcover.app",
        "kirkusreviews.com",
        "publishersweekly.com",
        "bookbub.com",
        "fantasticfiction.com",
        "isfdb.org",
        # publishers
        "penguinrandomhouse.com",
        "harpercollins.com",
        "us.macmillan.com",
        "macmillan.com",
        "simonandschuster.com",
        "hachettebookgroup.com",
        "tor.com",
        "torpublishinggroup.com",
        "orbitbooks.net",
        "bloomsbury.com",
        "panmacmillan.com",
        "scholastic.com",
        "podiumentertainment.com",
        "wiley.com",
        "oup.com",
        "cambridge.org",
    }
)

_HOSTNAME = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_REDIRECT_HOST = "vertexaisearch.cloud.google.com"
_VERIFIED = re.compile(r"^\s*\**\s*VERIFIED\s*\**\s*:\s*\**\s*(true|false)\b", re.IGNORECASE | re.MULTILINE)


# --- what the provider reports ------------------------------------------------------------------------


@dataclass(frozen=True)
class WebSource:
    """One grounding source: the URI the provider gave and the site's domain (derived, see
    `source_domain`), plus the page `title` and `domain` exactly as the provider returned them,
    for the operator's trial (scripts/web_fallback_trial.py)."""

    uri: str | None
    domain: str | None
    title: str | None = None
    sdk_domain: str | None = None


@dataclass(frozen=True)
class WebEvidence:
    """A grounded answer and the provider's record of the search behind it.

    Attributes:
        text: The model's research note.
        queries: The searches the provider says it ran.
        sources: The web sources it says the answer is grounded on.
        record: "present", "empty", "absent" (Gemini's grounding metadata), or None when
            the provider cannot report.
    """

    text: str
    queries: tuple[str, ...] = ()
    sources: tuple[WebSource, ...] = ()
    record: str | None = None


class WebSearcher(Protocol):
    def search(self, prompt: str) -> WebEvidence:
        """One grounded call."""
        ...

    def extract(self, prompt: str) -> str:
        """One call without search."""
        ...


def source_domain(uri: object, title: object, domain: object = None) -> str | None:
    """The site a grounding source came from: the provider's `domain` when it gives one, else
    a page `title` that is a hostname (Gemini API), else the URI's host unless it is the
    provider's redirect."""
    for candidate in (domain, title):
        if isinstance(candidate, str):
            host = candidate.strip().lower().removeprefix("www.")
            if _HOSTNAME.match(host):
                return host
    if isinstance(uri, str):
        host = (urlparse(uri).hostname or "").lower().removeprefix("www.")
        if host and host != _REDIRECT_HOST and _HOSTNAME.match(host):
            return host
    return None


_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "ac", "gov", "edu"})


def site_of(host: str) -> str:
    """The site a host belongs to, so "en.goodreads.com" and "goodreads.com" count once: its
    last two labels, or three under a country's second level ("amazon.co.uk")."""
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def is_book_domain(domain: str | None) -> bool:
    if not domain:
        return False
    return any(domain == known or domain.endswith("." + known) for known in BOOK_DOMAINS)


# --- the two prompts --------------------------------------------------------------------------------


def research_prompt(title: str, author: str) -> str:
    """The grounded question. A plain factual question, not a form; no ISBN, no page count."""
    return (
        "A reader wants to add a book to their reading list. They typed:\n"
        f'Title: "{title}"\n'
        f'Author: "{author}"\n'
        "The title or the author's name may be misspelled, abbreviated or incomplete.\n\n"
        "Search the web for this book and answer in plain sentences:\n"
        "- Is it a published book (not an article, film, game, podcast or fan work)?\n"
        "- What is its exact title as published, and its author's name as published?\n"
        "- When was it first published, what genres is it, and what is it about, briefly?\n"
        "- What kinds of sites list it (publisher, bookshop, library catalogue, reader sites)?\n"
        "If you cannot find a published book that matches, say so plainly; do not guess.\n\n"
        "End your answer with exactly one line: VERIFIED: true if the search results show a "
        "published book with this title and author, otherwise VERIFIED: false."
    )


def retry_prompt(title: str, author: str) -> str:
    """The research question again, naming the exact search to run: for a second try when the
    provider recorded no search the first time (live trial 2026-12-13: asked about an invented
    book, the model answered from memory with no search at all; a real obscure book would be
    lost the same way)."""
    return (
        research_prompt(title, author) + "\n\nIMPORTANT: do not answer from memory. Before answering, run this exact "
        f'web search: "{title}" {author} book\nThen answer from what that search finds.'
    )


def extraction_prompt(note: str) -> str:
    """The extraction, without search: only what the research note says."""
    return (
        "Below is a research note about a book. Return ONLY a JSON object with these keys:\n"
        '"found": true if the note identifies one published book, else false;\n'
        '"title": its exact title as published ("" if not found);\n'
        '"author": its author as published ("" if not found);\n'
        '"first_published_year": a four-digit integer, or null;\n'
        f'"genres": a list of at most {MAX_GENRES} short genre names;\n'
        '"description": one paragraph about the book taken from the note, or "".\n'
        "Use only what the note says. Do not add facts, an ISBN or a page count.\n\n"
        f"NOTE:\n<<<\n{note}\n>>>"
    )


# --- reading the answers ------------------------------------------------------------------------------


@dataclass(frozen=True)
class WebRecord:
    """What the extraction says the research found."""

    found: bool
    title: str = ""
    author: str = ""
    year: int | None = None
    genres: tuple[str, ...] = ()
    description: str = ""


def parse_record(text: str) -> WebRecord:
    """The extraction's JSON as a record; an unreadable answer is "not found"."""
    try:
        data = json.loads(json_payload(text or ""))
    except (json.JSONDecodeError, ValueError, TypeError):
        return WebRecord(found=False)
    if not isinstance(data, dict):
        return WebRecord(found=False)

    def text_of(key: str, limit: int = 300) -> str:
        value = data.get(key)
        return " ".join(value.split())[:limit] if isinstance(value, str) else ""

    year = data.get("first_published_year")
    year = year if isinstance(year, int) and not isinstance(year, bool) and 1000 <= year <= 2100 else None
    genres = tuple(
        " ".join(g.split())[:60] for g in (data.get("genres") or [])[:MAX_GENRES] if isinstance(g, str) and g.strip()
    )
    description = data.get("description")
    description = description.strip()[:MAX_DESCRIPTION_CHARS] if isinstance(description, str) else ""
    return WebRecord(
        found=data.get("found") is True,
        title=text_of("title"),
        author=text_of("author", 200),
        year=year,
        genres=genres if isinstance(data.get("genres"), list) else (),
        description=description,
    )


def stated_verified(note: str) -> bool:
    """The research note's own last `VERIFIED:` line says true."""
    found = _VERIFIED.findall(note or "")
    return bool(found) and found[-1].lower() == "true"


# --- the decisions ------------------------------------------------------------------------------------


def _fold(text: str) -> str:
    from agentic_librarian.pitches.title_match import fold_title

    return fold_title(text)


def _similar(a: str, b: str) -> bool:
    fa, fb = _fold(a), _fold(b)
    return bool(fa and fb) and SequenceMatcher(None, fa, fb).ratio() >= MIN_NAME_SIMILARITY


_NUMBER_WORDS = {
    word: str(value)
    for value, word in enumerate(
        ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
    )
}


def _volume_numbers(title: str) -> frozenset[str]:
    """The numbers a title holds, spelled-out ones up to twelve included ("Book Four" = 4)."""
    words = _fold(title).split()
    return frozenset(_NUMBER_WORDS.get(word, word) for word in words if word.isdigit() or word in _NUMBER_WORDS)


def plausible_correction(typed_title: str, typed_author: str, title: str, author: str) -> list[str]:
    """Why the found names are NOT a correction of the typed ones ([] when they are).

    A spelling fix keeps the book: the titles match by the guard's rule or are close, and so do
    the authors. "The Wumple" for "The Hobbit" is another book, not a fix. So is another volume:
    when the typed title holds numbers, the found title must hold the same ones ("Dungeon
    Crawler Carl Book 4" is never "... Book 3", "Beware of Chicken 2" never "Beware of
    Chicken"), checked before the similarity, which would call them close (Codex review)."""
    reasons = []
    typed_numbers = _volume_numbers(search_title(typed_title))
    if typed_numbers and typed_numbers != _volume_numbers(search_title(title)):
        reasons.append("the found title is another volume (its numbers differ from the typed title's)")
    title_ok = title_tier(title, typed_title)[0] != 0 or title_tier(title, search_title(typed_title))[0] != 0
    if not (title_ok or _similar(search_title(typed_title), title)):
        reasons.append("the found title is not a spelling of the typed one")
    if not (author_listed(typed_author, [author]) or _similar(typed_author, author)):
        reasons.append("the found author is not a spelling of the typed one")
    return reasons


@dataclass(frozen=True)
class Identification:
    """The outcome of one web search: whether it identified the book, and whether its record
    is strong enough to create the book from alone."""

    record: WebRecord
    evidence: WebEvidence
    identified: bool
    not_identified_because: tuple[str, ...] = ()
    verified: bool = False
    not_verified_because: tuple[str, ...] = ()
    domains: tuple[str, ...] = field(default_factory=tuple)
    book_domains: tuple[str, ...] = field(default_factory=tuple)
    attempts: int = 1


def judge(typed_title: str, typed_author: str, evidence: WebEvidence, record: WebRecord) -> Identification:
    """Apply both bars to one search's evidence and extracted record.

    IDENTIFIED (the corrected names may be used to retry the catalog sources): the provider
    records a search; the extraction found one book with a title and an author; it is not a
    derivative; the names are a plausible correction of the typed ones.

    VERIFIED (a book may be created from the web record): identified, and all of
      * a search query contains the typed title (the echo guard: the model looked for what the
        reader typed rather than answering from memory);
      * at least two distinct web domains among the provider's sources;
      * at least one of them is a book-specific source (`BOOK_DOMAINS`);
      * the research note names the found title and the found author;
      * the note's last line says `VERIFIED: true`.
    """
    hosts = [s.domain.lower().removeprefix("www.") for s in evidence.sources if s.domain]
    domains = tuple(dict.fromkeys(site_of(host) for host in hosts))
    book = tuple(dict.fromkeys(site_of(host) for host in hosts if is_book_domain(host)))

    not_identified: list[str] = []
    if evidence.record != RECORD_PRESENT or not evidence.queries:
        not_identified.append("the provider records no search")
    if not record.found or not record.title or not record.author:
        not_identified.append("the research found no book")
    else:
        if is_derivative(record.title, typed_title):
            not_identified.append("what it found is a guide, excerpt or set, not the book")
        not_identified.extend(plausible_correction(typed_title, typed_author, record.title, record.author))
    identified = not not_identified

    not_verified: list[str] = [] if identified else ["not identified"]
    if identified:
        typed = _fold(search_title(typed_title))
        if not any(typed and typed in _fold(query) for query in evidence.queries):
            not_verified.append("no search query contains the typed title")
        if len(domains) < MIN_DISTINCT_DOMAINS:
            not_verified.append(f"{len(domains)} distinct web domain(s), {MIN_DISTINCT_DOMAINS} needed")
        if not book:
            not_verified.append("no book-specific source (retailer, library catalogue, reader site, publisher)")
        note = _fold(evidence.text)
        if _fold(search_title(record.title)) not in note or not _author_named(record.author, evidence.text):
            not_verified.append("the research note does not name the found title and author")
        if not stated_verified(evidence.text):
            not_verified.append("the research note does not end VERIFIED: true")
    return Identification(
        record=record,
        evidence=evidence,
        identified=identified,
        not_identified_because=tuple(not_identified),
        verified=identified and not not_verified,
        not_verified_because=tuple(not_verified),
        domains=domains,
        book_domains=book,
    )


def _author_named(author: str, note: str) -> bool:
    words = _fold(author).split()
    folded = f" {_fold(note)} "
    return bool(words) and (f" {' '.join(words)} " in folded or (len(words) > 1 and f" {words[-1]} " in folded))


def searched(evidence: WebEvidence) -> bool:
    """Whether the provider records that a search ran."""
    return evidence.record == RECORD_PRESENT and bool(evidence.queries)


def identify(
    typed_title: str,
    typed_author: str,
    searcher: WebSearcher,
    retry_allowed: Callable[[], bool] | None = None,
) -> Identification:
    """Research, extract, judge. Raises whatever the searcher raises (the caller records it).

    Args:
        typed_title: The title the reader typed.
        typed_author: The author the reader typed.
        searcher: The provider.
        retry_allowed: Asked once, only when the provider recorded no search for the first
            question; True permits ONE more grounded call with `retry_prompt` (the caller
            reserves its budget for it). None: no retry.
    """
    evidence = searcher.search(research_prompt(typed_title, typed_author))
    attempts = 1
    if not searched(evidence) and retry_allowed is not None and retry_allowed():
        evidence = searcher.search(retry_prompt(typed_title, typed_author))
        attempts = 2
    record = parse_record(searcher.extract(extraction_prompt(evidence.text))) if evidence.text else WebRecord(False)
    found = replace(judge(typed_title, typed_author, evidence, record), attempts=attempts)
    logger.info(
        "web search for %r by %r: attempts=%d identified=%s verified=%s domains=%s book_domains=%s (%s) (GH #201)",
        typed_title,
        typed_author,
        attempts,
        found.identified,
        found.verified,
        list(found.domains),
        list(found.book_domains),
        "; ".join(found.not_identified_because or found.not_verified_because) or "ok",
    )
    return found


# --- the provider -----------------------------------------------------------------------------------


class GeminiWebSearch:
    """Gemini with the google_search tool, reading each source's domain from the grounding
    record. Meters every call through grounded_llm's usage recorder, so these count against
    the shared grounded budget like every other grounded call.

    The extraction goes through ``grounded_llm.GeminiGroundedLLM.generate_json`` (an enforced
    schema, no search). The search does not: the provider's ``GroundedAnswer`` keeps only the
    source URIs, which on the Gemini API are redirects, and the verification bar needs each
    source's domain, which only the page title carries."""

    caller_extract = "web_identify.extract"

    def __init__(self, api_key: str | None = None, model_name: str | None = None):
        from agentic_librarian.scouts.grounded_llm import GeminiGroundedLLM

        self._llm = GeminiGroundedLLM(api_key, model_name)
        self.model_name = self._llm.model_name
        # One client for both calls: same key, model and HTTP options as the provider's.
        self._client = self._llm._client

    def search(self, prompt: str) -> WebEvidence:
        from agentic_librarian.scouts import grounded_llm

        response = self._client.models.generate_content(
            model=self.model_name, contents=prompt, config={"tools": [{"google_search": {}}]}
        )
        grounded_llm._record_gemini_usage(self.model_name, response, "web_identify.search")
        grounded_llm._log_grounded_search(self.model_name, response, "web_identify.search")
        meta = grounded_llm._grounding_metadata(response)
        queries = tuple(q for q in (getattr(meta, "web_search_queries", None) or []) if isinstance(q, str) and q)
        return WebEvidence(
            text=grounded_llm._extract_text(response) or "",
            queries=queries,
            sources=sources_of(getattr(meta, "grounding_chunks", None) or []),
            record=grounded_llm._grounding_record(response),
        )

    def extract(self, prompt: str) -> str:
        """The research note as ``WebBookRecord`` JSON, or ``""`` when no valid answer came back
        after the provider's one retry (``parse_record`` reads that as "not found").

        Raises:
            SchemaUnsupportedError: The API refused the schema; like any provider error it
                reaches web_fallback, which records the failure.
        """
        from agentic_librarian.scouts.schemas import WebBookRecord

        answer = self._llm.generate_json(prompt, WebBookRecord, grounded=False, caller=self.caller_extract)
        return answer.data.model_dump_json() if answer.data is not None else ""


def sources_of(chunks: Sequence[object]) -> tuple[WebSource, ...]:
    """Grounding chunks (google-genai `GroundingChunk`, `.web.uri/.title/.domain`) as sources."""
    out = []
    for chunk in chunks:
        web = getattr(chunk, "web", None)
        if web is None:
            continue
        uri, title, domain = (getattr(web, name, None) for name in ("uri", "title", "domain"))
        out.append(
            WebSource(
                uri if isinstance(uri, str) else None,
                source_domain(uri, title, domain),
                title=title if isinstance(title, str) else None,
                sdk_domain=domain if isinstance(domain, str) else None,
            )
        )
    return tuple(out)
