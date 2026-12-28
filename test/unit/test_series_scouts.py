"""GH #300: the scouts keep the series data they fetch, and the merge passes it on.

The Hardcover book answers here are hand-built in the shape the live API returned on
2026-12-24; test_series_live_fixtures.py replays the recorded answers themselves."""

from __future__ import annotations

import pytest

from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts import open_library
from agentic_librarian.scouts.metadata_scout import SourceSkippedError, SourceUnavailableError
from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate

TITLE, AUTHOR = "Guards! Guards!", "Terry Pratchett"

DISCWORLD = {"id": 1018, "name": "Discworld", "books_count": 51, "primary_books_count": 41, "is_completed": True,
             "canonical_id": None, "canonical": None}  # fmt: skip
CITY_WATCH = {"id": 11094, "name": "Discworld - Ankh-Morpork City Watch", "books_count": 10, "primary_books_count": 8,
              "is_completed": None, "canonical_id": None, "canonical": None}  # fmt: skip


def _link(series: dict, position, details=None, *, featured=False, compilation=False) -> dict:
    return {
        "position": position,
        "details": str(position) if details is None and position is not None else details,
        "featured": featured,
        "compilation": compilation,
        "series": series,
    }


def _search_response(title: str = TITLE, author: str = AUTHOR, book_id: int = 446212) -> dict:
    hit = {"id": str(book_id), "title": title, "author_names": [author], "users_read_count": 900,
           "series_names": ["Discworld"], "featured_series_position": 8, "compilation": False}  # fmt: skip
    return {"data": {"search": {"results": {"hits": [{"document": hit}]}}}}


def _book_response(*links: dict, title: str = TITLE, author: str = AUTHOR, with_series: bool = True) -> dict:
    book = {
        "title": title,
        "description": "The eighth Discworld novel.",
        "pages": 416,
        "release_date": "1989-11-01",
        "contributions": [{"author": {"name": author}, "contribution": None}],
        "moods": [],
        "genres": [],
        "editions": [
            {
                "title": title,
                "isbn_13": "9780062225757",
                "edition_format": "Paperback",
                "pages": 416,
                "audio_seconds": None,
                "release_date": "2013-01-29",
                "users_count": 50,
                "country": {"name": "United States of America"},
                "language": {"code2": "en"},
                "reading_format": {"format": "Read"},
            }  # fmt: skip
        ],
    }
    if with_series:
        book["book_series"] = list(links)
    return {"data": {"books": [book]}}


class _Recorder:
    def __init__(self, *responses: dict) -> None:
        self._responses = list(responses)
        self.requests: list[dict] = []

    def __call__(self, method: str, url: str, **kwargs) -> dict:
        self.requests.append(kwargs.get("json") or {})
        return self._responses.pop(0)


def _hardcover(monkeypatch, *responses: dict) -> tuple[md_scout.HardcoverScout, _Recorder]:
    scout = md_scout.HardcoverScout(api_key="replayed")
    recorder = _Recorder(*responses)
    monkeypatch.setattr(scout, "_make_request", recorder)
    return scout, recorder


# --- Hardcover: the book request asks for every series link ----------------------------------------


def test_the_book_request_asks_for_the_series_links_in_the_same_request(monkeypatch):
    scout, recorder = _hardcover(monkeypatch, _search_response(), _book_response())

    scout.search(TITLE, AUTHOR, format="paperback")

    assert len(recorder.requests) == 2  # the search and the book: no request is added
    query = " ".join(recorder.requests[1]["query"].split())
    # The field names the live API answered to on 2026-12-24.
    assert "book_series { position details featured compilation series {" in query
    assert "series { id name books_count primary_books_count is_completed canonical_id canonical {" in query
    assert "canonical { id name books_count primary_books_count is_completed }" in query


