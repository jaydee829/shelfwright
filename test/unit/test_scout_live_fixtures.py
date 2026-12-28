"""GH #145: the fast scouts replayed against responses recorded from the live APIs.

test/data/scout_live/*.json hold what Hardcover and Google Books answered on 2026-12-11 for
titles that went wrong in production or in review, trimmed to the fields the scouts read
(descriptions and tags cut, no request headers, no keys). Each file lists one scout's
responses in the order it asked for them; Hardcover's second search (title and author, GH
#230), where a lookup makes one, was recorded on 2026-12-25 as `hardcover_author_search`. The tests pin which record each scout picks from
those answers, what the record guard makes of it and what the merge would store, so the field
names the code relies on (`series_names`, `featured_series_position`, `alternative_titles`,
edition `language` and `reading_format`, Google's `saleInfo.isEbook`) are checked against real
data. They do not show what the sources answer today: scripts/scout_smoke.py does."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import record_guard

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "scout_live"
NAMES = sorted(path.stem for path in FIXTURES.glob("*.json"))
ACCEPT = None


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


# GH #230: Hardcover's second search (title and author, by readers). Recorded on 2026-12-25 as
# `hardcover_author_search` for the fixtures whose first page does not hold the book by its
# own title and author; a fixture without one is answered with no hits (only the Cinder
# canary asked under a publisher's name gets there).
NO_HITS = {"data": {"search": {"results": {"hits": []}}}}


def _replay(scout: md_scout.APIScout, responses: list, author_search: dict | None = None) -> md_scout.APIScout:
    queue = list(responses)

    def answer(method, url, **kwargs):
        query = (kwargs.get("json") or {}).get("query") or ""
        if 'sort: "users_count:desc"' in query:
            return author_search["answer"] if author_search else NO_HITS
        return queue.pop(0)

    scout._make_request = answer
    return scout


def _scouts(fixture: dict) -> tuple[md_scout.HardcoverScout, md_scout.GoogleBooksScout]:
    return (
        _replay(
            md_scout.HardcoverScout(api_key="replayed"),
            fixture["hardcover_responses"],
            fixture.get("hardcover_author_search"),
        ),
        _replay(md_scout.GoogleBooksScout(api_key="replayed"), fixture["google_responses"]),
    )


def test_the_recorded_titles_are_the_ones_these_tests_expect():
    assert NAMES == [
        "babel_an_arcane_history",
        "beware_of_chicken_2",
        "cinder_the_lunar_chronicles_1",
        "dungeon_crawler_carl",
        "dungeon_crawler_carl_book_4",
        "harry_potter_and_the_sorcerer_s_stone",
        "the_hobbit",
        "the_shadow_of_the_gods",
    ]


@pytest.mark.parametrize("name", NAMES)
def test_fixture_holds_no_credentials(name):
    text = (FIXTURES / f"{name}.json").read_text(encoding="utf-8").lower()

    assert "bearer" not in text and "authorization" not in text and "api_key" not in text and "key=" not in text


@pytest.mark.parametrize("name", NAMES)
def test_the_fields_the_scouts_read_are_in_the_live_responses(name):
    fixture = _fixture(name)
    search, book = fixture["hardcover_responses"]
    hits = search["data"]["search"]["results"]["hits"]
    assert hits
    for hit in hits:
        assert {"id", "title", "author_names", "series_names", "alternative_titles", "compilation"} <= set(
            hit["document"]
        )
        # Absent (not null) on a hit that is in no series: seen live, so the code reads it with .get.
        assert isinstance(hit["document"].get("featured_series_position"), int | float | type(None))
        assert isinstance(hit["document"]["series_names"], list)
    editions = book["data"]["books"][0]["editions"]
    assert editions
    for edition in editions:
        assert edition["language"] == {"code2": "en"}  # the query's filter held
        assert {"title", "isbn_13", "edition_format", "pages", "users_count", "reading_format"} <= set(edition)
    for item in fixture["google_responses"][0]["items"]:
        assert item["volumeInfo"]["language"] == "en"
        assert item["saleInfo"]["isEbook"] in (True, False)


# name -> (Hardcover: title picked, ISBN, verdict), (Google Books: title picked, ISBN, verdict), (merged ISBN, pages)
EXPECTED = {
    "cinder_the_lunar_chronicles_1": (
        ("Cinder", "9781466800113", ACCEPT),
        ("Cinder", "9781466800113", ACCEPT),
        ("9781466800113", 400),
    ),
    "harry_potter_and_the_sorcerer_s_stone": (
        ("Harry Potter and the Philosopher's Stone", "9781781100271", ACCEPT),
        ("Harry Potter and the Sorcerer's Stone", "", ACCEPT),
        ("9781781100271", 271),
    ),
    "babel_an_arcane_history": (
        (
            "Babel, or The Necessity of Violence: An Arcane History of the Oxford Translators' Revolution",
            "9780063021440",
            ACCEPT,
        ),
        ("Babel", "", ACCEPT),
        ("9780063021440", 557),
    ),
    "the_hobbit": (
        ("The Hobbit, or There and Back Again", "9780544115552", ACCEPT),
        ("The Hobbit", "", ACCEPT),
        ("9780544115552", 322),
    ),
    "dungeon_crawler_carl_book_4": (
        ("The Gate of the Feral Gods", None, ACCEPT),
        (
            "Dungeon Crawler Carl Complete Collection (8 Hardcover Books) - Dungeon Crawler Carl, Carl's Doomsday Scenario, "
            "Dungeon Anarchist's Cookbook, Gate of the Feral Gods, Butcher's Masquerade & More",
            "",
            "title:",
        ),
        (None, 586),
    ),
    "beware_of_chicken_2": (
        ("Beware of Chicken 2", "9781039415713", ACCEPT),
        ("Beware of Chicken 2", "", ACCEPT),
        ("9781039415713", 525),
    ),
    "dungeon_crawler_carl": (
        ("Dungeon Crawler Carl", "9798232923594", ACCEPT),
        ("Dungeon Crawler Carl", "", ACCEPT),
        ("9798232923594", 446),
    ),
    "the_shadow_of_the_gods": (
        ("The Shadow of the Gods", "9780316539876", ACCEPT),
        ("The Shadow of the Gods", "9780316539876", ACCEPT),
        ("9780316539876", 529),
    ),
}


@pytest.mark.parametrize("name", NAMES)
def test_replayed_scouts_pick_the_book_and_the_guard_agrees(name):
    fixture = _fixture(name)
    asked = fixture["asked"]
    expected_hardcover, expected_google, _merged = EXPECTED[name]

    for scout, (title, isbn, verdict) in zip(_scouts(fixture), (expected_hardcover, expected_google), strict=True):
        record = scout.search(asked["title"], asked["author"], format=asked["format"])
        refusal = record_guard.judge_record(record, title=asked["title"], author=asked["author"])

        assert (record["title"], record["isbn_13"]) == (title, isbn)
        assert (refusal is None) if verdict is ACCEPT else (refusal or "").startswith(verdict)


@pytest.mark.parametrize("name", NAMES)
def test_replayed_merge_stores_an_english_edition_of_the_format_asked_for(name):
    fixture = _fixture(name)
    asked = fixture["asked"]
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(_scouts(fixture), start=1):
        manager.register_scout(scout, priority=priority)

    merged = manager.enrich(asked["title"], asked["author"], format=asked["format"])

    assert (merged.get("isbn_13"), merged["page_count"]) == EXPECTED[name][2]
    assert merged["contributors"][0] == {"name": asked["author"], "role": "Author"}
    assert not {"direct_candidate", "series_names", "series_position", "alternative_titles", "compilation"} & set(
        merged
    )


@pytest.mark.parametrize(
    ("name", "query"),
    [
        pytest.param("cinder_the_lunar_chronicles_1", "Cinder", id="goodreads_parenthetical_dropped"),
        pytest.param("babel_an_arcane_history", "Babel: An Arcane History", id="real_subtitle_kept"),
    ],
)
def test_the_search_query_is_the_title_without_its_series_parenthetical(name, query):
    fixture = _fixture(name)
    asked = fixture["asked"]
    hardcover, google = _scouts(fixture)
    sent = {}

    def spy_hardcover(method, url, **kwargs):
        sent.setdefault("hardcover", kwargs["json"]["variables"].get("q"))
        return fixture["hardcover_responses"][0 if "q" in kwargs["json"]["variables"] else 1]

    def spy_google(method, url, **kwargs):
        sent["google"] = kwargs["params"]["q"]
        return fixture["google_responses"][0]

    hardcover._make_request, google._make_request = spy_hardcover, spy_google
    hardcover.search(asked["title"], asked["author"], format="ebook")
    google.search(asked["title"], asked["author"], format="ebook")

    assert sent == {"hardcover": query, "google": f"intitle:{query} inauthor:{asked['author']}"}


@pytest.mark.parametrize(
    ("fmt", "isbn", "edition_format"),
    [
        pytest.param("ebook", "9781466800113", "ebook", id="ebook"),
        pytest.param("Kindle", "9781466800113", "ebook", id="kindle_is_an_ebook"),
        pytest.param("Paperback", "9781250007209", "Paperback", id="paperback"),
        pytest.param("Hardcover", "9780312641894", "Hardcover", id="hardcover"),
        pytest.param("audiobook", "9781427215000", "Audio CD", id="audiobook"),
        pytest.param("Web Novel", None, None, id="a_format_that_is_no_medium"),
    ],
)
def test_hardcover_edition_follows_the_format_asked_for(fmt, isbn, edition_format):
    """Cinder's recorded English editions: the ISBN stored is the asked-for medium's."""
    fixture = _fixture("cinder_the_lunar_chronicles_1")
    hardcover, _google = _scouts(fixture)

    record = hardcover.search("Cinder", "Marissa Meyer", format=fmt)

    assert (record["isbn_13"], record["edition_format"]) == (isbn, edition_format)


@pytest.mark.parametrize(
    ("fmt", "isbn"),
    [
        pytest.param("ebook", "9781466800113", id="the_ebook_volume_for_an_ebook"),
        pytest.param("Paperback", "", id="an_ebook_volume_gives_no_isbn_to_a_paperback"),
        pytest.param("audiobook", "", id="never_for_an_audiobook"),
    ],
)
def test_google_books_isbn_only_for_the_volumes_own_medium(fmt, isbn):
    fixture = _fixture("cinder_the_lunar_chronicles_1")
    _hardcover, google = _scouts(fixture)

    record = google.search("Cinder (The Lunar Chronicles, #1)", "Marissa Meyer", format=fmt)

    assert (record["title"], record["isbn_13"]) == ("Cinder", isbn)
    assert record["page_count"] == 400  # the rest of the record does not depend on the format


@pytest.mark.parametrize(
    ("fmt", "pages"),
    [
        pytest.param("ebook", 400, id="the_ebook_volumes_count_for_an_ebook"),
        pytest.param("Paperback", None, id="not_for_a_paperback"),
        pytest.param("audiobook", None, id="never_for_an_audiobook"),
    ],
)
def test_google_books_gives_the_fill_of_an_existing_edition_only_its_own_mediums_page_count(fmt, pages):
    """GH #304: the completion pass fills ONE edition that already exists. A page count from
    a volume of another medium describes another edition, and any stored detail takes the
    edition out of the sweep's `empty` class for good."""
    fixture = _fixture("cinder_the_lunar_chronicles_1")
    _hardcover, google = _scouts(fixture)

    record = google.search("Cinder (The Lunar Chronicles, #1)", "Marissa Meyer", format=fmt, edition_only=True)

    assert (record["title"], record["page_count"]) == ("Cinder", pages)
    # The rest of the record describes the work and does not depend on the format.
    assert record["contributors"] == [{"name": "Marissa Meyer", "role": "Author"}]
    assert record["google_id"]


