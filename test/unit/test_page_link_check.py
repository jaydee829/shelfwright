"""Whether a link a reader pasted may be handed to the provider to read (slice 1 of GH #56, ADR-137).

Our server never opens the page: Google does (the design of 30 Dec 2026, section 2). So this check makes no name
look-up and no connection of its own; it refuses, from the address alone, what the design's section 3 lists. Every
spelling below is one that a URL parser, a browser or Google's fetcher could read as a different host from the one a
naive check sees.
"""

from __future__ import annotations

import socket

import pytest

from agentic_librarian.ideas import page
from agentic_librarian.ideas.page import LinkCheck, check_link


def _checked(url: str, *reader: str) -> LinkCheck:
    """``url`` checked as if the reader had pasted ``reader`` (by default the link itself)."""
    return check_link(url, reader or (url,))


# --- allowed -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://example.com/books/2027-anticipated", "example.com"),
        ("http://example.com/list", "example.com"),
        ("https://www.example.org/", "www.example.org"),
        ("https://example.com", "example.com"),
        ("https://Example.COM/List?page=2#top", "example.com"),
        ("https://example.com:443/list", "example.com"),  # the scheme's own port is the default
        ("http://example.com:80/list", "example.com"),
        ("https://example.com./list", "example.com"),  # one trailing dot is the same host
        ("https://blog.example.co.uk/2027/most-anticipated-fantasy", "blog.example.co.uk"),
        ("https://bücher.example/liste", "xn--bcher-kva.example"),  # an internationalised host is checked as punycode
        ("https://xn--bcher-kva.example/liste", "xn--bcher-kva.example"),
        ("https://en.wikipedia.org/wiki/Hugo_Award_(2027)", "en.wikipedia.org"),
        ("https://example.com/notpdf.pdf.html", "example.com"),
        ("https://1example.com/list", "1example.com"),  # digits in a label, not a number
        ("https://example.com/a@b", "example.com"),  # an @ in the path is no user name
    ],
)
def test_an_ordinary_public_page_is_allowed_and_logged_by_its_domain_alone(url: str, domain: str) -> None:
    checked = _checked(url)

    assert (checked.allowed, checked.refusal, checked.url, checked.domain) == (True, None, url, domain)


# --- refused: what the address is ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/list",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "data:text/html,<b>hi</b>",
        "gopher://example.com/",
        "//example.com/list",
        "example.com/list",
        "www.example.com/list",
        "mailto:someone@example.com",
    ],
)
def test_only_http_and_https_may_be_read(url: str) -> None:
    assert _checked(url).refusal == "not_web"


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@example.com/list",
        "https://user@example.com/list",
        "https://:secret@example.com/list",
        "https://@example.com/list",
        "https://example.com\\@evil.example/list",  # a parser that reads \ as / sees evil.example as the user info
        "https://good.example@evil.example/list",
    ],
)
def test_a_user_name_or_password_in_the_address_is_refused(url: str) -> None:
    assert _checked(url).refusal in {"credentials", "malformed"}
    assert not _checked(url).allowed


