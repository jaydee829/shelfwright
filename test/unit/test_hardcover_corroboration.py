"""GH #230: Hardcover's record is checked against the other catalog sources'.

Seen live: asked for the novel "The Eye of the World" by Robert Jordan, Hardcover answered
with the first issue of its comic adaptation, which lists Robert Jordan AND Chuck Dixon and
carries comics genres; Google Books and Open Library both described the novel. The guard
accepts that record on its own, so `ScoutManager.corroborate` compares it with the other
sources' accepted records (`record_guard.contradiction`) and, when one contradicts it, asks
Hardcover for the book that holds that source's ISBN. The records here are invented in the
shapes the scouts return; the comic's and the novel's names and the novel's ISBN are the
live ones."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import record_guard
from agentic_librarian.scouts.errors import RequiredSourceUnavailableError, SourceUnavailableError

TITLE = "The Eye of the World"
AUTHOR = "Robert Jordan"
NOVEL_ISBN = "9780812511819"


def _people(*names: str) -> list[dict]:
    return [{"name": name, "role": "Author"} for name in names]


COMIC = {
    "title": "Robert Jordan's Wheel of Time: Eye of the World #1",
    "alternative_titles": ["The Eye of the World: Book One of The Wheel of Time"],
    "contributors": _people("Robert Jordan", "Chuck Dixon"),
    "genres": {"fantasy", "comics", "comics-graphic-novels"},
    "isbn_13": "9781613770009",
    "direct_candidate": True,
    "hardcover_book_id": 706485,
}
NOVEL_HARDCOVER = {
    "title": "The Eye of the World",
    "contributors": _people("Robert Jordan"),
    "genres": {"fantasy", "epic-fantasy"},
    "isbn_13": NOVEL_ISBN,
    "direct_candidate": True,
    "hardcover_book_id": 77104,
    "found_by_isbn": NOVEL_ISBN,
}
NOVEL_GOOGLE = {
    "title": "The Eye of the World",
    "subtitle": "Book One of The Wheel of Time",
    "contributors": _people("Robert Jordan"),
    "genres": ["Fiction"],
    "isbn_13": NOVEL_ISBN,
    "direct_candidate": True,
}


class Hardcover(md_scout.HardcoverScout):
    """The real class (`corroborate` looks for it) with both lookups replaced."""

    def __init__(self, record: dict, by_isbn: dict | Exception | None = None) -> None:
        super().__init__(api_key="replayed")
        self.source_name = "HardcoverScout"
        self.record, self.by_isbn = record, by_isbn
        self.isbns_asked: list[str] = []

    def search(self, title, author, **kwargs):
        return dict(self.record)

    def lookup_by_isbn(self, isbn, title, **kwargs):
        self.isbns_asked.append(isbn)
        if isinstance(self.by_isbn, Exception):
            raise self.by_isbn
        return dict(self.by_isbn or {})


class GoogleBooks(md_scout.BaseScout):
    catalog_record = True

    def __init__(self, record: dict) -> None:
        super().__init__()
        self.source_name = "GoogleBooksScout"
        self.record = record

    def search(self, title, author, **kwargs):
        return dict(self.record)


def _manager(hardcover: Hardcover, google: dict) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    manager.register_scout(hardcover, priority=1)
    manager.register_scout(GoogleBooks(google), priority=2)
    return manager


def test_the_guard_alone_accepts_the_adaptation():
    """Why the check is needed: on its own the comic passes, by its alternative title."""
    assert record_guard.judge_record(COMIC, title=TITLE, author=AUTHOR) is None


def test_a_contradicted_record_is_replaced_by_the_book_holding_the_other_sources_isbn(caplog):
    hardcover = Hardcover(COMIC, by_isbn=NOVEL_HARDCOVER)
    manager = _manager(hardcover, NOVEL_GOOGLE)

    found = manager.collect(TITLE, AUTHOR, "Paperback")

    assert hardcover.isbns_asked == [NOVEL_ISBN]
    assert [(scout.source_name, record.get("hardcover_book_id")) for scout, record in found] == [
        ("HardcoverScout", 77104),
        ("GoogleBooksScout", None),
    ]
    # Corroborated by construction: Google Books' edition is one of the record's editions.
    assert found[0][1]["found_by_isbn"] == NOVEL_ISBN
    merged = manager.merge(found, title=TITLE, author=AUTHOR)
    assert [c["name"] for c in merged["contributors"]] == ["Robert Jordan"]
    assert not any("comic" in genre for genre in merged["genres"])
    assert merged["source_priority"] == ["HardcoverScout", "GoogleBooksScout"]
    assert manager.supporting(found, title=TITLE, author=AUTHOR) == [(0, "HardcoverScout"), (1, "GoogleBooksScout")]
    assert "contradicted by another source" in caplog.text


@pytest.mark.parametrize(
    "by_isbn",
    [
        pytest.param(None, id="hardcover_holds_no_book_with_that_isbn"),
        pytest.param({**NOVEL_HARDCOVER, "contributors": _people("Someone Else")}, id="the_guard_refuses_it"),
    ],
)
def test_without_a_corroborated_hardcover_record_the_other_sources_record_is_used(by_isbn):
    hardcover = Hardcover(COMIC, by_isbn=by_isbn)
    manager = _manager(hardcover, NOVEL_GOOGLE)

    found = manager.collect(TITLE, AUTHOR, "Paperback")

    assert [scout.source_name for scout, _ in found] == ["GoogleBooksScout"]
    merged = manager.merge(found, title=TITLE, author=AUTHOR)
    assert [c["name"] for c in merged["contributors"]] == ["Robert Jordan"]
    assert merged["source_priority"] == ["GoogleBooksScout"]
    assert manager.supporting(found, title=TITLE, author=AUTHOR) == [(1, "GoogleBooksScout")]


def test_without_bounce_the_contradicted_record_is_left_out_and_nothing_more_is_asked():
    hardcover = Hardcover(COMIC, by_isbn=NOVEL_HARDCOVER)

    found = _manager(hardcover, NOVEL_GOOGLE).collect(TITLE, AUTHOR, "Paperback", bounce=False)

    assert hardcover.isbns_asked == []
    assert [scout.source_name for scout, _ in found] == ["GoogleBooksScout"]


def test_no_isbn_from_the_other_source_means_no_second_lookup():
    hardcover = Hardcover(COMIC, by_isbn=NOVEL_HARDCOVER)

    found = _manager(hardcover, {**NOVEL_GOOGLE, "isbn_13": ""}).collect(TITLE, AUTHOR, "Paperback")

    assert hardcover.isbns_asked == []
    assert [scout.source_name for scout, _ in found] == ["GoogleBooksScout"]


def test_a_second_lookup_that_gets_no_answer_raises_for_a_caller_that_must_have_hardcover():
    hardcover = Hardcover(COMIC, by_isbn=SourceUnavailableError("Hardcover did not answer"))
    manager = _manager(hardcover, NOVEL_GOOGLE)

    with pytest.raises(RequiredSourceUnavailableError):
        manager.collect(TITLE, AUTHOR, "Paperback", must_answer=("HardcoverScout",))

    found = manager.collect(TITLE, AUTHOR, "Paperback")
    assert [scout.source_name for scout, _ in found] == ["GoogleBooksScout"]


# --- pairs that are one book: never separated, and no request is added --------------------------

KEPT = [
    pytest.param(
        {"title": "Instinct", "contributors": _people("James Patterson", "Howard Roughan"), "genres": {"thriller"}},
        {"title": "Instinct", "contributors": _people("James Patterson"), "genres": ["Fiction"]},
        "Instinct",
        "James Patterson",
        id="co_authored_novel_one_source_lists_one_author",
    ),
    pytest.param(
        {
            "title": "Dune",
            "contributors": _people("Frank Herbert"),
            "genres": {"science-fiction"},
            "published_date": "1965",
        },
        {
            "title": "Dune",
            "contributors": _people("Frank Herbert"),
            "genres": ["Fiction"],
            "published_date": "2019-10-01",
        },
        "Dune",
        "Frank Herbert",
        id="reissue_with_a_later_year_on_google_books",
    ),
    pytest.param(
        {
            "title": "The Lord of the Rings",
            "contributors": _people("J.R.R. Tolkien", "Alan Lee"),
            "genres": {"fantasy", "classics"},
            "compilation": True,
        },
        {"title": "The Lord of the Rings", "contributors": _people("J.R.R. Tolkien"), "genres": ["Fiction"]},
        "The Lord of the Rings",
        "J.R.R. Tolkien",
        id="omnibus_with_an_illustrator",
    ),
    pytest.param(
        {"title": "Saga", "contributors": _people("Brian K. Vaughan", "Fiona Staples"), "genres": {"comics"}},
        {"title": "Saga", "contributors": _people("Brian K. Vaughan"), "genres": ["Comics & Graphic Novels"]},
        "Saga",
        "Brian K. Vaughan",
        id="a_graphic_novel_both_sources_call_one",
    ),
    pytest.param(
        {"title": "Saga", "contributors": _people("Brian K. Vaughan", "Fiona Staples"), "genres": {"comics"}},
        {"title": "Saga", "contributors": _people("Brian K. Vaughan"), "genres": []},
        "Saga",
        "Brian K. Vaughan",
        id="the_other_source_gives_no_genres",
    ),
    pytest.param(
        {"title": "Watchmen", "contributors": _people("Alan Moore", "Dave Gibbons"), "genres": {"comics"}},
        {"title": "Watchmen", "contributors": _people("Alan Moore", "Dave Gibbons"), "genres": ["Fiction"]},
        "Watchmen",
        "Alan Moore",
        id="a_graphic_novel_filed_under_fiction_with_the_same_people",
    ),
    pytest.param(
        {**COMIC, "isbn_13": NOVEL_ISBN},
        NOVEL_GOOGLE,
        TITLE,
        AUTHOR,
        id="a_shared_isbn_says_one_book",
    ),
    pytest.param(
        {
            "title": "The Eye of the World: The Graphic Novel",
            "contributors": _people("Robert Jordan", "Chuck Dixon"),
            "genres": {"comics"},
        },
        {
            "title": "The Eye of the World: The Graphic Novel",
            "contributors": _people("Robert Jordan"),
            "genres": ["Fiction"],
        },
        "The Eye of the World: The Graphic Novel",
        AUTHOR,
        id="the_title_asked_for_names_a_graphic_novel",
    ),
]


@pytest.mark.parametrize(("hardcover_record", "google_record", "title", "author"), KEPT)
def test_records_of_one_book_are_not_separated(hardcover_record, google_record, title, author):
    assert record_guard.contradiction(hardcover_record, google_record, title=title) is None
    hardcover = Hardcover(hardcover_record, by_isbn=NOVEL_HARDCOVER)

    found = _manager(hardcover, google_record).collect(title, author, "Paperback")

    assert hardcover.isbns_asked == []
    assert [scout.source_name for scout, _ in found] == ["HardcoverScout", "GoogleBooksScout"]
    assert found[0][1] == hardcover_record


def test_hardcover_alone_is_not_checked():
    """Residual: with no other source to compare with, Hardcover's record stands."""
    manager = md_scout.ScoutManager()
    hardcover = Hardcover(COMIC, by_isbn=NOVEL_HARDCOVER)
    manager.register_scout(hardcover, priority=1)

    found = manager.collect(TITLE, AUTHOR, "Paperback")

    assert hardcover.isbns_asked == []
    assert [record.get("hardcover_book_id") for _scout, record in found] == [706485]


