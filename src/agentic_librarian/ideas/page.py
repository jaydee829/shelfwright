"""A link a reader pasted: whether it may be read, and the books the page lists (slice 1 of GH #56, ADR-137).

The design of 30 Dec 2026 (owner: "all six as recommended"): the model provider reads the page with its own page
reader, and **our server never opens it**. So nothing here resolves a name, connects anywhere or follows a redirect:
private addresses, redirects and page sizes are the provider's job (both refuse private addresses). What is ours:

- **`check_link`**, the refusals of the design's section 3, from the address alone: a scheme other than http or https,
  a user name or password, an IP address in any spelling, a port other than the scheme's default, more than 2,048
  characters, a site on the fixed list (`REFUSED_SITES`), and a link that is not word for word in one of the reader's
  own messages, so that neither the page, nor the model, nor the Librarian's own text chooses what is read. Beyond
  the design's words, and for the same reason: a name that can never be a public site (`localhost`, `.internal`, a
  single label), an address that parsers could read two ways (a backslash, a control character, a `%` in the host),
  and a PDF (out of scope "for now", told by its path alone).
- **`read_page`**, one helper call (`agents/helpers.py`, rule 7) that has the page reader and nothing else, and answers
  in a fixed format: up to 30 entries, each a title, an author and the page's one sentence about the book (owner's
  answer 1). The answer is kept only when the provider reports that it read exactly that link. Each field is then put
  on one line, stripped of control characters and of every web address, and cut short.

Text from the page is untrusted data, never an instruction. Here it is data in a format and nothing else; slice 3
must keep it so: a page's entries reach the Critic and the Librarian only as quoted fields of a tool's answer, never
in an instruction, and an address is never taken from them. A hostile page can still choose which books it names,
and put persuasive words in a sentence; the design's section 3 says what it cannot do.

Not wired: no tool, switch or entry point uses this yet (slice 3). `scripts/read_link.py` runs it for an operator.
"""

from __future__ import annotations

import ipaddress
import re
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run, ask
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.chat.thread_note import clean_field
from agentic_librarian.core.search_log import log_page_read
from agentic_librarian.core.tiers import grounding_model_name

HELPER = "PageReader"
PROMPT = "page_reader"
# For each provider, its model with a page reader. Gemini's is the grounding model, so a read counts as one of the
# reader's grounded calls (core/budgets.py), as the design's section 6 says.
MODELS: dict[str, Callable[[], str]] = {"gemini": grounding_model_name}

MAX_LINK_CHARS = 2048
MAX_ENTRIES = 30
MAX_ABOUT_CHARS = 200
MAX_NAME_CHARS = 200
READ_SECONDS = 15.0  # the design's section 4: reading 15 s, look-ups 15, the Critic 7

# The fixed list of the design's question 5 (owner, 30 Dec 2026): shops, social networks, video sites, Goodreads and
# StoryGraph. A host is refused when it is one of these or a subdomain of one. Each name is a site's own registrable
# domain, its own short-link domains included (a short link of a listed site is that site). Not checked: any site's
# terms; a site whose terms forbid automated reading is added here when the owner names it.
REFUSED_SITES: frozenset[str] = frozenset(
    {
        # Goodreads and StoryGraph: shelves are out of scope (decision 4 of 15 Dec); CSV import serves them.
        "goodreads.com",
        "thestorygraph.com",
        # Shops.
        "amazon.com",
        "amazon.co.uk",
        "amazon.ca",
        "amazon.com.au",
        "amazon.de",
        "amazon.fr",
        "amazon.es",
        "amazon.it",
        "amazon.in",
        "amazon.co.jp",
        "amzn.to",
        "amzn.eu",
        "a.co",
        "audible.com",
        "audible.co.uk",
        "barnesandnoble.com",
        "bookshop.org",
        "books.apple.com",
        "play.google.com",
        "kobo.com",
        "waterstones.com",
        "abebooks.com",
        "thriftbooks.com",
        "booksamillion.com",
        "powells.com",
        "ebay.com",
        "walmart.com",
        "target.com",
        "etsy.com",
        # Social networks.
        "facebook.com",
        "fb.com",
        "fb.me",
        "instagram.com",
        "x.com",
        "twitter.com",
        "t.co",
        "threads.net",
        "threads.com",
        "tiktok.com",
        "reddit.com",
        "redd.it",
        "linkedin.com",
        "pinterest.com",
        "pin.it",
        "tumblr.com",
        "bsky.app",
        "snapchat.com",
        "discord.com",
        "discord.gg",
        # Video sites.
        "youtube.com",
        "youtu.be",
        "vimeo.com",
        "twitch.tv",
        "dailymotion.com",
    }
)