@pytest.mark.parametrize(
    "url",
    [
        # Private, loopback, link-local (the metadata server), multicast, reserved, unspecified: as dotted quads.
        "http://127.0.0.1/",
        "http://10.0.0.1/",
        "http://172.16.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/computeMetadata/v1/",
        "http://224.0.0.1/",
        "http://240.0.0.1/",
        "http://0.0.0.0/",
        "http://100.64.0.1/",
        # A public address is refused too: the design refuses a raw IP address in any form.
        "http://8.8.8.8/",
        # The other spellings of 127.0.0.1 and 169.254.169.254 that URL parsers accept.
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0x7f.0x0.0x0.0x1/",
        "http://0177.0.0.1/",
        "http://017700000001/",
        "http://127.1/",
        "http://127.0.1/",
        "http://2852039166/",
        "http://0xA9FEA9FE/",
        "http://169.254.43518/",
        "http://127.0.0.1./",
        "http://1.2.3.4.5/",  # not a valid address, and still a number at the end
        # Full-width digits and dots, which IDNA maps to ASCII before a fetcher resolves them.
        "http://１２７．０．０．１/",
        # IPv6: loopback, unspecified, link-local, unique-local, multicast, IPv4-mapped and -translated, with a zone.
        "http://[::1]/",
        "http://[::]/",
        "http://[fe80::1]/",
        "http://[fd00::1]/",
        "http://[ff02::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://[::ffff:7f00:1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://[64:ff9b::a9fe:a9fe]/",
        "http://[fe80::1%25eth0]/",
        "http://[2001:4860:4860::8888]/",
        "http://[fd00:ec2::254]/",
    ],
)
def test_an_ip_address_in_any_spelling_is_refused(url: str) -> None:
    checked = _checked(url)

    assert not checked.allowed and checked.refusal in {"ip_address", "malformed"}, (url, checked)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/",
        "http://LOCALHOST./",
        "http://app.localhost/",
        "http://metadata/computeMetadata/v1/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://printer.local/",
        "http://1.0.0.127.in-addr.arpa/",
        "http://intranet/",
        "http://example.invalid/",
        "http://site.test/",
        "http://hidden.onion/",
    ],
)
def test_a_name_that_is_never_a_public_site_is_refused(url: str) -> None:
    assert _checked(url).refusal == "not_public"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com:8443/list",
        "https://example.com:80/list",  # http's port under https
        "http://example.com:443/list",
        "https://example.com:22/",
        "https://example.com:0/",
        "https://example.com:65536/",
        "https://example.com:-1/",
        "https://example.com:abc/",
        "https://example.com:0443/",
    ],
)
def test_a_port_other_than_the_schemes_default_is_refused(url: str) -> None:
    checked = _checked(url)

    assert not checked.allowed and checked.refusal in {"port", "malformed"}, (url, checked)


@pytest.mark.parametrize(
    "url",
    [
        "https://exa mple.com/",
        "https://example.com/li st",
        "https://example.com/\tlist",
        "https://example.com/\nlist",
        "https://example.com/\x00",
        "https://example.com/\x1b[31m",
        "https://example.com/‮list",  # a right-to-left override, which shows the address backwards
        "https:///list",
        "https://",
        "https://example..com/",
        "https://example.com../",
        "https://-example.com/",
        "https://exa_mple.com/",
        "https://example%2ecom/",
        "https://example.com%00.evil.example/",
        "https://[example.com]/",
        "https://example.com\\list",
        "https://\u0000example.com/",
        "",
        "   ",
    ],
)
def test_an_address_a_parser_could_read_two_ways_is_refused(url: str) -> None:
    checked = _checked(url)

    assert not checked.allowed and checked.refusal in {"malformed", "not_web", "not_pasted"}, (url, checked)


def test_an_address_longer_than_the_designs_limit_is_refused() -> None:
    longest = "https://example.com/" + "a" * (page.MAX_LINK_CHARS - len("https://example.com/"))

    assert len(longest) == 2048 and _checked(longest).allowed
    assert _checked(longest + "a").refusal == "too_long"


@pytest.mark.parametrize("url", ["https://example.com/list.pdf", "https://example.com/LIST.PDF?dl=1"])
def test_a_pdf_is_left_out_for_now(url: str) -> None:
    assert _checked(url).refusal == "pdf"


# --- refused: the sites on the fixed list ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://www.goodreads.com/list/show/1.Best_Books_Ever",
        "https://goodreads.com/review/list/1",
        "https://GoodReads.COM/list",
        "https://www.goodreads.com./list",
        "https://app.thestorygraph.com/books/1",
        "https://www.amazon.com/dp/0000000000",
        "https://smile.amazon.co.uk/dp/1",
        "https://amzn.to/abc",
        "https://www.youtube.com/watch?v=abc",
        "https://m.youtube.com/watch?v=abc",
        "https://youtu.be/abc",
        "https://www.reddit.com/r/books/",
        "https://old.reddit.com/r/Fantasy/",
        "https://x.com/someone/status/1",
        "https://twitter.com/someone",
        "https://www.instagram.com/p/abc/",
        "https://www.tiktok.com/@someone",
        "https://www.facebook.com/groups/1",
        "https://bookshop.org/lists/anticipated",
        "https://www.barnesandnoble.com/b/books/_/N-1fZ29Z8q8",
        "https://Ｇｏｏｄｒｅａｄｓ.com/list",  # full-width letters fold to the site
        "https://www.goodreads.com:443/list",
    ],
)
def test_a_listed_site_or_any_of_its_subdomains_is_refused_however_it_is_spelled(url: str) -> None:
    checked = _checked(url)

    assert (checked.allowed, checked.refusal) == (False, "refused_site"), url
    assert checked.domain and checked.domain == checked.domain.lower()