def test_another_source_for_another_author_does_not_count():
    """Only a record the guard accepts and that lists the author can contradict Hardcover's."""
    other = {**NOVEL_GOOGLE, "contributors": _people("Somebody Else")}
    hardcover = Hardcover(COMIC, by_isbn=NOVEL_HARDCOVER)

    found = _manager(hardcover, other).collect(TITLE, AUTHOR, "Paperback")

    assert hardcover.isbns_asked == []
    assert found[0][1]["hardcover_book_id"] == 706485


# --- the lookup by ISBN itself --------------------------------------------------------------------


def _isbn_scout(hits: list) -> tuple[md_scout.HardcoverScout, list[dict]]:
    scout = md_scout.HardcoverScout(api_key="replayed")
    sent: list[dict] = []

    def answer(method, url, **kwargs):
        body = kwargs["json"]
        sent.append(body)
        if "search(" in body["query"]:
            return {"data": {"search": {"results": {"hits": hits}}}}
        contributions = [{"author": {"name": "Robert Jordan"}, "contribution": "Author"}]
        return {"data": {"books": [{"title": "The Eye of the World", "contributions": contributions, "editions": []}]}}

    scout._make_request = answer
    return scout, sent


NOVEL_HIT = {
    "document": {
        "id": "77104",
        "title": "The Eye of the World",
        "author_names": ["Robert Jordan"],
        "isbns": ["0812511816", NOVEL_ISBN],
        "series_names": ["The Wheel of Time"],
        "featured_series_position": 1,
    }
}