# Names that are never a public site: RFC 6761's special-use names, mDNS, and the cloud's internal zone (where the
# metadata server lives, `metadata.google.internal`).
_NOT_PUBLIC_SUFFIXES = ("localhost", "local", "internal", "arpa", "invalid", "test", "onion")

Refusal = Literal[
    "too_long",
    "malformed",
    "not_web",
    "credentials",
    "ip_address",
    "not_public",
    "port",
    "pdf",
    "refused_site",
    "not_pasted",
]

_WEB_SCHEMES = {"http": "80", "https": "443"}
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# WHATWG's "ends in a number": a host whose last label is a number (decimal, octal or 0x hex) is read as an IPv4
# address in one of its many spellings (2130706433, 0x7f.1, 0177.0.0.1, 127.1).
_NUMBER_LABEL = re.compile(r"^(?:[0-9]+|0x[0-9a-f]*)$")
# A link in a reader's message: up to whitespace or a character that cannot be in an address typed in prose.
_LINK_IN_TEXT = re.compile(r"https?://[^\s<>\"`]+", re.IGNORECASE)
_PROSE_TAIL = ".,;:!?'\"…”’>"
_CLOSERS = {")": "(", "]": "["}


@dataclass(frozen=True)
class LinkCheck:
    """What `check_link` decided.

    Attributes:
        url: The link as it will be sent: the reader's own text, without the prose punctuation after it. Empty when
            refused. Out of `repr`: the address may be private to the reader.
        domain: The host in lower-case ASCII (punycode), for the log; empty when there is none.
        refusal: Why it may not be read; None when it may.
    """

    url: str = field(repr=False)
    domain: str
    refusal: Refusal | None

    @property
    def allowed(self) -> bool:
        """Whether the link may be handed to the provider."""
        return self.refusal is None


def check_link(url: str, reader_texts: Iterable[str]) -> LinkCheck:
    """Whether a link may be handed to the provider to read, by the rules of the design's section 3.

    It looks at the address alone: no name is looked up and nothing is connected to.

    Args:
        url: The link as the model passed it.
        reader_texts: The reader's own messages in this conversation, and nothing the assistant or a page wrote.

    Returns:
        The link to send and its domain, or the rule that refuses it.
    """
    link = trim_link(url.strip())
    domain = ""

    def refused(rule: Refusal) -> LinkCheck:
        return LinkCheck(url="", domain=domain, refusal=rule)

    if len(link) > MAX_LINK_CHARS:
        return refused("too_long")
    if not link or any(_unsafe_character(c) for c in link):
        return refused("malformed")
    try:
        parts = urlsplit(link)
    except ValueError:
        return refused("malformed")
    scheme = parts.scheme.lower()
    if scheme not in _WEB_SCHEMES or not link[len(scheme) :].startswith("://"):
        return refused("not_web")
    if "@" in parts.netloc:
        return refused("credentials")
    host_text, port_text = _host_and_port(parts.netloc)
    if host_text.startswith("["):
        bracketed = host_text.endswith("]") and _is_ip(host_text[1:-1].split("%")[0])
        return refused("ip_address" if bracketed else "malformed")
    host = _ascii_host(host_text)
    if host is None:
        return refused("malformed")
    domain = host
    if _NUMBER_LABEL.match(host.rsplit(".", 1)[-1]) or _is_ip(host):
        return refused("ip_address")
    if "." not in host or host.rsplit(".", 1)[-1] in _NOT_PUBLIC_SUFFIXES:
        return refused("not_public")
    if port_text is not None and port_text not in ("", _WEB_SCHEMES[scheme]):
        return refused("port")
    if parts.path.lower().endswith(".pdf"):
        return refused("pdf")
    if any(host == site or host.endswith("." + site) for site in REFUSED_SITES):
        return refused("refused_site")
    if link not in {found for text in reader_texts for found in links_in(text)}:
        return refused("not_pasted")
    return LinkCheck(url=link, domain=domain, refusal=None)


def links_in(text: str) -> list[str]:
    """The http and https links in a message, each without the prose punctuation after it."""
    return [trim_link(found) for found in _LINK_IN_TEXT.findall(text or "")]


def trim_link(link: str) -> str:
    """A link without the punctuation that ends the sentence around it; a closing bracket it opened stays."""
    while link:
        last = link[-1]
        if last in _PROSE_TAIL or (last in _CLOSERS and link.count(last) > link.count(_CLOSERS[last])):
            link = link[:-1]
        else:
            break
    return link