@pytest.mark.parametrize(
    "url",
    [
        "https://notgoodreads.com/list",
        "https://goodreads.com.example.org/list",  # the listed name as a label of somebody else's domain
        "https://amazonia-books.example/list",
        "https://www.tor.com/2027/01/01/most-anticipated/",
    ],
)
def test_a_site_that_only_mentions_a_listed_name_is_not_refused_for_it(url: str) -> None:
    assert _checked(url).allowed, url


def test_the_fixed_list_holds_the_designs_categories_and_only_lower_case_registrable_names() -> None:
    assert {"goodreads.com", "thestorygraph.com"} <= page.REFUSED_SITES
    assert {"amazon.com", "youtube.com", "facebook.com", "reddit.com", "x.com", "bookshop.org"} <= page.REFUSED_SITES
    for site in page.REFUSED_SITES:
        assert site == site.lower().strip(".") and "." in site and "/" not in site and ":" not in site, site


# --- refused: a link the reader never pasted ------------------------------------------------------------------------


def test_a_link_only_the_model_or_the_page_wrote_is_refused() -> None:
    reader = ["Here's a list of this year's anticipated SF: https://example.com/list Which would I like?"]

    assert check_link("https://example.com/list", reader).allowed
    assert check_link("https://example.com/other", reader).refusal == "not_pasted"
    assert check_link("https://example.com/list", []).refusal == "not_pasted"
    assert check_link("https://example.com/list", ["https://example.com/list2"]).refusal == "not_pasted"
    assert check_link("https://example.com/lis", reader).refusal == "not_pasted"  # a prefix of the reader's link
    assert check_link("https://EXAMPLE.com/list", reader).refusal == "not_pasted"  # word for word means word for word


def test_a_host_prefix_of_the_readers_link_is_not_the_readers_link() -> None:
    reader = ["see https://good.example.evil.example/list"]

    assert check_link("https://good.example", reader).refusal == "not_pasted"
    assert check_link("https://good.example.evil.example/list", reader).allowed


@pytest.mark.parametrize(
    "message",
    [
        "Look at https://example.com/list.",
        "Look at https://example.com/list, please",
        "Is anything good here? https://example.com/list?",
        "(https://example.com/list)",
        "<https://example.com/list>",
        '"https://example.com/list"',
        "https://example.com/list!!",
        "https://example.com/list;",
        "https://example.com/list:",
        "https://example.com/list…",
        "see:https://example.com/list",
    ],
)
def test_a_link_followed_by_prose_punctuation_is_the_link_without_it(message: str) -> None:
    checked = check_link("https://example.com/list", [message])

    assert checked.allowed and checked.url == "https://example.com/list", message
    # The model may also pass the link with the reader's punctuation on it: what is sent is the link alone.
    assert check_link("https://example.com/list.", [message]).url == "https://example.com/list"


def test_a_closing_bracket_that_belongs_to_the_link_is_kept() -> None:
    message = "This one: https://en.wikipedia.org/wiki/Hugo_Award_(2027)."

    checked = check_link("https://en.wikipedia.org/wiki/Hugo_Award_(2027)", [message])

    assert checked.allowed and checked.url == "https://en.wikipedia.org/wiki/Hugo_Award_(2027)"


def test_the_readers_earlier_messages_count_and_the_assistants_are_never_passed_in() -> None:
    """The caller passes the reader's own messages alone (slice 3: `turn_context.get_reader_message()` and the
    conversation's reader rows); a link the Librarian wrote is therefore never among them."""
    earlier = ["https://example.com/one", "and https://example.com/two"]

    assert check_link("https://example.com/one", earlier).allowed
    assert check_link("https://example.com/two", earlier).allowed