def test_lookup_by_isbn_takes_the_book_whose_own_isbns_hold_it():
    scout, sent = _isbn_scout([NOVEL_HIT])

    record = scout.lookup_by_isbn(NOVEL_ISBN, TITLE, author=AUTHOR, format="Paperback")

    assert record["hardcover_book_id"] == 77104
    assert record["found_by_isbn"] == NOVEL_ISBN
    assert sent[0]["variables"] == {"q": NOVEL_ISBN}
    assert len(sent) == 2
    assert record_guard.judge_record(record, title=TITLE, author=AUTHOR) is None


def test_lookup_by_isbn_refuses_the_nearest_match_hardcover_answers_for_an_isbn_it_lacks():
    """Live, 2026-12-25: Hardcover's search answers an ISBN with its nearest match."""
    nearest = {"document": {**NOVEL_HIT["document"], "isbns": ["9780812511826"]}}
    scout, sent = _isbn_scout([nearest])

    assert scout.lookup_by_isbn(NOVEL_ISBN, TITLE, author=AUTHOR) == {}
    assert len(sent) == 1  # no book request


def test_lookup_by_isbn_sends_nothing_for_an_isbn_that_is_not_an_english_isbn_13():
    scout, sent = _isbn_scout([NOVEL_HIT])

    assert scout.lookup_by_isbn("9783748087328", TITLE, author=AUTHOR) == {}
    assert sent == []