class _AudiobookModel(md_scout.BaseScout):
    """Stands in for DirectKnowledgeScout: a model's narrator and length, no title to judge."""

    def search(self, title, author, **kwargs):
        return {"narrator_names": ["Rebecca Soler"], "audio_minutes": 606}


def _cinder_audiobook(author: str, sent: list | None = None) -> dict:
    hardcover, _google = _scouts(_fixture("cinder_the_lunar_chronicles_1"))
    if sent is not None:
        inner = hardcover._make_request

        def recorded(method, url, **kwargs):
            sent.append(kwargs["json"])
            return inner(method, url, **kwargs)

        hardcover._make_request = recorded
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(_AudiobookModel(), priority=4)
    return manager.enrich("Cinder (The Lunar Chronicles, #1)", author, format="audiobook")


def test_asked_under_a_credit_hardcover_does_not_list_its_whole_record_is_refused(caplog):
    """GH #304, the Cinder canary. The work is also credited to "Perfection Learning
    Corporation" (a publisher). Asked under that name, Hardcover's title search finds
    Marissa Meyer's book, and no record of it may reach the merge: no ISBN and no date, only
    the model's narrator and length. Since GH #230 the scout itself declines a hit that lists
    other contributors only (the guard would refuse it whole), so the book is not even
    fetched."""
    caplog.set_level("WARNING", logger=md_scout.__name__)

    sent: list[dict] = []
    merged = _cinder_audiobook("Perfection Learning Corporation", sent)

    # Hardcover was asked (the title, then the title and the credit) and fetched no book.
    assert [body["variables"] for body in sent] == [{"q": "Cinder"}, {"q": "Cinder Perfection Learning Corporation"}]
    assert merged["source_priority"] == ["_AudiobookModel"]
    assert "isbn_13" not in merged and "publication_date" not in merged and "page_count" not in merged
    assert (merged["audio_minutes"], merged["narrator_names"]) == (606, ["Rebecca Soler"])
    assert "HardcoverScout record discarded" not in caplog.text  # no record came back to discard

    as_the_author = _cinder_audiobook("Marissa Meyer")

    assert as_the_author["source_priority"] == ["HardcoverScout", "_AudiobookModel"]
    assert (as_the_author["isbn_13"], as_the_author["publication_date"]) == ("9781427215000", "2012-01-01")


