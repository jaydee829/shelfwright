"""GH #304: HardcoverScout also reads a book's editions whose language is not set.

Hardcover leaves `language` empty on many editions. The book query asked only for editions
labelled English, so the picker never saw the others: asked for the ebook of "A Bargain So
Bloody", it was handed one edition (the paperback), returned no ISBN, and the book's own page
count (the paperback's 497) was stored on the ebook edition.

The response shapes follow what Hardcover answered on 2026-12-24 for that book (id 1891379)
and for the unlabelled editions of "Harry Potter and the Philosopher's Stone" (id 328491):
field names, formats, ISBNs and titles as sent, trimmed to the fields the scout reads."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout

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


@pytest.mark.parametrize(("edition_only", "pages"), [(False, 497), (True, None)])
def test_with_no_edition_in_the_medium_only_a_new_works_record_takes_the_books_page_count(
    monkeypatch, edition_only, pages
):
    scout, _recorder = _scout(monkeypatch, _book(editions=[PAPERBACK], unlabelled=[AUDIO]))

    record = scout.search(TITLE, AUTHOR, format="ebook", edition_only=edition_only)

    assert (record["isbn_13"], record["publication_date"], record["audio_minutes"]) == (None, None, None)
    assert record["page_count"] == pages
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
RUSSIAN = _edition("9781781109571", None, title="Гарри поттер и философский камень", users=4)
GERMAN = _edition("9780685360958", None, title="Harry Potter und der Stein der Weisen", date="2001-01-01")
FRENCH = _edition("9781547904778", None, title="Harry Potter à l'école des sorciers", date="1997-06-26", users=1)
PORTUGUESE = _edition("9786555324013", None, title="Harry Potter e a Pedra Filosofal", pages=224, users=1)
SCOTS = _edition("9781785301544", "Paperback", title="Harry Potter and the Philosopher's Stane", pages=320)
UNTITLED = _edition("9780000000019", None, title="", country=USA)
KINDLE = _edition(
    "9781781109519", "Kindle Edition", reading="Ebook", title=HP_UK, pages=258, date="2017-09-05", users=4
)


def _picked(asked: str, fmt: str, *, editions: list[dict], unlabelled: list[dict], title: str = HP_UK) -> dict:
    book = _book(editions=editions, unlabelled=unlabelled, title=title, pages=309)
    return md_scout.HardcoverScout._pick_edition(book, fmt, asked)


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

    # Nothing of it arrives: not its ISBN, and not its pages or date either.
    book = _book(editions=[], unlabelled=[translation], title=HP_UK, pages=309)
    record = md_scout.HardcoverScout(api_key="replayed")._book_to_metadata(
        book, "paperback", asked=HP_US, edition_only=True
    )
    assert (record["isbn_13"], record["page_count"], record["publication_date"]) == (None, None, None)


def test_an_unlabelled_edition_with_the_books_title_and_an_isbn_of_another_language_group_is_not_picked():
    # A translation that keeps the title ("Dune" is "Dune" in many languages): its own ISBN
    # says where it was registered. Without this its pages and date would arrive ISBN-less.
    kept_title = _edition("9783453317178", "Paperback", title=HP_UK, pages=335, date="2010-01-01", users=50)

    assert _picked(HP_UK, "paperback", editions=[], unlabelled=[kept_title]) == {}


@pytest.mark.parametrize(
    ("asked", "edition_title"),
    [
        pytest.param(HP_UK, HP_UK, id="the_title_asked_for"),
        pytest.param(HP_US, HP_UK, id="the_books_own_title_when_asked_by_another"),
        pytest.param(f"{HP_UK} (Harry Potter, #1)", HP_UK, id="asked_with_a_series_label"),
        pytest.param(HP_US, "Harry Potter and the Sorcerer’s Stone Illustrated Edition", id="an_edition_label"),
        pytest.param(HP_UK, "harry potter and the philosophers stone", id="case_and_punctuation"),
    ],
)
def test_an_unlabelled_edition_that_names_the_book_is_picked(asked, edition_title):
    edition = {**KINDLE, "title": edition_title}

    assert _picked(asked, "ebook", editions=[], unlabelled=[edition]).get("isbn_13") == "9781781109519"


def test_an_unlabelled_edition_with_no_isbn_is_picked_for_its_own_details():
    no_isbn = _edition(None, "Kindle Edition", reading="Ebook", title=HP_UK, pages=258, date="2017-09-05")

    assert _picked(HP_UK, "ebook", editions=[], unlabelled=[no_isbn]) == no_isbn


def test_an_edition_labelled_english_wins_over_an_unlabelled_one_when_both_have_an_isbn():
    labelled = _edition("9781781100219", "ebook", reading="Ebook", language="en", title=HP_UK, users=1)
    more_used = {**KINDLE, "users_count": 900, "country": {"name": USA}}

    picked = _picked(HP_UK, "Kindle Edition", editions=[labelled], unlabelled=[more_used])

    assert picked["isbn_13"] == "9781781100219"


def test_an_unlabelled_edition_with_an_isbn_wins_over_a_labelled_one_without():
    # "One with an ISBN first" (ADR-075) still leads: live, Cinder's default ebook has none.
    labelled = _edition(None, "ebook", reading="Ebook", language="en", title=HP_UK, users=900)

    assert _picked(HP_UK, "ebook", editions=[labelled], unlabelled=[KINDLE])["isbn_13"] == "9781781109519"


def test_an_isbn_asked_for_selects_the_unlabelled_edition_that_has_it():
    labelled = _edition("9781781100219", "ebook", reading="Ebook", language="en", title=HP_UK, users=900)
    book = _book(editions=[labelled], unlabelled=[KINDLE], title=HP_UK)

    picked = md_scout.HardcoverScout._pick_edition(book, "ebook", HP_UK, isbn="9781781109519")

    assert picked["isbn_13"] == "9781781109519"


def test_a_boxed_set_with_no_language_is_still_skipped():
    boxed = _edition("9780545162074", "Paperback", title="Harry Potter Paperback Boxed Set: Books 1-7", users=900)

    assert _picked(HP_UK, "paperback", editions=[], unlabelled=[boxed]) == {}