def test_the_lookup_by_isbn_works_when_the_caller_names_the_edition_it_holds():
    """PR #331 review (Codex): a caller that passes `isbn` (the narrator repair names the
    edition it holds) reaches the second lookup with that keyword still set. It is the
    caller's edition, for picking the edition of the book found; the book is found by the
    other source's ISBN."""
    scout, sent = _isbn_scout([NOVEL_HIT])
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)
    manager.register_scout(GoogleBooks(NOVEL_GOOGLE), priority=2)
    scout.search = lambda title, author, **kwargs: dict(COMIC)

    found = manager.collect(TITLE, AUTHOR, "Paperback", isbn="9780000000001")

    assert found[0][1]["hardcover_book_id"] == 77104
    assert found[0][1]["found_by_isbn"] == NOVEL_ISBN
    assert sent[0]["variables"] == {"q": NOVEL_ISBN}


# --- PR #331 review ------------------------------------------------------------------------------


def test_the_same_book_found_again_by_the_other_sources_isbn_is_kept_whatever_edition_it_picks():
    """The record found by Google Books' ISBN is corroborated by that ISBN, even though the
    scout then picks the edition by the format asked (here an ebook with its own ISBN)."""
    refound = {**NOVEL_HARDCOVER, "isbn_13": "9781429959810"}
    hardcover = Hardcover(COMIC, by_isbn=refound)

    found = _manager(hardcover, NOVEL_GOOGLE).collect(TITLE, AUTHOR, "ebook")

    assert [(scout.source_name, record.get("hardcover_book_id")) for scout, record in found] == [
        ("HardcoverScout", 77104),
        ("GoogleBooksScout", None),
    ]
    assert found[0][1]["isbn_13"] == "9781429959810"