def _support(scout: md_scout.APIScout, author: str, *, fmt: str = "audiobook") -> list[tuple[int, str]]:
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)
    title = "Cinder (The Lunar Chronicles, #1)"
    return manager.supporting(manager.collect(title, author, fmt, catalog=True), title=title, author=author)


def test_hardcover_stands_behind_the_author_and_not_behind_the_publisher():
    """GH #304: what the completion pass counts to choose among a work's Author credits."""
    fixture = _fixture("cinder_the_lunar_chronicles_1")

    assert _support(_scouts(fixture)[0], "Marissa Meyer") == [(0, "HardcoverScout")]
    assert _support(_scouts(fixture)[0], "Perfection Learning Corporation") == []


def test_one_catalog_source_can_stand_behind_a_wrong_credit():
    """Recorded live: Google Books lists a "Cinder" volume whose only author is "Perfection
    Learning Corporation". Asked under that name it is accepted as the book, so one catalog
    source does not prove a credit: the completion pass asks for two."""
    fixture = _fixture("cinder_the_lunar_chronicles_1")

    assert _support(_scouts(fixture)[1], "Perfection Learning Corporation") == [(0, "GoogleBooksScout")]
    assert _support(_scouts(fixture)[1], "Marissa Meyer") == [(0, "GoogleBooksScout")]