def test_every_series_link_reaches_the_record_each_with_its_own_position(monkeypatch):
    """Not one chosen series: "Guards! Guards!" is Discworld #8 and City Watch #1 at once."""
    book = _book_response(_link(DISCWORLD, 8, featured=True), _link(CITY_WATCH, 1))
    scout, _recorder = _hardcover(monkeypatch, _search_response(), book)

    record = scout.search(TITLE, AUTHOR, format="paperback")

    assert record["series_links"] == [
        {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False,
         "featured": True, "books_count": 51, "primary_books_count": 41, "is_completed": True},
        {"series_id": 11094, "name": "Discworld - Ankh-Morpork City Watch", "position": 1, "details": "1",
         "compilation": False, "featured": False, "books_count": 10, "primary_books_count": 8, "is_completed": None},
    ]  # fmt: skip
    # The two keys the record guard reads are as they were (from the search hit).
    assert (record["series_names"], record["series_position"]) == (["Discworld"], 8)
    # And nothing else of the record changed.
    assert (record["title"], record["isbn_13"], record["page_count"], record["description"]) == (
        TITLE,
        "9780062225757",
        416,
        "The eighth Discworld novel.",
    )


def test_a_compilation_a_half_position_and_a_series_with_no_position_are_kept_as_given(monkeypatch):
    carl = {"id": 12717, "name": "Dungeon Crawler Carl", "books_count": 9, "primary_books_count": 9,
            "is_completed": False, "canonical_id": None, "canonical": None}  # fmt: skip
    book = _book_response(
        _link(carl, 1, "1-3", featured=True, compilation=True),
        _link(DISCWORLD, 0.1),
        _link(CITY_WATCH, None),
    )
    scout, _recorder = _hardcover(monkeypatch, _search_response(), book)

    links = scout.search(TITLE, AUTHOR, format="paperback")["series_links"]

    assert [(link["series_id"], link["position"], link["details"], link["compilation"]) for link in links] == [
        (12717, 1, "1-3", True),
        (1018, 0.1, "0.1", False),
        (11094, None, None, False),
    ]


def test_a_duplicate_series_is_stored_as_its_canonical_one(monkeypatch):
    """Live: series 977 "Mistborn" is a duplicate whose canonical is 5452 "The Mistborn Saga"."""
    canonical = {"id": 5452, "name": "The Mistborn Saga", "books_count": 21, "primary_books_count": 10,
                 "is_completed": False}  # fmt: skip
    duplicate = {"id": 977, "name": "Mistborn", "books_count": 3, "primary_books_count": 3, "is_completed": None,
                 "canonical_id": 5452, "canonical": canonical}  # fmt: skip
    scout, _recorder = _hardcover(monkeypatch, _search_response(), _book_response(_link(duplicate, 1)))

    (link,) = scout.search(TITLE, AUTHOR, format="paperback")["series_links"]

    assert link == {"series_id": 5452, "name": "The Mistborn Saga", "position": 1, "details": "1",
                    "compilation": False, "featured": False, "books_count": 21, "primary_books_count": 10,
                    "is_completed": False}  # fmt: skip


def test_a_canonical_id_that_points_at_no_series_keeps_the_series_own_id(monkeypatch):
    """Live, 2026-12-24: "The Perfect Marriage" (series 132709, state "active") carries
    canonical_id 404820 and Hardcover returns no such series. Storing 404820 would name a
    series nobody can ask Hardcover about."""
    dangling = {"id": 132709, "name": "The Perfect Marriage", "books_count": 2, "primary_books_count": 2,
                "is_completed": None, "canonical_id": 404820, "canonical": None}  # fmt: skip
    scout, _recorder = _hardcover(monkeypatch, _search_response(), _book_response(_link(dangling, 1)))

    (link,) = scout.search(TITLE, AUTHOR, format="paperback")["series_links"]

    assert (link["series_id"], link["name"], link["books_count"], link["primary_books_count"]) == (
        132709,
        "The Perfect Marriage",
        2,
        2,
    )


def test_a_record_that_lists_no_series_says_so_with_an_empty_list(monkeypatch):
    scout, _recorder = _hardcover(monkeypatch, _search_response(), _book_response())

    assert scout.search(TITLE, AUTHOR, format="paperback")["series_links"] == []


