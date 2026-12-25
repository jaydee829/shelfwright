"""GH #304: HardcoverScout also reads a book's editions whose language is not set.

Hardcover leaves `language` empty on many editions. The book query asked only for editions
labelled English, so the picker never saw the others: asked for the ebook of "A Bargain So
Bloody", it was handed one edition (the paperback), returned no ISBN, and the book's own page
count (the paperback's 497) was stored on the ebook edition.

The response shapes follow what Hardcover answered on 2026-12-24 for that book (id 1891379)
and for the unlabelled editions of "Harry Potter and the Philosopher's Stone" (id 328491):
field names, formats, ISBNs and titles as sent, trimmed to the fields the scout reads.

The unlabelled editions are a FALLBACK (review of PR #318): they are looked at only when no
edition labelled English fits the medium asked for, so a book that had such an edition
before gets the pick it got before."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import record_guard

TITLE = "A Bargain So Bloody"
AUTHOR = "Vasilisa Drake"
USA = "United States of America"


def _edition(
    isbn: str | None,
    edition_format: str | None,
    *,
    reading: str | None = "Read",
    language: str | None = None,
    title: str = TITLE,
    pages: int | None = None,
    seconds: int | None = None,
    date: str | None = None,
    users: int = 0,
    country: str | None = None,
) -> dict:
    return {
        "title": title,
        "isbn_13": isbn,
        "edition_format": edition_format,
        "pages": pages,
        "audio_seconds": seconds,
        "release_date": date,
        "users_count": users,
        "country": {"name": country} if country else None,
        "language": {"code2": language} if language else None,
        "reading_format": {"format": reading} if reading else None,
    }


# As answered live: the paperback is labelled English; the ebook and the audio edition carry
# no language and no format text, only Hardcover's reading format.
PAPERBACK = _edition("9781966921103", "Paperback", language="en", pages=497, date="2025-05-17", country=USA)
EBOOK = _edition("9781966921097", None, reading="Ebook", date="2025-06-30", users=74, country=USA)
AUDIO = _edition(None, None, reading="Listened", seconds=43080, users=1)


def _search_response() -> dict:
    hit = {"document": {"id": "1891379", "title": TITLE, "author_names": [AUTHOR], "users_read_count": 41}}
    return {"data": {"search": {"results": {"hits": [hit]}}}}


def _book(*, editions: list[dict], unlabelled: list[dict] | None, title: str = TITLE, pages: int | None = 497) -> dict:
    book = {
        "title": title,
        "description": "A vampire romantasy.",
        "pages": pages,
        "release_date": "2025-05-17",
        "contributions": [{"author": {"name": AUTHOR}, "contribution": "Author"}],
        "moods": [],
        "genres": [],
        "editions": editions,
    }
    if unlabelled is not None:
        book["unlabelled_editions"] = unlabelled
    return book


class _Recorder:
    """Replays Hardcover responses in order and records each GraphQL request."""

    def __init__(self, *responses: dict) -> None:
        self._responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, method: str, url: str, **kwargs) -> dict:
        self.requests.append(kwargs.get("json") or {})
        return self._responses.pop(0)


def _scout(monkeypatch, book: dict) -> tuple[md_scout.HardcoverScout, _Recorder]:
    scout = md_scout.HardcoverScout(api_key="replayed")
    recorder = _Recorder(_search_response(), {"data": {"books": [book]}})
    monkeypatch.setattr(scout, "_make_request", recorder)
    return scout, recorder


BARGAIN = _book(editions=[PAPERBACK], unlabelled=[EBOOK, AUDIO])


# --- the query --------------------------------------------------------------------------------


def _squeezed(query: str) -> str:
    return " ".join(query.split())


@pytest.mark.parametrize("fmt", ["ebook", "paperback", "audiobook"])
def test_the_book_query_asks_for_english_editions_and_for_those_with_no_language(monkeypatch, fmt):
    scout, recorder = _scout(monkeypatch, BARGAIN)

    scout.search(TITLE, AUTHOR, format=fmt)

    assert len(recorder.requests) == 2  # the unlabelled editions ride in the book query
    query = _squeezed(recorder.requests[1]["query"])
    # The English editions exactly as before: same filter, most used first, same bound.
    assert 'editions( where: {language: {code2: {_eq: "en"}}} order_by: {users_count: desc} limit: 40 )' in query
    # And, apart from them, the most-used editions with no language at all, bounded too. A
    # query with no language filter returns translations first (582 editions for Harry Potter).
    assert (
        "unlabelled_editions: editions( where: {language_id: {_is_null: true}} "
        "order_by: {users_count: desc} limit: 20 )"
    ) in query
    # Both lists carry every field the picker reads; an audiobook request reads their credits.
    fields = "title isbn_13 edition_format pages audio_seconds release_date users_count country { name }"
    assert query.count(f"{fields} language {{ code2 }} reading_format {{ format }}") == 2
    credits = "contributions { author { name } contribution }"
    # The book's own credits; for an audiobook also both lists' and the audio editions'.
    assert query.count(credits) == (4 if fmt == "audiobook" else 1)


# --- the book that showed it ------------------------------------------------------------------


def test_an_ebook_request_takes_the_ebook_edition_that_has_no_language(monkeypatch):
    scout, _recorder = _scout(monkeypatch, BARGAIN)

    record = scout.search(TITLE, AUTHOR, format="ebook")

    assert record["isbn_13"] == "9781966921097"
    assert record["selected_edition_isbn"] == "9781966921097"
    assert record["publication_date"] == "2025-06-30"
    assert record["edition_format"] is None  # Hardcover gives this edition no format text
    assert record["audio_minutes"] is None
    assert record["narrator_names"] == []
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert record["title"] == TITLE
    assert record["selected_is_unlabelled"] is True
    # The ebook edition has no page count of its own. A new work's first edition still takes
    # the book's (ADR-075); the pass that fills an existing edition does not (see below).
    assert record["page_count"] == 497


def test_a_fill_of_an_existing_edition_never_takes_the_books_own_page_count(monkeypatch):
    """The book's page count is the paperback's. Stored on the ebook edition it describes
    another edition, and it takes the edition out of the sweep's `empty` class for good."""
    scout, _recorder = _scout(monkeypatch, BARGAIN)

    record = scout.search(TITLE, AUTHOR, format="ebook", edition_only=True)

    assert (record["isbn_13"], record["publication_date"]) == ("9781966921097", "2025-06-30")
    assert record["page_count"] is None