def test_an_isbn_of_another_language_group_is_not_stored_even_from_an_edition_labelled_english():
    """Recorded live: Hardcover files 9783748087328 (978-3, the German-language group) under
    an edition of Dungeon Crawler Carl it labels English, US and Audible, with 181 users.
    Asked for the audiobook, the scout stored it."""
    fixture = _fixture("dungeon_crawler_carl")
    editions = fixture["hardcover_responses"][1]["data"]["books"][0]["editions"]
    mislabelled = next(e for e in editions if e["isbn_13"] == "9783748087328")
    assert (mislabelled["language"], mislabelled["edition_format"]) == ({"code2": "en"}, "Audible")
    hardcover, google = _scouts(fixture)
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(google, priority=2)

    merged = manager.enrich("Dungeon Crawler Carl", "Matt Dinniman", format="audiobook")

    assert merged["isbn_13"] == "9798228815889"  # the English-group audio edition's
    assert merged["source_priority"] == ["HardcoverScout", "GoogleBooksScout"]


@pytest.mark.parametrize(
    ("isbn", "expected"),
    [
        pytest.param("9780593135211", "9780593135211", id="978_0"),
        pytest.param("9781466800113", "9781466800113", id="978_1"),
        pytest.param("9798228815889", "9798228815889", id="979_8"),
        pytest.param("978-1-4668-0011-3", "9781466800113", id="hyphenated"),
        pytest.param("9783748087328", None, id="german_group"),
        pytest.param("9788379617746", None, id="polish_group"),
        pytest.param("9789635984381", None, id="hungarian_group"),
        pytest.param("2928377129521", None, id="not_an_isbn"),
        pytest.param("0593135210", None, id="isbn_10"),
        pytest.param("", None, id="blank"),
        pytest.param(None, None, id="none"),
        pytest.param(9780593135211, None, id="not_text"),
    ],
)
def test_english_isbn(isbn, expected):
    assert record_guard.english_isbn(isbn) == expected