def test_malformed_links_are_skipped(monkeypatch):
    book = _book_response(_link(DISCWORLD, 8), "junk", {"position": 2, "series": None}, {"series": "Discworld"})
    scout, _recorder = _hardcover(monkeypatch, _search_response(), book)

    assert [link["series_id"] for link in scout.search(TITLE, AUTHOR, format="paperback")["series_links"]] == [1018]


# --- Hardcover: a refused series part costs the series, not the record -----------------------------

SERIES_REFUSED = {"errors": [{"message": "field 'book_series' not found in type: 'books'"}]}


def _parts(recorder: _Recorder) -> list[tuple[bool, bool, bool]]:
    """Which optional parts each book request asked for: (the editions with no language,
    the series links, the audio editions)."""
    queries = [request["query"] for request in recorder.requests[1:]]
    return [("unlabelled_editions" in q, "book_series" in q, "audio_editions" in q) for q in queries]


def test_a_refused_series_part_is_retried_without_it_and_every_other_field_arrives(monkeypatch, caplog):
    # GH #304: the editions with no language are the first part dropped from a refused
    # request, so a refused series part now costs one request more than it did.
    scout, recorder = _hardcover(
        monkeypatch, _search_response(), SERIES_REFUSED, SERIES_REFUSED, _book_response(with_series=False)
    )
    caplog.set_level("WARNING", logger=md_scout.__name__)

    record = scout.search(TITLE, AUTHOR, format="paperback")

    assert _parts(recorder) == [(True, True, False), (False, True, False), (False, False, False)]
    # None, not []: Hardcover was not heard on the series, which is not "lists none".
    assert record["series_links"] is None
    # Every other field of the record, each as the plain request gives it.
    assert record["title"] == TITLE
    assert record["contributors"] == [{"name": AUTHOR, "role": "Author"}]
    assert record["isbn_13"] == "9780062225757"
    assert record["page_count"] == 416
    assert record["edition_format"] == "Paperback"
    assert record["publication_date"] == "2013-01-29"
    assert record["original_publication_date"] == "1989-11-01"
    assert record["description"] == "The eighth Discworld novel."
    assert record["narrator_names"] == []
    assert (record["series_names"], record["series_position"]) == (["Discworld"], 8)
    assert record["direct_candidate"] is True
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "field 'book_series' not found" in messages and "without" in messages
    assert "replayed" not in messages  # the API key never reaches the log


def test_a_refused_audio_part_does_not_cost_the_book_its_series(monkeypatch):
    """The series part is dropped first; if the request still fails, the audio part was the
    cause, and the series part is asked for again without it (PR #317 review: it was not,
    and a refused audio field cost the series)."""
    with_series = _book_response(_link(DISCWORLD, 8))
    scout, recorder = _hardcover(
        monkeypatch, _search_response(), SERIES_REFUSED, SERIES_REFUSED, {"data": None}, with_series
    )

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert _parts(recorder) == [
        (True, True, True),
        (False, True, True),
        (False, False, True),
        (False, True, False),
    ]
    assert [link["series_id"] for link in record["series_links"]] == [1018]
    assert record["title"] == TITLE


def test_a_refused_series_part_of_an_audiobook_request_keeps_the_audio_part(monkeypatch):
    without_series = _book_response(with_series=False)
    scout, recorder = _hardcover(monkeypatch, _search_response(), SERIES_REFUSED, SERIES_REFUSED, without_series)

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert _parts(recorder) == [(True, True, True), (False, True, True), (False, False, True)]
    assert record["series_links"] is None


def test_an_audiobook_request_that_keeps_failing_makes_five_requests_at_most(monkeypatch):
    """The worst case, named in ADR-104 as amended for GH #304: with every part, without the
    editions that have no language, without series, without audio, plain."""
    plain = _book_response(with_series=False)
    refused = [SERIES_REFUSED] * 4
    scout, recorder = _hardcover(monkeypatch, _search_response(), *refused, plain)

    record = scout.search(TITLE, AUTHOR, format="audiobook")

    assert _parts(recorder) == [
        (True, True, True),
        (False, True, True),
        (False, False, True),
        (False, True, False),
        (False, False, False),
    ]
    assert (record["series_links"], record["title"]) == (None, TITLE)


