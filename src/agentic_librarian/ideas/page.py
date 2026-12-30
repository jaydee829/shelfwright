"""A link a reader pasted: the books the page lists, read by the provider (slice 1 of GH #56, ADR-137).

The design of 30 Dec 2026 (owner: "all six as recommended"): the model provider reads the page with its own page
reader, and **our server never opens it**. So nothing here resolves a name, connects anywhere or follows a redirect:
private addresses, redirects and page sizes are the provider's job. What is ours:

- **The link check** (`core/links.py`, re-exported here): the refusals of the design's section 3 from the address
  alone, an address inside the link that leads to a listed site or a private place, and the rule that the reader pasted it word for word.
- **`read_page(url, reader_texts)`** runs that check itself, so no caller can hand over a link it did not pass, and
  makes one helper call (`agents/helpers.py`, rule 7) that has the page reader and nothing else, in a fixed format: up
  to 30 entries, each a title, an author and the page's one sentence about the book (owner's answer 1). The request
  checks the address once more, whoever builds it. The answer is kept only when the provider reports that it read
  exactly that link. Each field is then put on one line, stripped of control characters and of every unambiguous web
  address (a bare name with a dot stays: the chat links nothing), and cut short; the page's own count of its books
  is capped.

Text from the page is untrusted data, never an instruction. Slice 3 must keep it so: the tool calls `read_page` (and
so the check) itself; the entries reach the Critic and the Librarian only as JSON in a tool result or a delimited
data block, never interpolated into an instruction; no address is ever taken from them. A hostile page can still
choose which books it names, and put persuasive words in a sentence; the design's section 3 says what it cannot do.

Not wired: no tool, switch or entry point uses this yet (slice 3). `scripts/read_link.py` runs it for an operator.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Iterable

from pydantic import BaseModel, Field

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run, ask
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.chat.thread_note import clean_field
from agentic_librarian.core.links import (
    MAX_LINK_CHARS,
    REFUSED_SITES,
    SHORTENERS,
    LinkCheck,
    Refusal,
    check_link,
    links_in,
)
from agentic_librarian.core.search_log import log_page_read
from agentic_librarian.core.tiers import grounding_model_name

__all__ = [
    "MAX_LINK_CHARS",
    "REFUSED_SITES",
    "SHORTENERS",
    "LinkCheck",
    "PageBook",
    "PageBooks",
    "Refusal",
    "check_link",
    "links_in",
    "read_page",
]

HELPER = "PageReader"
PROMPT = "page_reader"
# For each provider, its model with a page reader. Gemini's is the grounding model, so a read counts as one of the
# reader's grounded calls (core/budgets.py), as the design's section 6 says.
MODELS: dict[str, Callable[[], str]] = {"gemini": grounding_model_name}

MAX_ENTRIES = 30
MAX_ABOUT_CHARS = 200
MAX_NAME_CHARS = 200
# A page's own count of its books is a hint from text we do not trust: no list a reader pastes is longer than this.
MAX_ENTRIES_ON_PAGE = 10_000
READ_SECONDS = 15.0  # the design's section 4: reading 15 s, look-ups 15, the Critic 7


# --- the reading -----------------------------------------------------------------------------------------------


class PageBook(BaseModel):
    """One book the page names."""

    title: str = Field(description="The book's title as the page gives it, without its series.")
    author: str = Field(description="Its author as the page gives it. Empty when the page names none.")
    about: str = Field(description="One short sentence of what the page says about this book. Empty when nothing.")


class PageBooks(BaseModel):
    """The books a page names, in its order."""

    books: list[PageBook] = Field(description="Up to 30 books, in the page's order, from the entry asked for.")
    entries_on_page: int = Field(description="How many books the page names in all.")  # capped in code, not here


def request_text(link: LinkCheck, start_at: int) -> str:
    """What the page reader is told. The instruction is the same for every page, so the address is here."""
    return f"THE PAGE: {link.url}\nStart at entry {start_at}."


def read_page(
    url: str,
    reader_texts: Iterable[str],
    *,
    seconds: float = READ_SECONDS,
    start_at: int = 1,
    provider: str = "gemini",
    run: Run | None = None,
    model: str | None = None,
) -> HelperAnswer[PageBooks]:
    """Check a link a reader pasted, and have the provider read it and give back the books the page lists.

    The check is made here, so that no caller can hand over a link it did not pass (`core.links.check_link`); the
    request then checks the address once more (`HelperRequest`). One model call, none for a refused link.

    Args:
        url: The link as the model passed it.
        reader_texts: The reader's own messages in this conversation, and nothing the assistant or a page wrote.
        seconds: How long the read may take.
        start_at: The page's entry to begin at, counted from 1: 31 for "show me the rest" after a first read.
        provider: Who reads it: the provider of the conversation.
        run: A provider's function in place of the registered one.
        model: The model, in place of the provider's in `MODELS`.

    Returns:
        At most `MAX_ENTRIES` cleaned entries, or a problem: `unreadable` when the link was refused or the provider
        did not report reading exactly it.
    """
    began = time.monotonic()
    start_at = max(1, int(start_at))
    link = check_link(url, reader_texts)
    if not link.allowed:
        answer: HelperAnswer[PageBooks] = HelperAnswer(problem="unreadable", detail=f"link_refused:{link.refusal}")
    elif not model and provider not in MODELS:
        answer = HelperAnswer(problem="failed", detail=f"no page reader for provider {provider!r}")
    else:
        question = HelperRequest(
            helper=HELPER,
            model=model or MODELS[provider](),
            instructions=CHAT_PROMPTS.load(PROMPT).render(),
            text=request_text(link, start_at),
            answer=PageBooks,
            timeout_seconds=seconds,
            read_url=link.url,
        )
        answer = ask(question, provider=provider, run=run)
        if answer.data is not None:
            answer = HelperAnswer(data=_cleaned(answer.data, start_at))
    books = answer.data.books if answer.data is not None else []
    log_page_read(
        domain=link.domain,
        status="read" if answer.data is not None else answer.detail or str(answer.problem),
        entries=len(books),
        on_page=answer.data.entries_on_page if answer.data is not None else 0,
        start_at=start_at,
        seconds=time.monotonic() - began,
    )
    return answer


# Only what is unambiguously an address is stripped, the same way in every field: a scheme followed by "://" (any
# scheme, "hxxp" too), "www." followed by a host, `mailto:`, `tel:`, `javascript:`, `data:` and `file:` in their own
# shapes, and an e-mail address. A bare name with a dot stays ("The Dot.Com Bubble", "Amazon.com: Get Big Fast",
# "Night.Shift"): no rule tells those from a host, and the chat shows text as text (bold and italics alone; it makes
# no link of anything, `frontend/src/views/ChatView.tsx`). The work is linear: a field is cut first, then split at
# whitespace, and each word is looked at a bounded number of times, with no pattern that can backtrack over it.
_FIELD_CUT = 4  # a field is cut to this many times its limit before any work: what is cut never reaches the reader
_SCHEME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789+.-")
_OWN_SHAPES = re.compile(r"(?:mailto:[^@\s]*@|javascript:\S|data:[a-z]+/|tel:\+?\d|file:/)", re.IGNORECASE)
_EMAIL = re.compile(r"[^@\s]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE)
_WWW_HOST = re.compile(r"www\.[a-z0-9-]", re.IGNORECASE)
_OPENERS = "([{<\"'"
_ENDERS = ")]}>\"'.,;:!?"
_EMPTY_BRACKETS = re.compile(r"\(\s*\)")
# Dots NFKC leaves alone, which a reader still sees as dots in an address.
_OTHER_DOTS = str.maketrans({"\u3002": ".", "\uff61": "."})


def _cleaned(read: PageBooks, start_at: int) -> PageBooks:
    books = []
    for book in read.books:
        title = _field(book.title, MAX_NAME_CHARS)
        if title:
            books.append(
                PageBook(
                    title=title,
                    author=_field(book.author, MAX_NAME_CHARS),
                    about=_field(book.about, MAX_ABOUT_CHARS),
                )
            )
        if len(books) == MAX_ENTRIES:
            break
    # The page has at least the entries before the start and those read; a model's count is only a hint.
    claimed = min(read.entries_on_page, MAX_ENTRIES_ON_PAGE)
    return PageBooks(books=books, entries_on_page=max(claimed, start_at - 1 + len(books)))


def _field(text: str, limit: int) -> str:
    """Page text as one short line: no control or format character, no unambiguous web address, none of the
    characters that the chat's notes are built of (`clean_field`)."""
    # NFKC, so that an address in full-width forms ("ｗｗｗ．ｅｖｉｌ．ｃｏｍ", "https：//") is stripped like any other.
    text = unicodedata.normalize("NFKC", (text or "")[: limit * _FIELD_CUT])[: limit * _FIELD_CUT]
    kept = "".join(" " if c.isspace() else c for c in text if unicodedata.category(c)[0] != "C" or c.isspace())
    kept = " ".join(_without_address(word) for word in kept.translate(_OTHER_DOTS).split())
    kept = _EMPTY_BRACKETS.sub(" ", kept)
    return clean_field(kept, limit).strip(" ,;:")


def _without_address(word: str) -> str:
    """A word with the address in it taken out: from where the address starts to where the word's own closing
    punctuation starts."""
    core_start = len(word) - len(word.lstrip(_OPENERS))
    core_end = len(word.rstrip(_ENDERS))
    if core_end <= core_start:
        return word
    core = word[core_start:core_end]
    start = _address_start(core)
    if start is None:
        return word
    return word[: core_start + start] + word[core_end:]


def _address_start(core: str) -> int | None:
    """Where an address starts in a word without its surrounding punctuation, or None when it holds none."""
    lowered = core.lower()
    scheme_end = lowered.find("://")
    if scheme_end > 0:
        start = scheme_end
        while start > 0 and lowered[start - 1] in _SCHEME_CHARS:
            start -= 1
        if start < scheme_end and lowered[start].isalpha():
            return start
    for found in _WWW_HOST.finditer(lowered):
        if found.start() == 0 or not lowered[found.start() - 1].isalnum():
            return found.start()
    shape = _OWN_SHAPES.match(lowered)
    if shape is not None:
        return 0
    if "@" in lowered and _EMAIL.fullmatch(lowered):
        return 0
    return None