@pytest.mark.parametrize("edition_only", [False, True])
def test_a_selected_editions_own_page_count_is_kept_either_way(monkeypatch, edition_only):
    scout, _recorder = _scout(monkeypatch, BARGAIN)

    record = scout.search(TITLE, AUTHOR, format="paperback", edition_only=edition_only)

    assert (record["isbn_13"], record["page_count"], record["publication_date"]) == ("9781966921103", 497, "2025-05-17")
    assert record["edition_format"] == "Paperback"
    assert record["selected_is_unlabelled"] is False


@pytest.mark.parametrize(("edition_only", "pages"), [(False, 497), (True, None)])
def test_with_no_edition_in_the_medium_only_a_new_works_record_takes_the_books_page_count(
    monkeypatch, edition_only, pages
):
    scout, _recorder = _scout(monkeypatch, _book(editions=[PAPERBACK], unlabelled=[AUDIO]))

    record = scout.search(TITLE, AUTHOR, format="ebook", edition_only=edition_only)

    assert (record["isbn_13"], record["publication_date"], record["audio_minutes"]) == (None, None, None)
    assert record["page_count"] == pages
    assert record["selected_is_unlabelled"] is False  # nothing was selected
    assert record["original_publication_date"] == "2025-05-17"  # the work's own, either way


def test_an_audiobook_request_takes_the_audio_edition_that_has_no_language(monkeypatch):
    scout, _recorder = _scout(monkeypatch, {**BARGAIN, "audio_editions": [AUDIO]})

    record = scout.search(TITLE, AUTHOR, format="audiobook", edition_only=True)

    assert record["audio_minutes"] == 718
    assert (record["isbn_13"], record["publication_date"], record["page_count"]) == (None, None, None)
    assert record["narrator_names"] == []