@pytest.mark.parametrize(
    "catalog_record",
    [pytest.param(True, id="catalog_source"), pytest.param(False, id="llm_source")],
)
def test_the_merge_never_takes_an_isbn_of_another_language_group(catalog_record):
    """The backstop in ScoutManager.enrich, for any source and any medium."""

    class Source(md_scout.BaseScout):
        def search(self, title, author, **kwargs):
            return {
                "title": "Dungeon Crawler Carl",
                "contributors": [{"name": "Matt Dinniman", "role": "Author"}],
                "isbn_13": "9783748087328",
                "page_count": 450,
            }

    Source.catalog_record = catalog_record
    manager = md_scout.ScoutManager()
    manager.register_scout(Source(), priority=1)

    merged = manager.enrich("Dungeon Crawler Carl", "Matt Dinniman", format="audiobook")

    assert "isbn_13" not in merged
    assert merged["page_count"] == 450


def _edition(isbn, fmt, *, language="en", reading="Read", users=10, title="Cinder", country="United States of America"):
    return {
        "title": title,
        "isbn_13": isbn,
        "edition_format": fmt,
        "pages": 400,
        "users_count": users,
        "country": {"name": country},
        "language": {"code2": language} if language else None,
        "reading_format": {"format": reading},
    }


@pytest.mark.parametrize(
    ("editions", "fmt", "isbn"),
    [
        pytest.param(
            [_edition("9789635984381", "ebook", language="hu", users=900), _edition("9781466800113", "ebook")],
            "ebook",
            "9781466800113",
            id="a_translation_is_never_picked",
        ),
        pytest.param(
            [_edition("9789635984381", "ebook", language="hu")], "ebook", None, id="only_a_translation_means_blank"
        ),
        pytest.param([_edition("9781250007209", "Paperback")], "ebook", None, id="another_medium_means_blank"),
        pytest.param(
            [_edition(None, "Kindle", users=900), _edition("9781466800113", "ebook", users=3)],
            "ebook",
            "9781466800113",
            id="an_edition_with_an_isbn_first",
        ),
        pytest.param(
            [_edition("9780312641894", "Hardcover", users=900), _edition("9781250007209", "Paperback", users=3)],
            "Paperback",
            "9781250007209",
            id="exact_format_next",
        ),
        pytest.param(
            [
                _edition("9780141340135", "Paperback", country="Canada", users=900),
                _edition("9781250007209", "Paperback", users=3),
            ],
            "Paperback",
            "9781250007209",
            id="then_a_us_edition",
        ),
        pytest.param(
            [_edition("9781250007209", "Paperback", users=3), _edition("9780545551939", "Paperback", users=50)],
            "Paperback",
            "9780545551939",
            id="then_the_most_used",
        ),
        pytest.param(
            [
                _edition("9781250774071", "Hardcover", title="The Lunar Chronicles Boxed Set", users=900),
                _edition("9780312641894", "Hardcover"),
            ],
            "Hardcover",
            "9780312641894",
            id="a_boxed_set_edition_is_skipped",
        ),
        pytest.param([_edition(None, "Web Novel", users=900)], "Paperback", None, id="a_web_novel_is_no_print_edition"),
        pytest.param(
            [_edition("9781489394934", "Audiobook", reading="Read")],
            "audiobook",
            "9781489394934",
            id="format_text_beats_reading_format",
        ),
        pytest.param(
            [_edition("9781466800113", "ebook", language=None)],
            "ebook",
            "9781466800113",
            id="language_not_returned_trusts_the_query",
        ),
    ],
)
def test_pick_edition(editions, fmt, isbn):
    book = {"title": "Cinder", "editions": editions}

    assert md_scout.HardcoverScout._pick_edition(book, fmt, "Cinder").get("isbn_13") == isbn


def test_no_matching_edition_still_gives_the_books_own_page_count():
    book = {
        "title": "Cinder",
        "pages": 448,
        "release_date": "2012-01-03",
        "editions": [_edition("9789635984381", "Paperback", language="hu")],
    }

    record = md_scout.HardcoverScout(api_key="replayed")._book_to_metadata(book, "ebook", asked="Cinder")

    assert (record["isbn_13"], record["page_count"], record["publication_date"]) == (None, 448, None)
    assert record["original_publication_date"] == "2012-01-03"
