"""Whether a link a reader pasted may be handed to a model provider to read (slice 1 of GH #56, ADR-137).

The design of 30 Dec 2026 has the provider read the page; our server never opens it. So these rules look at the
address alone: no name is looked up and nothing is connected to. They are here, below `agents` and `ideas`, because
two places hold them: `ideas.page.read_page` runs `check_link` with the reader's messages, and
`agents.helpers.HelperRequest` runs `address_refusal` on any `read_url`, so that no caller can hand the provider an
address these rules refuse, whatever it builds.

The rules (the design's section 3, then ours for the same reason): a scheme other than http or https; a user name or
password; an IP address in any spelling; a port other than the scheme's default; more than 2,048 characters; a site
on the fixed list; a second address inside the link (Google's page reader may fetch any address in the text it is
given); a name that is never a public site; an address that two parsers could read two ways; a PDF path; and, given
the reader's messages, a link that is not word for word in one of them.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

MAX_LINK_CHARS = 2048

# The fixed list of the design's question 5 (owner, 30 Dec 2026): shops, social networks, video sites, Goodreads and
# StoryGraph. A host is refused when it is one of these or a subdomain of one. Each name is a site's own registrable
# domain, its own short-link domains included (a short link of a listed site is that site). Not checked: any site's
# terms; a site whose terms forbid automated reading is added here when the owner names it.
REFUSED_SITES: frozenset[str] = frozenset(
    {
        # Goodreads and StoryGraph: shelves are out of scope (decision 4 of 15 Dec); CSV import serves them.
        "goodreads.com",
        "thestorygraph.com",
        # Shops. Amazon's storefronts are named one by one: a wildcard on "amazon." would refuse other people's hosts.
        *(
            f"amazon.{tld}"
            for tld in (
                "com", "co.uk", "ca", "com.au", "de", "fr", "es", "it", "in", "co.jp", "com.mx", "com.br", "nl", "se",
                "pl", "sg", "ae", "sa", "com.tr", "com.be", "eg", "cn", "ie", "co.za",
            )
        ),
        "amzn.to",
        "amzn.eu",
        "amzn.com",
        "amzn.asia",
        "a.co",
        *(
            f"audible.{tld}"
            for tld in ("com", "co.uk", "ca", "com.au", "de", "fr", "it", "es", "in", "co.jp", "com.br")
        ),
        "barnesandnoble.com",
        "bn.com",
        "bookshop.org",
        "books.apple.com",
        "itunes.apple.com",
        "apple.co",
        "play.google.com",
        "kobo.com",
        "waterstones.com",
        "abebooks.com",
        "thriftbooks.com",
        "booksamillion.com",
        "powells.com",
        *(
            f"ebay.{tld}"
            for tld in (
                "com", "co.uk", "de", "ca", "com.au", "fr", "it", "es", "at", "ch", "ie", "nl", "be", "pl", "ph",
                "com.sg", "com.my", "com.hk",
            )
        ),
        "walmart.com",
        "walmart.ca",
        "walmart.com.mx",
        "target.com",
        "etsy.com",
        "etsy.me",
        # Social networks.
        "facebook.com",
        "fb.com",
        "fb.me",
        "fb.watch",
        "m.me",
        "messenger.com",
        "instagram.com",
        "instagr.am",
        "x.com",
        "twitter.com",
        "t.co",
        "threads.net",
        "threads.com",
        "tiktok.com",
        "reddit.com",
        "redd.it",
        "linkedin.com",
        "lnkd.in",
        *(
            f"pinterest.{tld}"
            for tld in (
                "com", "co.uk", "ca", "com.au", "de", "fr", "es", "it", "jp", "com.mx", "nz", "ie", "at", "ch", "pt",
                "se", "dk", "cl", "co.kr",
            )
        ),
        "pin.it",
        "tumblr.com",
        "bsky.app",
        "bsky.social",
        "snapchat.com",
        "discord.com",
        "discord.gg",
        "discordapp.com",
        # Video sites.
        "youtube.com",
        "youtube-nocookie.com",
        "youtu.be",
        "vimeo.com",
        "twitch.tv",
        "dailymotion.com",
        "dai.ly",
    }
)  # fmt: skip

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
    "embedded_link",
    "not_pasted",
]

_WEB_SCHEMES = {"http": "80", "https": "443"}
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")
# WHATWG's "ends in a number": a host whose last label is a number (decimal, octal or 0x hex) is read as an IPv4
# address in one of its many spellings (2130706433, 0x7f.1, 0177.0.0.1, 127.1).
_NUMBER_LABEL = re.compile(r"^(?:[0-9]+|0x[0-9a-f]*)$")
# A link in a reader's message: up to whitespace or a character that cannot be in an address typed in prose.
# CJK prose has no space after a link: its full stops, commas and closing quotes end it too (its brackets are
# judged by `trim_link`, which keeps one the link opened).
_LINK_IN_TEXT = re.compile(r"https?://[^\s<>\"`。、，！？；：」』】〉》]+", re.IGNORECASE)
# Prose punctuation, markdown emphasis and code marks, and their CJK and full-width forms.
_PROSE_TAIL = ".,;:!?'\"…”’>*_`~\u3002\u3001\uff0c\uff0e\uff01\uff1f\uff1b\uff1a\u300d\u300f\u3011\u3009\u300b"
_CLOSERS = {")": "(", "]": "[", "\uff09": "\uff08", "\uff3d": "\uff3b"}
# A second address after the link's own scheme and host: Google's page reader may fetch any address in its text.
# Percent-encoded once or twice (`%3A`, `%253A`) counts too.
_EMBEDDED = re.compile(r"https?(?::|%3a|%253a)|www\.", re.IGNORECASE)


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
    refusal, domain = _judge(link)
    if refusal is None and link not in {found for text in reader_texts for found in links_in(text)}:
        refusal = "not_pasted"
    return LinkCheck(url="" if refusal else link, domain=domain, refusal=refusal)


def address_refusal(url: str) -> Refusal | None:
    """The rule that refuses this exact address, by its address alone (every rule but `not_pasted`); None when none
    does. `HelperRequest` asks it of every `read_url`, so that nothing a caller builds can skip the rules."""
    refusal, _domain = _judge(url)
    if refusal is None and trim_link(url) != url:
        return "malformed"  # what is sent is the link without its prose punctuation, as `check_link` gives it
    return refusal


def _judge(link: str) -> tuple[Refusal | None, str]:
    """The rule that refuses ``link``, and its domain (empty when it has no host)."""
    if len(link) > MAX_LINK_CHARS:
        return "too_long", ""
    if not link or any(_unsafe_character(c) for c in link):
        return "malformed", ""
    try:
        parts = urlsplit(link)
    except ValueError:
        return "malformed", ""
    scheme = parts.scheme.lower()
    if scheme not in _WEB_SCHEMES or not link[len(scheme) :].startswith("://"):
        return "not_web", ""
    if "@" in parts.netloc:
        return "credentials", ""
    host_text, port_text = _host_and_port(parts.netloc)
    if host_text.startswith("["):
        bracketed = host_text.endswith("]") and _is_ip(host_text[1:-1].split("%")[0])
        return ("ip_address" if bracketed else "malformed"), ""
    host = _ascii_host(host_text)
    if host is None:
        return "malformed", ""
    if _NUMBER_LABEL.match(host.rsplit(".", 1)[-1]) or _is_ip(host):
        return "ip_address", host
    if "." not in host or host.rsplit(".", 1)[-1] in _NOT_PUBLIC_SUFFIXES:
        return "not_public", host
    if port_text is not None and port_text not in ("", _WEB_SCHEMES[scheme]):
        return "port", host
    if parts.path.lower().endswith(".pdf"):
        return "pdf", host
    if any(host == site or host.endswith("." + site) for site in REFUSED_SITES):
        return "refused_site", host
    # After the scheme, "://" and the authority: anything there is the path, the query or the fragment.
    if _EMBEDDED.search(link[len(scheme) + 3 + len(parts.netloc) :]):
        return "embedded_link", host
    return None, host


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