def test_a_response_without_the_unlabelled_list_is_read_as_before(monkeypatch):
    # The recorded fixtures (test/data/scout_live) predate the list.
    scout, _recorder = _scout(monkeypatch, _book(editions=[PAPERBACK], unlabelled=None))

    assert scout.search(TITLE, AUTHOR, format="paperback")["isbn_13"] == "9781966921103"
    scout, _recorder = _scout(monkeypatch, _book(editions=[PAPERBACK], unlabelled=None))
    assert scout.search(TITLE, AUTHOR, format="ebook")["isbn_13"] is None


def test_the_merge_stores_the_unlabelled_ebooks_isbn_and_date_and_no_page_count(monkeypatch):
    scout, _recorder = _scout(monkeypatch, BARGAIN)
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)

    merged = manager.enrich(TITLE, AUTHOR, format="ebook", edition_only=True)

    assert merged["isbn_13"] == "9781966921097"
    assert merged["publication_date"] == "2025-06-30"
    assert "page_count" not in merged and "audio_minutes" not in merged
    assert merged["source_priority"] == ["HardcoverScout"]
    assert merged["contributors"] == [{"name": AUTHOR, "role": "Author"}]


# --- an edition with no language must still be this book, in English --------------------------
#
# Live, Harry Potter's unlabelled editions include translations whose ISBN is in an
# English-language registration group (the Russian ebook 9781781109571, a German edition
# 9780685360958), so `english_isbn` alone does not keep a translation out.
HP_UK = "Harry Potter and the Philosopher's Stone"
HP_US = "Harry Potter and the Sorcerer's Stone"
RUSSIAN = _edition("9781781109571", "Paperback", title="Гарри поттер и философский камень", users=4)
GERMAN = _edition("9780685360958", "Paperback", title="Harry Potter und der Stein der Weisen", date="2001-01-01")
FRENCH = _edition("9781547904778", "Paperback", title="Harry Potter à l'école des sorciers", date="1997-06-26")
PORTUGUESE = _edition("9786555324013", "Paperback", title="Harry Potter e a Pedra Filosofal", pages=224, users=1)
SCOTS = _edition("9781785301544", "Paperback", title="Harry Potter and the Philosopher's Stane", pages=320)
UNTITLED = _edition("9780000000019", "Paperback", title="", country=USA)
KINDLE = _edition(
    "9781781109519", "Kindle Edition", reading="Ebook", title=HP_UK, pages=258, date="2017-09-05", users=4
)


def _picked(
    asked: str, fmt: str, *, editions: list[dict], unlabelled: list[dict], title: str = HP_UK, isbn: str | None = None
) -> dict:
    book = _book(editions=editions, unlabelled=unlabelled, title=title, pages=309)
    return md_scout.HardcoverScout._pick_edition(book, fmt, asked, isbn=isbn)


@pytest.mark.parametrize(
    "translation",
    [
        pytest.param(RUSSIAN, id="russian_title_english_group_isbn"),
        pytest.param(GERMAN, id="german_title_english_group_isbn"),
        pytest.param(FRENCH, id="french_title_english_group_isbn"),
        pytest.param(PORTUGUESE, id="portuguese_title_and_isbn"),
        pytest.param(SCOTS, id="scots_title_one_letter_off"),
        pytest.param(UNTITLED, id="no_title_at_all"),
    ],
)
def test_an_unlabelled_edition_under_another_title_is_never_picked(translation):
    assert _picked(HP_US, "paperback", editions=[], unlabelled=[translation]) == {}
    if record_guard.english_isbn(translation["isbn_13"]):
        # The title is what refuses it: the same edition under the book's title is picked.
        assert _picked(HP_US, "paperback", editions=[], unlabelled=[{**translation, "title": HP_UK}]) != {}

    # Nothing of it arrives: not its ISBN, and not its pages or date either.
    book = _book(editions=[], unlabelled=[translation], title=HP_UK, pages=309)
    record = md_scout.HardcoverScout(api_key="replayed")._book_to_metadata(
        book, "paperback", asked=HP_US, edition_only=True
    )
    assert (record["isbn_13"], record["page_count"], record["publication_date"]) == (None, None, None)
    assert record["selected_is_unlabelled"] is False