def test_a_request_that_keeps_failing_is_given_up_after_the_plain_one(monkeypatch):
    scout, recorder = _hardcover(monkeypatch, _search_response(), SERIES_REFUSED, SERIES_REFUSED, SERIES_REFUSED)

    assert scout.search(TITLE, AUTHOR, format="paperback") == {}
    assert _parts(recorder) == [(True, True, False), (False, True, False), (False, False, False)]


UNLABELLED_REFUSED = {"errors": [{"message": "field 'language_id' not found in type: 'editions_bool_exp'"}]}


@pytest.mark.parametrize(
    ("fmt", "asked"),
    [
        pytest.param("paperback", [(True, True, False), (False, True, False)], id="paperback"),
        pytest.param("audiobook", [(True, True, True), (False, True, True)], id="audiobook"),
    ],
)
def test_a_refused_unlabelled_editions_part_costs_only_those_editions(monkeypatch, caplog, fmt, asked):
    """GH #304: a change at Hardcover to how an edition with no language is asked for must
    not cost the record, its series links or the audio part: that part is dropped first."""
    with_series = _book_response(_link(DISCWORLD, 8))
    scout, recorder = _hardcover(monkeypatch, _search_response(), UNLABELLED_REFUSED, with_series)
    caplog.set_level("WARNING", logger=md_scout.__name__)

    record = scout.search(TITLE, AUTHOR, format=fmt)

    assert _parts(recorder) == asked
    assert [link["series_id"] for link in record["series_links"]] == [1018]
    assert (record["title"], record["description"]) == (TITLE, "The eighth Discworld novel.")
    if fmt == "paperback":
        assert (record["isbn_13"], record["page_count"]) == ("9780062225757", 416)
    messages = " ".join(r.getMessage() for r in caplog.records)
    assert "field 'language_id' not found" in messages and "no language" in messages


def test_a_book_that_does_not_exist_is_not_asked_for_again(monkeypatch):
    scout, recorder = _hardcover(monkeypatch, _search_response(), {"data": {"books": []}})

    assert scout.search(TITLE, AUTHOR, format="paperback") == {}
    assert len(recorder.requests) == 2


def test_hardcover_not_answering_at_all_is_never_retried_as_a_thinner_request(monkeypatch):
    scout, recorder = _hardcover(monkeypatch, _search_response(), {})

    with pytest.raises(SourceUnavailableError):
        scout.search(TITLE, AUTHOR, format="paperback")
    assert len(recorder.requests) == 2


# --- the merge ------------------------------------------------------------------------------------


class _StubScout(md_scout.APIScout):
    def __init__(self, name: str, record: dict):
        super().__init__(api_key=None)
        self.source_name = name
        self._record = record

    def search(self, title: str, author: str, **kwargs) -> dict:
        return self._record


def _record(title: str = TITLE, author: str = AUTHOR, **more) -> dict:
    return {"title": title, "contributors": [{"name": author, "role": "Author"}], "direct_candidate": True, **more}