def test_a_refusal_names_no_address_and_keeps_only_the_domain() -> None:
    checked = check_link("https://www.goodreads.com/review/list/12345-private-shelf?key=abc", ["x"])

    assert checked.url == "" and checked.domain == "www.goodreads.com"
    assert "12345" not in repr(checked) and "key=abc" not in repr(checked)


# --- the check opens nothing ----------------------------------------------------------------------------------------


def test_the_check_makes_no_name_lookup_and_no_connection(monkeypatch) -> None:
    """The design keeps fetching off our servers; a check that resolved names would itself reach out."""
    reached: list[object] = []

    def refuse(*args, **kwargs):
        reached.append(args)
        raise AssertionError("the link check reached the network")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "gethostbyname", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)

    for url in (
        "https://example.com/list",
        "https://www.goodreads.com/",
        "http://127.0.0.1/",
        "https://bücher.example/",
    ):
        _checked(url)

    assert reached == []


# --- review of #412 ----------------------------------------------------------------------------------------------


B = "https://blog.example/"


@pytest.mark.parametrize(
    "url",
    [
        B + "x,https://www.goodreads.com/list/show/1",
        B + "?u=https://amazon.com/dp/1",
        B + "x|https://www.goodreads.com/",
        B + "?u=//goodreads.com/list/show/1",
        B + "x,goodreads.com/list/show/1",
        B + "a,b,goodreads.com",
        B + "?u=www%2egoodreads.com",
        B + "?u=m.goodreads.com",
        B + "?u=h%74tps%3A%2F%2Fwww.goodreads.com",
        B + "?u=hTtP%3a//goodreads.com",
        B + "?u=https%25253A%2F%2Fgoodreads.com",  # encoded three times
        B + "?u=http&colon;//goodreads.com",
        B + "?u=http&#58;//goodreads.com",
        B + "?u=http%EF%BC%9A//goodreads.com",  # a full-width colon
        B + "?u=goodreads%E3%80%82com",  # an ideographic full stop
        B + "?u=%EF%BD%87oodreads.com",  # a full-width letter
        B + "?u=ftp://goodreads.com",
        B + "?u=HTTPS:goodreads.com",
        B + "#https://goodreads.com",
        B + "#goodreads.com/review/list/1",
        "https://web.archive.org/web/2024/https://www.goodreads.com/list/show/1",  # an archive of a listed site
        "https://web.archive.org/web/2024/https://www.amazon.co.uk/dp/1",
        B + "go?to=https://youtu.be/abc",
        # A private place or an address in any spelling after "//", "@" or at the start of a query value.
        B + "?u=http://169.254.169.254/computeMetadata/v1/",
        B + "?u=//169.254.169.254/",
        B + "?u=%2F%2F127.0.0.1%2F",
        B + "?u=//2130706433/",
        B + "?u=//0x7f000001/",
        B + "?u=//[::1]/",
        B + "?u=//metadata.google.internal/",
        B + "?u=//localhost/",
        B + "?u=//metadata/computeMetadata/v1/",
        B + "?u=127.0.0.1/admin",
        B + "?u=user@10.0.0.1",
        B + "?u=localhost",
        B + "?u=%" + "25" * 7 + "2F",  # "/" encoded eight times: still changing after the rounds allowed
    ],
)
def test_an_address_inside_the_link_that_leads_to_a_refused_place_is_refused(url: str) -> None:
    """Google's page reader may fetch any address in the text it is given, before our check of its record could
    drop the answer: so a listed site or a private place is refused wherever in the link it hides."""
    assert _checked(url).refusal == "embedded_link", url