def _unsafe_character(character: str) -> bool:
    # Whitespace, a control or format character (a bidi override shows an address backwards), or a backslash, which
    # browsers read as a slash and Python does not: each lets two parsers see two different hosts.
    return character.isspace() or character == "\\" or unicodedata.category(character)[0] == "C"


def _host_and_port(netloc: str) -> tuple[str, str | None]:
    """The host and the port text exactly as written (None when there is no colon)."""
    if netloc.startswith("["):
        return netloc, None
    host, colon, port = netloc.rpartition(":")
    return (host, port) if colon else (netloc, None)


def _ascii_host(host: str) -> str | None:
    """The host as DNS would see it (IDNA: case folded, full-width forms mapped, punycode), or None when it is not a
    well-formed name of letters, digits and hyphens."""
    if not host or "%" in host:
        return None
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return None
    if ascii_host.endswith("."):
        ascii_host = ascii_host[:-1]
    labels = ascii_host.split(".")
    if not ascii_host or not all(_LABEL.match(label) for label in labels):
        return None
    return ascii_host


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# --- the reading -----------------------------------------------------------------------------------------------


class PageBook(BaseModel):
    """One book the page names."""

    title: str = Field(description="The book's title as the page gives it, without its series.")
    author: str = Field(description="Its author as the page gives it. Empty when the page names none.")
    about: str = Field(description="One short sentence of what the page says about this book. Empty when nothing.")


class PageBooks(BaseModel):
    """The books a page names, in its order."""

    books: list[PageBook] = Field(description="Up to 30 books, in the page's order, from the entry asked for.")
    entries_on_page: int = Field(description="How many books the page names in all.")


def request_text(link: LinkCheck, start_at: int) -> str:
    """What the page reader is told. The instruction is the same for every page, so the address is here."""
    return f"THE PAGE: {link.url}\nStart at entry {start_at}."


def read_page(
    link: LinkCheck,
    *,
    seconds: float = READ_SECONDS,
    start_at: int = 1,
    provider: str = "gemini",
    run: Run | None = None,
    model: str | None = None,
) -> HelperAnswer[PageBooks]:
    """Have the provider read a checked link and give back the books the page lists. One model call.

    Args:
        link: From `check_link`. A refused link is never sent.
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


# Anything that names a place on the web: a scheme's address (with or without //), a www. host, or a host with a
# path. A bare host is stripped from the sentence alone (`_BARE_HOST`): in a title, "Night.Shift" is a word.
_REST = r"[^\s<>()\[\]{}\"']"  # an address ends at a bracket or a quote, which the prose around it may own
_ADDRESS = re.compile(
    rf"(?:\b[a-z][a-z0-9+.-]*://{_REST}*|\b(?:mailto|javascript|data|file|tel):{_REST}*|\bwww\.{_REST}+"
    rf"|\b[\w-]+(?:\.[\w-]+)+/{_REST}*)",
    re.IGNORECASE,
)
_BARE_HOST = re.compile(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b(?!\.?[a-z0-9])", re.IGNORECASE)
_EMPTY_BRACKETS = re.compile(r"\(\s*\)")


def _cleaned(read: PageBooks, start_at: int) -> PageBooks:
    books = []
    for book in read.books:
        title = _field(book.title, MAX_NAME_CHARS)
        if title:
            books.append(
                PageBook(
                    title=title,
                    author=_field(book.author, MAX_NAME_CHARS),
                    about=_field(book.about, MAX_ABOUT_CHARS, bare_hosts=True),
                )
            )
        if len(books) == MAX_ENTRIES:
            break
    # The page has at least the entries before the start and those read; a model's count is only a hint.
    return PageBooks(books=books, entries_on_page=max(read.entries_on_page, start_at - 1 + len(books)))


def _field(text: str, limit: int, *, bare_hosts: bool = False) -> str:
    """Page text as one short line: no control or format character, no web address, none of the characters that the
    chat's notes are built of (`clean_field`)."""
    # NFKC first, so that an address spelled in full-width letters ("ｅｖｉｌ．ｃｏｍ/x") is stripped like any other.
    text = unicodedata.normalize("NFKC", text or "")
    kept = "".join(" " if c.isspace() else c for c in text if unicodedata.category(c)[0] != "C" or c.isspace())
    kept = _ADDRESS.sub(" ", kept)
    if bare_hosts:
        kept = _BARE_HOST.sub(" ", kept)
    kept = _EMPTY_BRACKETS.sub(" ", kept)
    return clean_field(kept, limit).strip(" ,;:")