def test_an_unlabelled_edition_with_the_books_title_and_an_isbn_of_another_language_group_is_not_picked():
    # A translation that keeps the title ("Dune" is "Dune" in many languages): its own ISBN
    # says where it was registered. Without this its pages and date would arrive ISBN-less.
    kept_title = _edition("9783453317178", "Paperback", title=HP_UK, pages=335, date="2010-01-01", users=50)

    assert _picked(HP_UK, "paperback", editions=[], unlabelled=[kept_title]) == {}
    assert _picked(HP_UK, "paperback", editions=[], unlabelled=[{**kept_title, "isbn_13": "9781408855652"}]) != {}


@pytest.mark.parametrize(
    ("asked", "edition_title"),
    [
        pytest.param(HP_UK, HP_UK, id="the_title_asked_for"),
        pytest.param(HP_US, HP_UK, id="the_books_own_title_when_asked_by_another"),
        pytest.param(f"{HP_UK} (Harry Potter, #1)", HP_UK, id="asked_with_a_series_label"),
        pytest.param(HP_US, "Harry Potter and the Sorcerer’s Stone Illustrated Edition", id="an_edition_label"),
        pytest.param(HP_UK, "harry potter and the philosophers stone", id="case_and_punctuation"),
        pytest.param(HP_UK, f"{HP_UK} (English Edition)", id="an_english_edition_bracket"),
        pytest.param(HP_UK, f"{HP_UK} (Kindle Edition)", id="a_bracket_that_names_no_language"),
        pytest.param(HP_UK, f"{HP_UK} (English)", id="english_alone_in_a_bracket"),
        pytest.param(HP_UK, f"{HP_UK} (Movie Tie-In Edition)", id="a_tie_in_edition"),
        pytest.param(HP_UK, f"{HP_UK} (Harry Potter, #1)", id="a_series_bracket"),
    ],
)
def test_an_unlabelled_edition_that_names_the_book_is_picked(asked, edition_title):
    edition = {**KINDLE, "title": edition_title}

    assert _picked(asked, "ebook", editions=[], unlabelled=[edition]).get("isbn_13") == "9781781109519"


@pytest.mark.parametrize(
    "bracket",
    [
        "(German Edition)",
        "(Spanish Edition)",
        "[French Edition]",
        "(german edition)",
        "(Italian Translation)",
        "(Portuguese-language edition)",
        "(Dune Chronicles, Book 1) (German Edition)",
        # Review of PR #318: a language's name alone, a language the first list lacked, and
        # another language's own word for "edition".
        "(French)",
        "[German]",
        "(Spanish)",
        "(Deutsch)",
        "(Bengali Edition)",
        "(Tagalog Edition)",
        "(Deutsche Ausgabe)",
        "(Edición española)",
        "(Version française)",
        "(Edition française)",
        "(Edizione italiana)",
    ],
)
@pytest.mark.parametrize("isbn", [None, "9781234567897"], ids=["no_isbn", "english_group_isbn"])
def test_an_unlabelled_edition_whose_title_names_another_language_in_a_bracket_is_not_picked(bracket, isbn):
    """Review of PR #318, case A7: a trailing bracket is dropped when titles are compared, so
    "Dune (German Edition)" was a direct match for "Dune"."""
    translation = _edition(isbn, "Kindle Edition", reading="Ebook", title=f"Dune {bracket}", pages=800)

    assert _picked("Dune", "ebook", editions=[], unlabelled=[translation], title="Dune") == {}
    # The bracket is what refuses it.
    assert _picked("Dune", "ebook", editions=[], unlabelled=[{**translation, "title": "Dune"}], title="Dune") != {}


@pytest.mark.parametrize(
    ("country", "picked"),
    [
        pytest.param(None, True, id="no_country"),
        pytest.param(USA, True, id="united_states"),
        pytest.param("United Kingdom of Great Britain and Northern Ireland", True, id="united_kingdom"),
        pytest.param("Canada", True, id="canada"),
        pytest.param("Australia", True, id="australia"),
        pytest.param("New Zealand", True, id="new_zealand"),
        pytest.param("Ireland", True, id="ireland"),
        pytest.param("Germany", False, id="germany"),
        pytest.param("Finland", False, id="finland"),  # live: the Scots "Philosopher's Stane"
        pytest.param("Japan", False, id="japan"),
    ],
)
def test_an_unlabelled_edition_published_outside_the_english_speaking_countries_is_not_picked(country, picked):
    edition = {**KINDLE, "country": {"name": country} if country else None}

    assert bool(_picked(HP_UK, "ebook", editions=[], unlabelled=[edition])) is picked