@pytest.mark.parametrize(
    "url",
    [
        "https://web.archive.org/web/2024/https://blog.example/list",
        B + "?utm_source=www.google.com",
        "https://www.example.com/www.list",
        B + "posts/www.",
        B + "https-everywhere",
        B + "why-http-matters",
        B + "?ref=www.example",
        "https://example.com/list?redirect=http%3A%2F%2Fexample.com",
        "https://example.com/list?next=https%253A%252F%252Fexample.org%252Flist",  # encoded twice, unlisted
        "https://en.wikipedia.org/wiki/WWW",
        B + "amazon-best-sellers-2027",
        B + "2027/most-anticipated/?page=2&sort=new",
        B + "@someone/anticipated-books",  # a Medium-style author path
        B + "the-best-of-goodreadscom-users",
        B + "index.com.html",  # "x.com" inside another name
        B + "?q=t.coffee",
        B + "list#section-2",
    ],
)
def test_an_address_inside_the_link_of_an_unlisted_public_site_is_allowed(url: str) -> None:
    assert _checked(url).allowed, url


@pytest.mark.parametrize(
    "message",
    [
        "**https://example.com/list**",
        "*https://example.com/list*",
        "_https://example.com/list_",
        "__https://example.com/list__",
        "`https://example.com/list`",
        "~~https://example.com/list~~",
        "<https://example.com/list>",
        "これ https://example.com/list。",
        "https://example.com/list，そして",
        "https://example.com/list、",
        "（https://example.com/list）",
        "https://example.com/list」",
        "https://example.com/list！",
    ],
)
def test_markdown_and_cjk_punctuation_around_a_link_are_not_part_of_it(message: str) -> None:
    checked = check_link("https://example.com/list", [message])

    assert checked.allowed and checked.url == "https://example.com/list", message


def test_a_full_width_bracket_the_link_opened_is_kept() -> None:
    link = "https://example.com/wiki/Award_（2027）"

    assert check_link(link, [f"see {link}。"]).url == link


@pytest.mark.parametrize(
    "url",
    [
        # Amazon's storefronts, matched name by name: no wildcard on "amazon.", which would refuse unrelated hosts.
        "https://www.amazon.com.mx/dp/1",
        "https://www.amazon.com.br/dp/1",
        "https://www.amazon.nl/dp/1",
        "https://www.amazon.se/dp/1",
        "https://www.amazon.pl/dp/1",
        "https://www.amazon.sg/dp/1",
        "https://www.amazon.ae/dp/1",
        "https://www.amazon.sa/dp/1",
        "https://www.amazon.com.tr/dp/1",
        "https://www.amazon.com.be/dp/1",
        "https://www.amazon.eg/dp/1",
        "https://www.amazon.cn/dp/1",
        "https://www.amazon.ie/dp/1",
        "https://www.amazon.co.za/dp/1",
        "https://amzn.com/1",
        "https://amzn.asia/1",
        # Audible, eBay, Walmart and Pinterest abroad.
        "https://www.audible.ca/pd/1",
        "https://www.audible.com.au/pd/1",
        "https://www.audible.de/pd/1",
        "https://www.audible.fr/pd/1",
        "https://www.audible.it/pd/1",
        "https://www.audible.es/pd/1",
        "https://www.audible.in/pd/1",
        "https://www.audible.co.jp/pd/1",
        "https://www.audible.com.br/pd/1",
        "https://www.ebay.co.uk/itm/1",
        "https://www.ebay.de/itm/1",
        "https://www.ebay.ca/itm/1",
        "https://www.ebay.com.au/itm/1",
        "https://www.ebay.fr/itm/1",
        "https://www.ebay.it/itm/1",
        "https://www.ebay.es/itm/1",
        "https://www.walmart.ca/1",
        "https://www.walmart.com.mx/1",
        "https://www.pinterest.co.uk/pin/1",
        "https://www.pinterest.ca/pin/1",
        "https://www.pinterest.com.au/pin/1",
        "https://www.pinterest.de/pin/1",
        "https://www.pinterest.fr/pin/1",
        # The brands' other names and short links.
        "https://itunes.apple.com/book/1",
        "https://apple.co/abc",
        "https://www.bn.com/w/1",
        "https://etsy.me/abc",
        "https://lnkd.in/abc",
        "https://fb.watch/abc",
        "https://m.me/someone",
        "https://www.messenger.com/t/1",
        "https://instagr.am/p/1",
        "https://bsky.social/profile/1",
        "https://someone.bsky.social/",
        "https://discordapp.com/invite/1",
        "https://www.youtube-nocookie.com/embed/1",
        "https://dai.ly/abc",
    ],
)
def test_the_same_brands_under_their_other_names_are_refused(url: str) -> None:
    assert _checked(url).refusal == "refused_site", url