def test_the_real_lookup_refinds_the_book_with_another_edition_picked_and_keeps_it():
    """The real `lookup_by_isbn`: found by Google Books' ISBN, the book's ebook edition (another
    ISBN) is the one picked for an ebook. The record is kept."""
    scout, sent = _isbn_scout([NOVEL_HIT])
    inner = scout._make_request

    def answer(method, url, **kwargs):
        reply = inner(method, url, **kwargs)
        if "books" in reply.get("data", {}):
            reply["data"]["books"][0]["genres"] = [{"tagSlug": "fantasy"}]
            reply["data"]["books"][0]["editions"] = [
                {
                    "title": "The Eye of the World",
                    "isbn_13": "9781429959810",
                    "edition_format": "ebook",
                    "users_count": 900,
                    "language": {"code2": "en"},
                    "reading_format": {"format": "Ebook"},
                }
            ]
        return reply

    scout._make_request = answer
    scout.search = lambda title, author, **kwargs: dict(COMIC)
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)
    manager.register_scout(GoogleBooks(NOVEL_GOOGLE), priority=2)

    found = manager.collect(TITLE, AUTHOR, "ebook")

    assert found[0][1]["hardcover_book_id"] == 77104
    assert found[0][1]["isbn_13"] == "9781429959810" != NOVEL_ISBN
    assert found[0][1]["found_by_isbn"] == NOVEL_ISBN
    assert len(sent) == 2


@pytest.mark.parametrize(
    ("genres", "graphic"),
    [
        pytest.param(["comic-fantasy"], False, id="comic_fantasy"),
        pytest.param(["Comic Novel"], False, id="comic_novel"),
        pytest.param(["comical"], False, id="comical"),
        pytest.param(["humor", "comedy"], False, id="humor"),
        pytest.param(["comics"], True, id="comics"),
        pytest.param(["Comics & Graphic Novels"], True, id="google_books_category"),
        pytest.param({"graphic-novels"}, True, id="slug"),
        pytest.param(["manga"], True, id="manga"),
        pytest.param(["comic-books-1b2c3d4e-0000-4000-8000-000000000000"], True, id="slug_with_id"),
        pytest.param([], None, id="none"),
    ],
)
def test_only_whole_comics_genres_count(genres, graphic):
    assert record_guard._graphic_genres(genres) is graphic


TWINS = {
    "title": "Twins",
    "contributors": _people("Varian Johnson", "Shannon Wright"),
    "genres": {"graphic-novels", "middle-grade"},
    "isbn_13": "9781338236132",
    "direct_candidate": True,
    "hardcover_book_id": 2,
}
TWINS_GOOGLE = {
    "title": "Twins",
    "contributors": _people("Varian Johnson"),
    "genres": ["Juvenile Fiction"],
    "isbn_13": "9781338236125",
    "direct_candidate": True,
}