@pytest.mark.parametrize(
    ("fmt", "edition_format", "reading", "picked"),
    [
        # Live: Hardcover files the Russian Pottermore ebook (9781781109571; Pottermore
        # publishes no print) as "Read" with no format text, as it does most editions nobody
        # described. "Read" alone is therefore no evidence of a print edition.
        pytest.param("paperback", None, "Read", False, id="read_alone_is_not_a_print_edition"),
        pytest.param("hardcover", "", "Read", False, id="blank_format_text_and_read"),
        pytest.param("paperback", "Paperback", "Read", True, id="format_text_says_print"),
        pytest.param("paperback", "Hardcover", None, True, id="format_text_alone"),
        # "Ebook" and "Listened" are set by someone: the recorded book's ebook and audio
        # editions carry nothing else.
        pytest.param("ebook", None, "Ebook", True, id="ebook_alone"),
        pytest.param("audiobook", None, "Listened", True, id="listened_alone"),
        pytest.param("ebook", None, "Read", False, id="another_medium"),
    ],
)
def test_an_unlabelled_print_edition_needs_format_text_that_says_so(fmt, edition_format, reading, picked):
    edition = _edition("9781408855652", edition_format, reading=reading, title=HP_UK, pages=223)

    assert bool(_picked(HP_UK, fmt, editions=[], unlabelled=[edition])) is picked


def test_an_edition_labelled_english_may_still_rest_on_its_reading_format():
    # As before #304: the rule above is for editions with no language only.
    labelled = _edition("9781408855652", None, reading="Read", language="en", title=HP_UK, pages=223)

    assert _picked(HP_UK, "paperback", editions=[labelled], unlabelled=[]) == labelled


def test_an_unlabelled_edition_with_no_isbn_is_picked_for_its_own_details():
    no_isbn = _edition(None, "Kindle Edition", reading="Ebook", title=HP_UK, pages=258, date="2017-09-05")

    assert _picked(HP_UK, "ebook", editions=[], unlabelled=[no_isbn]) == no_isbn


def test_known_residual_a_translation_that_keeps_the_title_and_says_nothing_else_is_picked():
    """Review of PR #318, case A1. No language, no country, no language bracket, and no ISBN
    (or one in an English group): nothing in the record says it is a translation, and it is
    taken when the book has no English-labelled edition in the medium."""
    translation = _edition(None, None, reading="Ebook", title="Eragon", pages=736, date="2011-09-12", users=3)

    assert _picked("Eragon", "ebook", editions=[], unlabelled=[translation], title="Eragon") == translation


@pytest.mark.parametrize(
    "title",
    [
        "Cinder (Luna-Chroniken, Band 1)",
        "Cinder (Chroniques lunaires)",
        "Cinder (Crónicas lunares 1)",
    ],
)
def test_known_residual_a_translations_own_series_name_in_a_bracket_still_passes(title):
    """Review of PR #318. The bracket names no language, only the series as the translation
    calls it, and the title comparison drops a trailing bracket. With no language, country or
    ISBN on the edition nothing says it is a translation."""
    translation = _edition(None, None, reading="Ebook", title=title, pages=420)

    assert _picked("Cinder", "ebook", editions=[], unlabelled=[translation], title="Cinder") == translation


@pytest.mark.parametrize(
    ("title", "names_it"),
    [
        ("Spanish Lessons (Spanish Edition)", True),
        ("The Polish Officer (Polish Edition)", True),
        ("Dune (Japanese Edition) (Vol. 1)", True),
        ("Dune (German translation by X)", True),
        ("French Lessons [French-language edition]", True),
        # A language's name alone counts only in the LAST bracket, and only alone.
        ("Dune (French)", True),
        ("Dune (French) (Abridged)", False),
        ("Dune (French Flaps)", False),
        ("French (Dune)", False),
        ("The English Patient (Movie Tie-In Edition)", False),
        ("Spanish Lessons (Large Print Edition)", False),
        ("Dune (Latin American Edition)", False),
        ("Dune German Edition", False),
        ("Dune (English)", False),
        (None, False),
    ],
)
def test_names_another_language(title, names_it):
    assert record_guard.names_another_language(title) is names_it