LINKS = [{"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False}]
OL_SERIES = {"work_key": "/works/OL453735W", "work": [{"name": "Discworld", "position": "8"}], "editions": []}


def _manager(*scouts: md_scout.BaseScout) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager


def test_the_merge_keeps_hardcovers_links_and_open_librarys_series_and_work_key():
    merged = _manager(
        _StubScout("HardcoverScout", _record(series_links=LINKS)),
        _StubScout("GoogleBooksScout", _record()),
        _StubScout("OpenLibraryScout", _record(open_library_key="/works/OL453735W", open_library_series=OL_SERIES)),
    ).enrich(TITLE, AUTHOR, format="paperback")

    assert merged["series_links"] == LINKS
    assert merged["open_library_series"] == OL_SERIES
    assert merged["open_library_key"] == "/works/OL453735W"
    assert merged["source_priority"] == ["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"]


def test_the_merge_keeps_the_other_titles_of_the_record_the_links_came_from():
    """The reuse of a held work compares both facts of ONE record (enrichment/same_volume.py)."""
    merged = _manager(
        _StubScout(
            "HardcoverScout",
            _record(series_links=LINKS, alternative_titles=["Wachen! Wachen!", None, 7], hardcover_book_id=446212),
        ),
        _StubScout("OpenLibraryScout", _record(alternative_titles=["Another list"])),
    ).enrich(TITLE, AUTHOR, format="paperback")

    assert merged["series_record"] == {
        "hardcover_book_id": 446212,
        "title": TITLE,
        "alternative_titles": ["Wachen! Wachen!"],
    }


@pytest.mark.parametrize("links", [None, "Discworld"])
def test_a_record_not_heard_on_series_leaves_its_other_titles_out(links):
    record = _record(series_links=links, alternative_titles=["Wachen! Wachen!"], hardcover_book_id=446212)

    assert "series_record" not in _manager(_StubScout("HardcoverScout", record)).enrich(TITLE, AUTHOR)


@pytest.mark.parametrize("others", [None, "Wachen! Wachen!"])
def test_a_record_with_no_usable_list_of_other_titles_has_an_empty_one(others):
    record = _record(series_links=LINKS, alternative_titles=others)

    merged = _manager(_StubScout("HardcoverScout", record)).enrich(TITLE, AUTHOR)

    assert merged["series_record"] == {"hardcover_book_id": None, "title": TITLE, "alternative_titles": []}


def test_the_other_titles_come_with_the_search_and_add_no_request(monkeypatch):
    search = _search_response()
    search["data"]["search"]["results"]["hits"][0]["document"]["alternative_titles"] = ["Wachen! Wachen!"]
    scout, recorder = _hardcover(monkeypatch, search, _book_response(_link(DISCWORLD, 8)))

    merged = _manager(scout).enrich(TITLE, AUTHOR, format="paperback")

    assert merged["series_record"]["alternative_titles"] == ["Wachen! Wachen!"]
    assert len(recorder.requests) == 2  # the search and the book, as before


def test_a_refused_records_series_never_reach_the_row():
    """Another book's record contributes nothing: not its links, not its Open Library series."""
    other = "Men at Arms"
    merged = _manager(
        _StubScout("HardcoverScout", _record(title=other, series_links=LINKS)),
        _StubScout("GoogleBooksScout", _record()),
        _StubScout(
            "OpenLibraryScout",
            _record(title=other, open_library_key="/works/OL1W", open_library_series=OL_SERIES),
        ),
    ).enrich(TITLE, AUTHOR, format="paperback")

    assert merged["source_priority"] == ["GoogleBooksScout"]
    assert "series_links" not in merged and "series_record" not in merged
    assert "open_library_series" not in merged
    assert "open_library_key" not in merged


def test_a_google_only_answer_gives_no_links():
    merged = _manager(_StubScout("GoogleBooksScout", _record())).enrich(TITLE, AUTHOR, format="paperback")

    assert "series_links" not in merged and "open_library_series" not in merged


def test_a_hardcover_record_that_was_not_heard_on_series_leaves_the_key_out():
    """`series_links: None` (the series part was dropped) is no answer, and must not be
    mistaken later for an empty list."""
    merged = _manager(_StubScout("HardcoverScout", _record(series_links=None))).enrich(TITLE, AUTHOR)

    assert "series_links" not in merged


def test_an_empty_list_of_links_is_kept_as_the_records_answer():
    merged = _manager(_StubScout("HardcoverScout", _record(series_links=[]))).enrich(TITLE, AUTHOR)

    assert merged["series_links"] == []


# --- Open Library -----------------------------------------------------------------------------------


class _Response:
    def __init__(self, body: dict, status_code: int = 200):
        self.status_code = status_code
        self._body = body
        self.headers: dict = {}

    def json(self):
        return self._body


def _open_library(*bodies: object) -> tuple[OpenLibraryScout, list[tuple[str, dict | None]]]:
    scout = OpenLibraryScout(gate=_Gate(who=open_library.identity({}), min_interval=0.0))
    queue = list(bodies)
    sent: list[tuple[str, dict | None]] = []

    def send(method, url, **kwargs):
        sent.append((url.replace(open_library.BASE_URL, ""), kwargs.get("params")))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, _Response) else _Response(answer)

    scout._send = send
    return scout, sent


def _doc(**more) -> dict:
    return {"key": "/works/OL29226517W", "title": "Fourth Wing", "author_name": ["Rebecca Yarros"],
            "first_publish_year": 2023, **more}  # fmt: skip


def _edition(title: str, series=None, *, fmt: str | None = "Paperback", lang: str | None = "eng", **more) -> dict:
    entry = {"title": title, "physical_format": fmt, **more}
    if lang:
        entry["languages"] = [{"key": f"/languages/{lang}"}]
    if series is not None:
        entry["series"] = series
    return entry


def test_the_search_asks_for_the_works_series_fields():
    scout, sent = _open_library({"docs": []})

    scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert sent[0][1]["fields"] == (
        "key,title,subtitle,author_name,first_publish_year,series_key,series_name,series_position"
    )


def test_the_record_carries_the_works_series_link_and_its_editions_series_text():
    """Shapes 1 and 2 arrive in the two requests the scout already makes (checked live,
    2026-12-24): no request is added."""
    doc = _doc(series_key=["OL331363L"], series_name=["The Empyrean"], series_position=["1"])
    editions = {
        "entries": [
            _edition("Fourth Wing", ["The Empyrean (#1)"], fmt="Hardcover"),
            _edition("Fourth WIng", ["Painted Edges Paperback"], isbn_13=["9781649374172"]),
            _edition("Fourth Wing", ["The Empyrean"], lang=None, fmt=None),
            _edition("Fourth Wing", ["The Empyrean (#1)"], fmt="Hardcover"),
        ]
    }
    scout, sent = _open_library({"docs": [doc]}, editions)

    record = scout.search("Fourth Wing (The Empyrean, #1)", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"] == {
        "work_key": "/works/OL29226517W",
        "work": [{"name": "The Empyrean", "position": "1"}],
        # Every edition that is this book, whatever its medium, each text once.
        "editions": ["The Empyrean (#1)", "Painted Edges Paperback", "The Empyrean"],
    }
    assert [path for path, _params in sent] == ["/search.json", "/works/OL29226517W/editions.json"]
    # The rest of the record is as before.
    assert (record["open_library_key"], record["title"], record["isbn_13"]) == (
        "/works/OL29226517W",
        "Fourth Wing",
        "9781649374172",
    )


def test_series_text_comes_only_from_editions_that_are_this_book():
    """Open Library files omnibus and translated editions under the novel: their series text
    is another volume's, or in another language."""
    editions = {
        "entries": [
            _edition("Fourth Wing", ["The Empyrean #1"]),
            _edition("The Empyrean Series 3 Books Collection Set", ["The Empyrean #1-3"]),
            _edition("Alas de Sangre", ["Empíreo 1"], lang="spa"),
            _edition("Fourth Wing: Chapters 1-5", ["Sampler"]),
            _edition("Iron Flame", ["The Empyrean #2"]),
            _edition("Fourth Wing", "The Empyrean (text, not a list)"),
            _edition("Fourth Wing", [7, "", "  ", "x" * 400]),
        ]
    }
    scout, _sent = _open_library({"docs": [_doc()]}, editions)

    record = scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"] == {
        "work_key": "/works/OL29226517W",
        "work": [],
        "editions": ["The Empyrean #1", "The Empyrean (text, not a list)"],
    }