@pytest.mark.parametrize(
    ("by_isbn", "bounce"),
    [
        pytest.param(None, True, id="hardcover_lacks_the_other_isbn"),
        pytest.param(SourceUnavailableError("no answer"), True, id="the_lookup_gets_no_answer"),
        pytest.param(None, False, id="no_bounce"),
    ],
)
def test_a_graphic_novel_the_reader_asked_for_by_its_own_title_is_kept(by_isbn, bounce):
    """The reviewer's case: a real graphic novel, its writer and artist on Hardcover, Google
    Books filing it as "Juvenile Fiction" with the writer only. The contradiction fires, but a
    record that matched the asked title by its own title is not dropped for it."""
    hardcover = Hardcover(TWINS, by_isbn=by_isbn)

    found = _manager(hardcover, TWINS_GOOGLE).collect("Twins", "Varian Johnson", "ebook", bounce=bounce)

    assert [(scout.source_name, record.get("hardcover_book_id")) for scout, record in found] == [
        ("HardcoverScout", 2),
        ("GoogleBooksScout", None),
    ]


def test_a_discworld_novel_tagged_comic_fantasy_is_not_contradicted():
    hardcover_record = {
        "title": "Guards! Guards!",
        "contributors": _people("Terry Pratchett", "Paul Kidby"),
        "genres": {"fantasy", "comic-fantasy", "humor"},
        "isbn_13": "9780062225757",
        "direct_candidate": True,
        "hardcover_book_id": 1,
    }
    google = {
        "title": "Guards! Guards!",
        "contributors": _people("Terry Pratchett"),
        "genres": ["Fiction"],
        "isbn_13": "9780552166676",
        "direct_candidate": True,
    }
    hardcover = Hardcover(hardcover_record, by_isbn=None)

    found = _manager(hardcover, google).collect("Guards! Guards!", "Terry Pratchett", "ebook")

    assert hardcover.isbns_asked == []
    assert found[0][1]["hardcover_book_id"] == 1


def test_a_record_found_by_the_other_sources_isbn_is_not_judged_again_on_the_same_evidence():
    """Found through Google Books' ISBN, the record holds Google Books' edition: it shares that
    ISBN, which is what `contradiction` treats as one book. It is kept even when its genres and
    credits would trip the comparison again (PR #331 review, 2a)."""
    refound = {**COMIC, "hardcover_book_id": 999, "isbn_13": "9781613770016", "found_by_isbn": NOVEL_ISBN}
    hardcover = Hardcover(COMIC, by_isbn=refound)

    found = _manager(hardcover, NOVEL_GOOGLE).collect(TITLE, AUTHOR, "ebook")

    assert [(scout.source_name, record.get("hardcover_book_id")) for scout, record in found] == [
        ("HardcoverScout", 999),
        ("GoogleBooksScout", None),
    ]


def test_the_lookup_by_isbn_sends_every_request_once_with_the_short_timeout():
    """PR #331 review, item 6: the fast pass is a reader waiting. The added lookup sends each
    request once, with the light timeout, not with the search session's four tries."""
    scout, _sent = _isbn_scout([NOVEL_HIT])
    inner = scout._make_request
    light = []

    def answer(method, url, **kwargs):
        light.append(kwargs.pop("light", False))
        return inner(method, url, **kwargs)

    scout._make_request = answer

    scout.lookup_by_isbn(NOVEL_ISBN, TITLE, author=AUTHOR, format="ebook")

    assert light == [True, True]


def test_a_light_request_is_one_try_with_the_light_timeout(monkeypatch):
    scout = md_scout.HardcoverScout(api_key="k")
    seen = {}

    class Session:
        def request(self, method, url, timeout=None, **kwargs):
            seen["timeout"] = timeout
            raise md_scout.requests.ConnectionError("refused")

    monkeypatch.setattr(scout, "_single_try_session", lambda: Session())

    assert scout._make_request("POST", "https://api.hardcover.app/v1/graphql", light=True, json={}) == {}
    assert seen["timeout"] == md_scout.LIGHT_TIMEOUT


def test_the_single_try_session_retries_nothing():
    session = md_scout.HardcoverScout(api_key="k")._single_try_session()
    assert session.get_adapter("https://api.hardcover.app").max_retries.total == 0