# --- a fallback only: an English-labelled candidate decides as it did before ------------------

_L_EBOOK_NO_ISBN = _edition(
    None, "ebook", reading="Ebook", language="en", title=HP_UK, pages=503, users=900, country=USA
)
_L_EBOOK = _edition("9781781100219", "ebook", reading="Ebook", language="en", title=HP_UK, users=1)
_L_HARDCOVER = _edition("9780747532743", "Hardcover", language="en", title=HP_UK, pages=223, users=5)
_L_AUDIO_NO_ISBN = _edition(None, "Audiobook", reading="Listened", language="en", title=HP_UK, seconds=59400, users=500)
_L_DRAMATISATION = _edition(
    "9781408882252",
    "Audio CD",
    reading="Listened",
    language="en",
    title=f"{HP_UK}: A BBC Radio Full-Cast Dramatisation",
)
_U_EBOOK = _edition("9781234567897", None, reading="Ebook", title=HP_UK, pages=736, date="2011-09-12", users=1)
_U_EBOOK_POPULAR = {**KINDLE, "users_count": 900, "country": {"name": USA}}
_U_PAPERBACK = _edition("9781408855652", "Paperback", title=HP_UK, pages=352, users=800, country=USA)
_U_AUDIO = _edition("9781234567897", "Audio CD", reading="Listened", title=HP_UK, seconds=71000, users=1)


@pytest.mark.parametrize(
    ("fmt", "labelled", "unlabelled", "isbn", "expected"),
    [
        # Case A2: 900 users and no ISBN, against one user and a 978-1 ISBN.
        pytest.param("ebook", [_L_EBOOK_NO_ISBN], [_U_EBOOK], None, _L_EBOOK_NO_ISBN, id="labelled_without_isbn"),
        pytest.param("ebook", [_L_EBOOK], [_U_EBOOK_POPULAR], None, _L_EBOOK, id="unlabelled_more_used"),
        pytest.param("paperback", [_L_HARDCOVER], [_U_PAPERBACK], None, _L_HARDCOVER, id="unlabelled_exact_format"),
        # Case A4.
        pytest.param("audiobook", [_L_AUDIO_NO_ISBN], [_U_AUDIO], None, _L_AUDIO_NO_ISBN, id="audio_without_isbn"),
        pytest.param("audiobook", [_L_DRAMATISATION], [_U_AUDIO], None, _L_DRAMATISATION, id="only_a_production"),
        pytest.param("ebook", [_L_EBOOK], [KINDLE], "9781781109519", _L_EBOOK, id="isbn_asked_for_is_unlabelled"),
        pytest.param(
            "ebook", [_L_EBOOK_NO_ISBN, _L_EBOOK, _L_HARDCOVER], [_U_EBOOK, KINDLE], None, _L_EBOOK, id="several"
        ),
    ],
)
def test_the_pick_is_unchanged_whenever_an_english_labelled_candidate_exists(fmt, labelled, unlabelled, isbn, expected):
    with_unlabelled = _picked(HP_UK, fmt, editions=labelled, unlabelled=unlabelled, isbn=isbn)
    as_before = md_scout.HardcoverScout._pick_edition(
        _book(editions=labelled, unlabelled=None, title=HP_UK), fmt, HP_UK, isbn=isbn
    )

    assert with_unlabelled is as_before is expected


@pytest.mark.parametrize(
    ("fmt", "labelled"),
    [
        pytest.param("ebook", [_L_HARDCOVER], id="labelled_only_in_another_medium"),
        pytest.param(
            "ebook",
            [_edition("9780545162074", "ebook", reading="Ebook", language="en", title=f"{HP_UK}: Boxed Set")],
            id="labelled_only_as_a_boxed_set",
        ),
        pytest.param("ebook", [], id="no_labelled_edition"),
    ],
)
def test_an_unlabelled_edition_is_looked_at_when_no_english_labelled_one_fits(fmt, labelled):
    assert _picked(HP_UK, fmt, editions=labelled, unlabelled=[KINDLE]) is KINDLE