@pytest.mark.parametrize(
    "url",
    [
        "https://amazon.example/list",
        "https://www.amazonbooks.example/",
        "https://ebay.example/",
        "https://notapple.co/x",
    ],
)
def test_a_host_that_only_looks_like_a_listed_brand_is_not_refused(url: str) -> None:
    assert _checked(url).allowed, url


@pytest.mark.parametrize(
    ("message", "link"),
    [
        ("https://a.example/x_", "https://a.example/x_"),
        ("https://a.example/~", "https://a.example/~"),
        ("https://a.example/a*b*", "https://a.example/a*b*"),
        ("_https://a.example/x_", "https://a.example/x"),
        ("*https://a.example/x*", "https://a.example/x"),
        ("**https://a.example/x**.", "https://a.example/x"),
        ("~~https://a.example/x~~", "https://a.example/x"),
        ("_https://a.example/x__", "https://a.example/x_"),  # one marker opened, one closes: the other is the link's
    ],
)
def test_a_trailing_markdown_marker_is_trimmed_only_when_the_same_marker_opens_the_link(
    message: str, link: str
) -> None:
    assert page.links_in(message) == [link]
    assert check_link(link, [message]).url == link


def test_two_different_pasted_links_never_become_one() -> None:
    assert page.links_in("https://a.example/x_ and https://a.example/x") == [
        "https://a.example/x_",
        "https://a.example/x",
    ]
    assert check_link("https://a.example/x_", ["https://a.example/x"]).refusal == "not_pasted"


@pytest.mark.parametrize("url", ["https://example.com/list.", "https://example.com/list)", "https://example.com/list,"])
def test_an_address_still_carrying_prose_punctuation_is_refused_by_the_address_rule(url: str) -> None:
    """What is sent is the link without it, as `check_link` gives it: an address with it never reaches a reader."""
    from agentic_librarian.core.links import address_refusal

    assert address_refusal(url) == "malformed"
    assert address_refusal(url.rstrip(".),")) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://www.indigo.ca/en-ca/books/1",
        "https://chapters.indigo.ca/en-ca/books/1",
        "https://www.booktopia.com.au/book/1",
        "https://blackwells.co.uk/bookshop/product/1",
        "https://libro.fm/audiobooks/1",
        "https://www.foyles.co.uk/book/1",
        "https://www.hive.co.uk/Product/1",
        "https://www.alibris.com/book/1",
        "https://www.betterworldbooks.com/product/detail/1",
    ],
)
def test_the_other_bookshops_the_owner_named_are_refused_as_shops(url: str) -> None:
    """Owner's decision of 30 Dec 2026 on PR #412: the other bookshops join the shops on the list."""
    assert _checked(url).refusal == "refused_site", url


def test_google_books_is_still_read() -> None:
    """Owner's decision of 30 Dec 2026: Google Books is a catalogue, not a shop; it stays readable."""
    assert _checked("https://books.google.com/books?id=abc").allowed


# --- a bracketed IPv6 address inside the link (Codex on #412, thread 5098603332) ----------------------------------

_IPV6_PRIVATE = ["[::1]", "[fe80::1]", "[fd00::1]", "[::ffff:127.0.0.1]", "[::ffff:10.0.0.1]", "[::]", "[FE80::1]"]
_IPV6_SPELLINGS = [
    "[::1]:8080",  # with a port
    "[fe80::1%25eth0]",  # with a zone, its % encoded
    "%5B::1%5D",  # the brackets percent-encoded: decoded before the search
    "%5b::ffff:127.0.0.1%5d",
    "[::1",  # an unclosed bracket that holds an address: refused, the safe side
]


def _at_each_place(host: str) -> list[str]:
    """``host`` after "//", after "@", and at the start of a query value."""
    return [f"{B}?u=//{host}/x", f"{B}?u=http://user.example@{host}/x", f"{B}?u={host}"]