def test_series_positions_are_used_only_when_there_is_one_per_name():
    """The search returns names and positions as two lists; a series with no position would
    shift the others onto the wrong name."""
    doc = _doc(series_name=["Discworld", "City Watch"], series_position=["8"])
    scout, _sent = _open_library({"docs": [doc]}, {"entries": []})

    record = scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"]["work"] == [
        {"name": "Discworld", "position": None},
        {"name": "City Watch", "position": None},
    ]


def test_a_failed_editions_request_is_none_not_an_empty_list():
    """`[]` would read as "no edition names a series": a failed request is never that
    (PR #317 review). The work is still a record, with no edition."""
    scout, _sent = _open_library({"docs": [_doc()]}, SourceUnavailableError("down"))

    record = scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"] == {"work_key": "/works/OL29226517W", "work": [], "editions": None}
    assert (record["title"], record["isbn_13"], record["page_count"]) == ("Fourth Wing", "", None)


def test_editions_that_were_fetched_and_name_no_series_are_an_empty_list():
    scout, _sent = _open_library({"docs": [_doc()]}, {"entries": [_edition("Fourth Wing")]})

    record = scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"] == {"work_key": "/works/OL29226517W", "work": [], "editions": []}


@pytest.mark.parametrize("series_name", ["Discworld", 7, {"name": "Discworld"}, None])
def test_a_series_name_that_is_not_a_list_gives_no_work_link(series_name):
    """A string would be read as one series per character, and a number raised (PR #317 review)."""
    doc = _doc(series_name=series_name, series_position=["8"])
    scout, _sent = _open_library({"docs": [doc]}, {"entries": []})

    record = scout.search("Fourth Wing", "Rebecca Yarros", format="paperback")

    assert record["open_library_series"]["work"] == []