# --- among unlabelled editions -----------------------------------------------------------------


def test_among_unlabelled_editions_the_more_used_one_wins_over_one_with_the_exact_format_text():
    """Review of PR #318, case A3: every audio edition of the book is unlabelled. The reading
    500 people use carries no format text; a two-user one says "Audiobook"."""
    most_used = _edition(None, None, reading="Listened", title="Eragon", seconds=59400, date="2003-08-26", users=500)
    exact_format = _edition(None, "Audiobook", reading="Listened", title="Eragon", seconds=71000, users=2)

    for order in ([most_used, exact_format], [exact_format, most_used]):
        assert _picked("Eragon", "audiobook", editions=[], unlabelled=order, title="Eragon") is most_used


def test_among_unlabelled_editions_one_with_an_isbn_still_comes_first():
    no_isbn = _edition(None, "Kindle Edition", reading="Ebook", title=HP_UK, pages=300, users=50)

    assert _picked(HP_UK, "ebook", editions=[], unlabelled=[no_isbn, KINDLE]) is KINDLE


def test_among_unlabelled_editions_the_isbn_asked_for_selects_its_edition():
    other = _edition("9781408855652", "ebook", reading="Ebook", title=HP_UK, users=900, country=USA)

    assert _picked(HP_UK, "ebook", editions=[], unlabelled=[other, KINDLE], isbn="9781781109519") is KINDLE


def test_a_boxed_set_with_no_language_is_still_skipped():
    boxed = _edition("9780545162074", "Paperback", title="Harry Potter Paperback Boxed Set: Books 1-7", users=900)

    assert _picked(HP_UK, "paperback", editions=[], unlabelled=[boxed]) == {}


# --- an unlabelled audio edition, selected: the narrator path -----------------------------------


def _credited(edition: dict, *names: str) -> dict:
    credits = [{"author": {"name": AUTHOR}, "contribution": "Author"}]
    credits += [{"author": {"name": name}, "contribution": "Narrator"} for name in names]
    return {**edition, "contributions": credits}


def test_a_selected_unlabelled_audio_edition_gives_its_own_narrators_length_and_provenance(monkeypatch):
    reading = _credited(
        _edition("9781705021576", None, reading="Listened", seconds=43080, date="2025-07-01", users=9), "Ada Reader"
    )
    scout, _recorder = _scout(
        monkeypatch, _book(editions=[PAPERBACK], unlabelled=[EBOOK, reading]) | {"audio_editions": [reading]}
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook", edition_only=True)

    assert record["narrator_names"] == ["Ada Reader"]
    assert record["narrators_from"] == md_scout.SELECTED_EDITION
    assert record["selected_is_unlabelled"] is True
    assert (record["isbn_13"], record["selected_edition_isbn"]) == ("9781705021576", "9781705021576")
    assert (record["audio_minutes"], record["publication_date"], record["page_count"]) == (718, "2025-07-01", None)
    assert (record["selected_by_isbn"], record["selected_is_production"]) == (False, False)
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]