@pytest.mark.parametrize(
    "url", [url for host in _IPV6_PRIVATE + _IPV6_SPELLINGS for url in _at_each_place(host)] + [B + "go//[::1]:8080/"]
)
def test_a_bracketed_private_ipv6_address_inside_the_link_is_refused_like_a_private_ipv4_one(url: str) -> None:
    from agentic_librarian.core.links import address_refusal

    assert _checked(url).refusal == "embedded_link" == address_refusal(url), url
    assert _checked(url.replace("[::1]", "127.0.0.1")).refusal == "embedded_link"  # the IPv4 twin, for comparison


@pytest.mark.parametrize("host", ["[2001:4860:4860::8888]", "8.8.8.8"])
def test_an_embedded_public_ip_address_is_refused_like_any_ip_literal_ipv4_or_ipv6_deliberately(host: str) -> None:
    """`check_link` refuses an IP address in any form for the host itself, public ones included (the design's
    section 3), and the embedded rule has always refused an embedded IPv4 literal the same way: an IPv6 one now
    goes with it. A public *name* inside the link stays allowed."""
    for url in _at_each_place(host):
        assert _checked(url).refusal == "embedded_link", url


@pytest.mark.parametrize(
    "url",
    [
        B + "?t=12:30",
        B + "?q=a:b",
        B + "?time=10:15:00",
        B + "?range=[1,2]",
        B + "?tags[]=fantasy&tags[]=sf",
        B + "?q=[draft]",
        B + "wiki/Category:Novels",
        B + "?v=1:2:3:4",
        B + "?a=1;b=[x]",
    ],
)
def test_colons_and_brackets_in_an_ordinary_query_still_pass(url: str) -> None:
    assert _checked(url).allowed, url


def test_finding_hosts_inside_a_long_link_stays_linear() -> None:
    """Many separators and no "=" must not make the search start over from each one."""
    import time

    tail = "?" + ";" * 1900 + "x"
    began = time.monotonic()
    _checked(B + tail)
    _checked(B + "?u=[" + ":" * 1900)
    assert time.monotonic() - began < 0.5


# --- generic shorteners (owner, 30 Dec 2026, after the trial: "56: refuse the shorteners") ------------------------

_SHORTENERS = [
    "bit.ly",
    "tinyurl.com",
    "t.co",
    "goo.gl",
    "ow.ly",
    "is.gd",
    "buff.ly",
    "rebrand.ly",
    "shorturl.at",
    "cutt.ly",
]


@pytest.mark.parametrize("host", _SHORTENERS + [f"www.{site}" for site in _SHORTENERS] + ["BIT.LY", "bit.ly."])
def test_a_generic_shortener_is_refused_before_anything_is_sent(host: str) -> None:
    """The trial: the provider follows a short link and reports the page it really read, so the answer is dropped
    as another page; by then the destination has been fetched, whatever it was. It is refused by name instead."""
    checked = _checked(f"https://{host}/abc")

    assert (checked.allowed, checked.refusal, checked.url) == (False, "shortener", "")
    assert checked.domain == host.lower().rstrip(".")


def test_the_shorteners_are_exactly_the_owners_list() -> None:
    assert frozenset(_SHORTENERS) == page.SHORTENERS
    assert not page.SHORTENERS & page.REFUSED_SITES  # each name has one refusal


@pytest.mark.parametrize(
    "url",
    [
        "https://bit.ly.example.com/abc",
        "https://example.com/bit.ly.example.com/list",
        "https://notbit.ly/abc",
        "https://t.com/abc",
        "https://it.co/abc",
        "https://tinyurl.company.example/abc",
        "https://example.com/?q=t.coffee",
    ],
)
def test_a_name_that_only_looks_like_a_shortener_is_not_refused(url: str) -> None:
    assert _checked(url).allowed, url


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/?u=https://bit.ly/abc",
        "https://example.com/?u=bit.ly/abc",
        "https://example.com/?u=https%3A%2F%2Ftinyurl.com%2Fabc",
        "https://web.archive.org/web/2024/https://t.co/abc",
    ],
)
def test_a_shortener_inside_a_link_is_refused_like_a_listed_site_inside_one(url: str) -> None:
    assert _checked(url).refusal == "embedded_link", url