def test_work_subjects_reads_the_work_record_through_the_gate():
    """Shape 3: one request, made only to settle a disagreement (enrichment/two_phase.py)."""
    body = {"title": "The Final Empire", "subjects": ["Fantasy", "series:The Mistborn Saga", 7, None]}
    scout, sent = _open_library(body)

    assert scout.work_subjects("/works/OL5738148W") == ["Fantasy", "series:The Mistborn Saga"]
    assert sent == [("/works/OL5738148W.json", None)]


def test_work_subjects_of_a_missing_work_or_a_work_with_none_is_empty():
    scout, _sent = _open_library(_Response({}, 404), {"title": "No subjects"})

    assert scout.work_subjects("/works/OL1W") == []
    assert scout.work_subjects("/works/OL1W") == []


@pytest.mark.parametrize("key", [None, "", "/authors/OL1A", "/works/../search", 7])
def test_work_subjects_refuses_anything_but_a_work_key_without_a_request(key):
    scout, sent = _open_library()

    with pytest.raises(ValueError, match="work key"):
        scout.work_subjects(key)
    assert sent == []


def test_work_subjects_failure_raises_and_pauses_like_every_open_library_call():
    """A failed request must reach the caller as a failure: read as "no subjects" it would
    turn "Open Library did not answer" into "Open Library lists no series"."""
    import requests

    scout, sent = _open_library(requests.ConnectionError("refused"))

    with pytest.raises(SourceUnavailableError):
        scout.work_subjects("/works/OL5738148W")
    # The gate is paused now: the next call is not sent.
    with pytest.raises(SourceSkippedError):
        scout.work_subjects("/works/OL5738148W")
    assert len(sent) == 1


# --- Hardcover's own id of the book (the links backfill reports it; nothing stores it) --------------


def test_the_record_names_hardcovers_book_and_the_merge_does_not_keep_it(monkeypatch):
    """The design's question 10: Hardcover's book id is recorded in the backfill's report, so
    two works that resolve to one book can be listed. It is not stored on the work."""
    scout, _recorder = _hardcover(monkeypatch, _search_response(book_id=446212), _book_response())

    record = scout.search(TITLE, AUTHOR, format="paperback")

    assert record["hardcover_book_id"] == 446212

    manager = md_scout.ScoutManager()
    scout, _recorder = _hardcover(monkeypatch, _search_response(book_id=446212), _book_response())
    manager.register_scout(scout)
    assert "hardcover_book_id" not in manager.enrich(TITLE, AUTHOR, format="paperback")