def test_a_selected_english_labelled_audio_edition_is_not_marked_unlabelled(monkeypatch):
    labelled = _credited(
        _edition("9781705021576", "Audiobook", reading="Listened", language="en", seconds=43080), "Ada Reader"
    )
    scout, _recorder = _scout(
        monkeypatch, _book(editions=[labelled], unlabelled=[AUDIO]) | {"audio_editions": [labelled]}
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert (record["narrator_names"], record["selected_is_unlabelled"]) == (["Ada Reader"], False)


# --- a stored fallback leaves a line ------------------------------------------------------------


def test_an_unlabelled_pick_writes_one_warning_with_the_title_format_and_isbn(monkeypatch, caplog):
    scout, _recorder = _scout(monkeypatch, BARGAIN)
    caplog.set_level("WARNING", logger=md_scout.__name__)

    scout.search(TITLE, AUTHOR, format="ebook", edition_only=True)

    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1
    assert TITLE in lines[0] and "ebook" in lines[0] and "9781966921097" in lines[0] and "no language" in lines[0]
    assert "replayed" not in lines[0]  # the API key never reaches the log


@pytest.mark.parametrize("fmt", ["paperback", "hardcover"], ids=["labelled_pick", "no_pick"])
def test_a_labelled_pick_or_no_pick_writes_no_such_line(monkeypatch, caplog, fmt):
    book = _book(editions=[PAPERBACK] if fmt == "paperback" else [], unlabelled=[EBOOK])
    scout, _recorder = _scout(monkeypatch, book)
    caplog.set_level("WARNING", logger=md_scout.__name__)

    scout.search(TITLE, AUTHOR, format=fmt)

    assert [record.getMessage() for record in caplog.records] == []


# --- another edition's narrator: the same rule for an edition with no language ------------------


def _audio(
    title: str, *narrators: str, users: int, country: str | None = None, isbn: str | None = None, **more
) -> dict:
    return _credited(
        _edition(isbn, None, reading="Listened", title=title, users=users, country=country, **more), *narrators
    )


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(
            _audio("Dune (German Edition)", "Simon Jäger", users=50, country="Germany"), id="bracket_and_country"
        ),
        pytest.param(_audio("Dune", "Simon Jäger", users=50, country="Germany"), id="country"),
        pytest.param(_audio("Dune (German)", "Simon Jäger", users=50), id="language_bracket"),
        pytest.param(_audio("Der Wüstenplanet", "Simon Jäger", users=50), id="another_title"),
        pytest.param(_audio("Dune", "Simon Jäger", users=50, isbn="9783837108927"), id="isbn_of_another_group"),
    ],
)
def test_a_narrator_is_not_borrowed_from_an_unlabelled_edition_the_picker_would_refuse(monkeypatch, other):
    """Review of PR #318 (the rule predates it): the selected reading credits nobody, and
    the most-used other audio edition is an unlabelled translation."""
    reading = _audio("Dune", users=3, seconds=75600)
    english = _audio("Dune", "Scott Brick", users=2)
    book = {
        **_book(editions=[], unlabelled=[reading, other], title="Dune"),
        "audio_editions": [other, reading, english],
    }
    scout = md_scout.HardcoverScout(api_key="replayed")

    record = scout._book_to_metadata(book, "audiobook", asked="Dune", edition_only=True)

    assert record["audio_minutes"] == 1260  # the plain reading is selected
    assert (record["narrator_names"], record["narrators_from"]) == (["Scott Brick"], md_scout.OTHER_EDITION)

    # With no English reading to borrow from there is no narrator, not the translation's.
    book["audio_editions"] = [other, reading]
    record = scout._book_to_metadata(book, "audiobook", asked="Dune", edition_only=True)
    assert (record["narrator_names"], record["narrators_from"]) == ([], None)


def test_an_edition_labelled_english_still_lends_its_narrator_whatever_its_country(monkeypatch):
    # As before: the rule above is for editions with no language only.
    reading = _audio("Dune", users=3, seconds=75600)
    labelled = {**_audio("Dune", "Scott Brick", users=2, country="Germany"), "language": {"code2": "en"}}
    book = {**_book(editions=[], unlabelled=[reading], title="Dune"), "audio_editions": [labelled]}

    record = md_scout.HardcoverScout(api_key="replayed")._book_to_metadata(book, "audiobook", asked="Dune")

    assert (record["narrator_names"], record["narrators_from"]) == (["Scott Brick"], md_scout.OTHER_EDITION)


def test_the_audio_editions_part_asks_for_what_that_rule_reads(monkeypatch):
    scout, recorder = _scout(monkeypatch, {**BARGAIN, "audio_editions": [AUDIO]})

    scout.search(TITLE, AUTHOR, format="audiobook")

    query = _squeezed(recorder.requests[1]["query"])
    audio_part = query[query.index("audio_editions: editions(") :]
    audio_part = audio_part[: audio_part.index("}") + 400]
    for field in ("title", "isbn_13", "edition_format", "users_count", "country { name }", "language { code2 }"):
        assert field in audio_part
