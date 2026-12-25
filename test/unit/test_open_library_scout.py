"""GH #201: the Open Library scout, a third catalog source behind the same record guard.

test/data/open_library/*.json hold what Open Library answered on 2026-12-13 (editions trimmed to
the fields the scout reads, descriptions cut). Each file lists the requests in the order the
scout sent them, with the parameters it sent, so a change to what the scout asks for fails here
and not silently in production. Since GH #300 the search also asks for the work's series
fields: the recorded `fields` parameter of the three search fixtures was updated to the one
sent today, and their bodies are still the answers of 2026-12-13, which hold no series field
(answers recorded with the new fields are in test/data/series_live, test_series_live_fixtures.py). Failure modes (timeouts, 429s, 5xx, pacing) use fake responses
and a fake clock: the gate is process-wide state, so each test builds its own."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest
import requests

from agentic_librarian.scouts import isbn_check, open_library, record_guard
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts.metadata_scout import SourceUnavailableError
from agentic_librarian.scouts.open_library import OpenLibraryScout, _Gate

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "open_library"
NAMES = sorted(path.stem for path in FIXTURES.glob("*.json"))
# Captured at import, before test/conftest.py replaces it for each test.
REAL_SEND = md_scout.APIScout._send


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeResponse:
    def __init__(self, status_code: int = 200, body: object = None, headers: dict | None = None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {}

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _gate(clock: Clock | None = None, **kwargs) -> _Gate:
    clock = clock or Clock()
    kwargs.setdefault("who", open_library.identity({}))  # unidentified, whatever the env says
    return _Gate(clock=clock, sleep=clock.sleep, **kwargs)


def _replay(scout: OpenLibraryScout, responses: list[dict]) -> list[tuple[str, dict]]:
    """Serve recorded responses in order; each request must be the one recorded."""
    queue = list(responses)
    sent: list[tuple[str, dict]] = []

    def send(method, url, **kwargs):
        expected = queue.pop(0)
        path = url.replace(open_library.BASE_URL, "")
        sent.append((path, kwargs.get("params")))
        assert (method, path, kwargs.get("params")) == ("GET", expected["url"], expected["params"])
        return FakeResponse(expected["status"], expected["body"])

    scout._send = send
    return sent


def _scripted(scout: OpenLibraryScout, *answers) -> list[str]:
    """Answer requests in order: a FakeResponse, or an exception to raise."""
    queue = list(answers)
    sent: list[str] = []

    def send(method, url, **kwargs):
        sent.append(url.replace(open_library.BASE_URL, ""))
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    scout._send = send
    return sent


# --- the recorded responses ---------------------------------------------------------------------


def test_the_recorded_responses_are_the_ones_these_tests_expect():
    assert NAMES == [
        "cinder_paperback",
        "isbn_cinder_ebook",
        "isbn_cinder_excerpt",
        "isbn_dungeon_crawler_carl",
        "not_a_book",
        "the_trial_paperback",
    ]


@pytest.mark.parametrize("name", NAMES)
def test_fixture_holds_no_credentials_or_addresses(name):
    text = (FIXTURES / f"{name}.json").read_text(encoding="utf-8")

    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    assert "authorization" not in text.lower() and "user-agent" not in text.lower()


@pytest.mark.parametrize("name", ["cinder_paperback", "the_trial_paperback"])
def test_the_fields_the_scout_reads_are_in_the_live_responses(name):
    search, editions = (response["body"] for response in _fixture(name)["responses"])

    for doc in search["docs"]:
        assert {"key", "title", "author_name"} <= set(doc)
        assert doc["key"].startswith("/works/")
    assert editions["entries"]
    for entry in editions["entries"]:
        assert "title" in entry
        # Lists and keyed dicts when present; absent often (seen live, so the code uses .get).
        assert isinstance(entry.get("isbn_13", []), list)
        assert all(set(lang) == {"key"} for lang in entry.get("languages", []))


@pytest.mark.parametrize("name", ["isbn_cinder_ebook", "isbn_cinder_excerpt", "isbn_dungeon_crawler_carl"])
def test_the_isbn_search_answers_with_the_edition_that_holds_it(name):
    fixture = _fixture(name)
    (response,) = fixture["responses"]
    (doc,) = response["body"]["docs"]

    editions = doc["editions"]["docs"]
    assert any(fixture["asked"]["isbn"] in edition["isbn"] for edition in editions)
    assert doc["author_name"]


# --- search ---------------------------------------------------------------------------------------


def test_replayed_search_returns_the_work_with_an_english_edition_of_the_medium_asked_for():
    fixture = _fixture("cinder_paperback")
    scout = OpenLibraryScout(gate=_gate())
    sent = _replay(scout, fixture["responses"])

    record = scout.search("Cinder (The Lunar Chronicles, #1)", "Marissa Meyer", format="paperback")

    assert record == {
        "open_library_key": "/works/OL16282945W",
        "title": "Cinder",
        "subtitle": None,
        "contributors": [{"name": "Marissa Meyer", "role": "Author"}],
        # "Cinder: Book One of the Lunar Chronicles", paperback, no language given. Not the
        # Hebrew, French or Polish paperbacks, not the "6-Copy Floor Display".
        "isbn_13": "9781250768889",
        "page_count": 448,
        "publication_date": None,  # "Feb 04, 2020": free text never reaches the date column
        "original_publication_date": "2011",
        "description": "",
        # GH #300. This search was recorded before the scout asked for the work's series
        # fields, so its body holds none (test/data/series_live holds answers that do); the
        # recorded editions carry no free-text series either.
        "open_library_series": {"work_key": "/works/OL16282945W", "work": [], "editions": []},
        "direct_candidate": True,
    }
    # The series parenthetical is not sent (it finds boxed sets, as on Hardcover).
    assert [path for path, _params in sent] == ["/search.json", "/works/OL16282945W/editions.json"]
    assert sent[0][1]["title"] == "Cinder"
    assert record_guard.judge_record(record, title="Cinder (The Lunar Chronicles, #1)", author="Marissa Meyer") is None


def test_replayed_search_with_no_edition_of_the_medium_keeps_the_work_without_an_isbn():
    fixture = _fixture("the_trial_paperback")
    scout = OpenLibraryScout(gate=_gate())
    _replay(scout, fixture["responses"])

    record = scout.search("The Trial", "Franz Kafka", format="paperback")

    # Seven English editions, none with a format: the book is found, its ISBN and page count
    # stay blank (the work's median page count is not used; see the next test).
    assert (record["title"], record["isbn_13"], record["page_count"]) == ("The Trial", "", None)
    assert record["original_publication_date"] == "1925"


def test_replayed_search_that_finds_nothing_asks_for_no_editions():
    fixture = _fixture("not_a_book")
    scout = OpenLibraryScout(gate=_gate())
    sent = _replay(scout, fixture["responses"])

    assert scout.search("Zqxv Florbinate Wumple", "Nobody Atall", format="paperback") == {}
    assert [path for path, _params in sent] == ["/search.json"]


def _search_body(*docs: dict) -> dict:
    return {"numFound": len(docs), "docs": list(docs)}


def _doc(title: str, authors: list[str], key: str = "/works/OL1W", **extra) -> dict:
    return {"key": key, "title": title, "author_name": authors, **extra}


def test_the_book_by_the_author_is_chosen_over_a_derivative_and_another_authors_book():
    scout = OpenLibraryScout(gate=_gate())
    body = _search_body(
        _doc("Cinder", ["Perfection Learning Corporation"], key="/works/OL9W"),
        _doc("Cinder: Chapters 1-5", ["Marissa Meyer"], key="/works/OL8W"),
        _doc("Cinder", ["Marissa Meyer"], key="/works/OL7W"),
    )
    sent = _scripted(scout, FakeResponse(200, body), FakeResponse(200, {"entries": []}))

    record = scout.search("Cinder", "Marissa Meyer", format="paperback")

    assert record["open_library_key"] == "/works/OL7W"
    assert sent[1] == "/works/OL7W/editions.json"


def test_a_work_titled_in_another_language_is_discarded_whole_by_the_manager(caplog):
    """A record in another language: Open Library's work title is whichever edition named
    it, so a translated work can come back under a title that is not the one asked for."""
    scout = OpenLibraryScout(gate=_gate())
    body = _search_body(_doc("סינדר", ["Marissa Meyer"]))
    edition = {"title": "סינדר", "isbn_13": ["9789655660791"], "languages": [{"key": "/languages/heb"}]}
    _scripted(scout, FakeResponse(200, body), FakeResponse(200, {"entries": [edition]}))
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)

    with caplog.at_level("WARNING"):
        assert manager.enrich("Cinder", "Marissa Meyer", format="paperback") == {}
    assert "OpenLibraryScout record discarded (title:" in caplog.text


def test_an_edition_of_another_book_under_the_work_lends_it_no_isbn():
    """A work/edition mismatch: Open Library files odd editions under a work ("Cinder 6-Copy
    Floor Display"). Only an edition titled as the book may give the ISBN and page count."""
    scout = OpenLibraryScout(gate=_gate())
    body = _search_body(_doc("Cinder", ["Marissa Meyer"]))
    display = {
        "title": "Cinder 6-Copy Floor Display",
        "isbn_13": ["9781250014566"],
        "physical_format": "paperback",
        "number_of_pages": 2400,
    }
    _scripted(scout, FakeResponse(200, body), FakeResponse(200, {"entries": [display]}))

    record = scout.search("Cinder", "Marissa Meyer", format="paperback")

    assert (record["isbn_13"], record["page_count"]) == ("", None)


def test_the_works_median_page_count_is_never_used():
    """Live 2026-12-13: Open Library's work "Mistborn" by Brandon Sanderson has a median of
    1712 pages, from omnibus editions filed under it."""
    scout = OpenLibraryScout(gate=_gate())
    body = _search_body(_doc("Mistborn", ["Brandon Sanderson"], number_of_pages_median=1712))
    _scripted(scout, FakeResponse(200, body), FakeResponse(200, {"entries": []}))

    assert scout.search("Mistborn", "Brandon Sanderson", format="paperback")["page_count"] is None


ENGLISH = [{"key": "/languages/eng"}]


def _edition(isbn: str = "9780000000011", **fields) -> dict:
    return {"title": "Cinder", "isbn_13": [isbn], "physical_format": "Paperback", "languages": ENGLISH, **fields}


@pytest.mark.parametrize(
    ("editions", "fmt", "expected_isbn"),
    [
        pytest.param([_edition()], "paperback", "9780000000011", id="english_paperback"),
        pytest.param(
            [_edition(physical_format="Mass Market Paperback")], "paperback", "9780000000011", id="mass_market"
        ),
        pytest.param([_edition(physical_format="Hardcover")], "paperback", "9780000000011", id="other_print_format"),
        pytest.param([_edition(languages=[{"key": "/languages/fre"}])], "paperback", None, id="explicit_french"),
        pytest.param([_edition(languages=None)], "paperback", "9780000000011", id="no_language_given"),
        pytest.param([_edition(physical_format="audio cd")], "paperback", None, id="wrong_medium"),
        pytest.param([_edition(physical_format="audio cd")], "audiobook", "9780000000011", id="audio_cd_for_audiobook"),
        pytest.param([_edition(physical_format=None)], "ebook", None, id="no_format_matches_nothing"),
        pytest.param([_edition(subtitle="Chapters 1-5")], "paperback", None, id="excerpt"),
        pytest.param([_edition(title="Scarlet")], "paperback", None, id="another_books_title"),
        pytest.param(
            [_edition(subtitle="Book One of the Lunar Chronicles")], "paperback", "9780000000011", id="series_label"
        ),
        # Another volume filed under the work: a subtitle match is not this book's edition.
        pytest.param([_edition(title="Cinder", subtitle="Volume 2")], "paperback", None, id="another_volume"),
        pytest.param([_edition(title="Cinder", subtitle="The Graphic Story")], "paperback", None, id="longer_title"),
        pytest.param([_edition(isbn="9783000000000")], "paperback", None, id="german_group_isbn"),
        pytest.param([_edition(isbn="978125076889")], "paperback", None, id="twelve_digits"),
        pytest.param(
            [_edition(isbn="9780000000022", languages=None), _edition(isbn="9780000000033")],
            "paperback",
            "9780000000033",
            id="explicit_english_before_no_language",
        ),
        pytest.param(
            [_edition(isbn="9783000000000"), _edition(isbn="9780000000044", physical_format="Hardcover")],
            "paperback",
            "9780000000044",
            id="an_edition_with_a_usable_isbn_first",
        ),
        pytest.param(
            [_edition(isbn="9780000000055", physical_format="Hardcover"), _edition(isbn="9780000000066")],
            "paperback",
            "9780000000066",
            id="exact_format_before_other_print",
        ),
    ],
)
def test_edition_choice(editions, fmt, expected_isbn):
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"]))),
        FakeResponse(200, {"entries": editions}),
    )

    record = scout.search("Cinder", "Marissa Meyer", format=fmt)

    assert (record["isbn_13"] or None) == expected_isbn


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ({"type": "/type/text", "value": " A cyborg in New Beijing. "}, "A cyborg in New Beijing."),
        ("Plain text.", "Plain text."),
        ({"type": "/type/text"}, ""),
        (None, ""),
    ],
)
def test_the_chosen_editions_description_in_either_shape(description, expected):
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"]))),
        FakeResponse(200, {"entries": [_edition(description=description)]}),
    )

    assert scout.search("Cinder", "Marissa Meyer", format="paperback")["description"] == expected


@pytest.mark.parametrize(
    ("publish_date", "expected"),
    [
        ("2012-01-03", "2012-01-03"),
        ("2012", None),
        ("Apr 30, 2012", None),
        (None, None),
        # ISO-shaped but not a date: Postgres would refuse the write, a repeatable 500.
        ("2012-02-30", None),
        ("0000-01-01", None),
        ("2012-13-01", None),
        # GH #241: forms Open Library holds. Its edition of one prod hardcover says
        # "06.05.2025", 6 May written day first; none of these is guessed into a date, and a
        # bare year is not given an invented day.
        ("06.05.2025", None),
        ("14/10/2025", None),
        ("26 Sep 2019", None),
        ("Sep 20, 2017", None),
        ("October 2001", None),
        ("2019", None),
        ("2026-09-22", "2026-09-22"),
    ],
)
def test_only_an_iso_publish_date_reaches_the_date_column(publish_date, expected):
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"]))),
        FakeResponse(200, {"entries": [_edition(publish_date=publish_date)]}),
    )

    assert scout.search("Cinder", "Marissa Meyer", format="paperback")["publication_date"] == expected


def test_open_library_subjects_never_become_genres():
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"], subject=["nyt:young-adult=2012-01-22"]))),
        FakeResponse(200, {"entries": []}),
    )

    assert "genres" not in scout.search("Cinder", "Marissa Meyer", format="paperback")


# --- when Open Library is slow, refusing or down -------------------------------------------------


def test_a_search_timeout_returns_nothing_and_pauses_open_library():
    clock = Clock()
    scout = OpenLibraryScout(gate=_gate(clock))
    sent = _scripted(scout, requests.Timeout("read timed out"))

    assert scout.search("Cinder", "Marissa Meyer", format="paperback") == {}
    # The lookup that follows in the same enrichment is refused without a request.
    with pytest.raises(SourceUnavailableError, match="paused"):
        scout.lookup_isbn("9781466800113")
    assert sent == ["/search.json"]

    clock.now += open_library.FAILURE_PAUSE_SECONDS + 1
    _scripted(scout, FakeResponse(200, {"docs": []}))
    assert scout.lookup_isbn("9781466800113") is None


def test_an_editions_failure_keeps_the_work_without_an_edition():
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"]))),
        FakeResponse(503, None),
    )

    record = scout.search("Cinder", "Marissa Meyer", format="paperback")

    assert (record["title"], record["isbn_13"], record["page_count"]) == ("Cinder", "", None)
    assert record_guard.judge_record(record, title="Cinder", author="Marissa Meyer") is None


def test_a_slow_answer_is_used_and_pauses_open_library():
    """The read timeout bounds each socket read, not the whole response: a response that
    trickles in can take far longer. It is used, and later calls skip Open Library."""
    clock = Clock()
    scout = OpenLibraryScout(gate=_gate(clock))

    def slow(method, url, **kwargs):
        clock.now += open_library.SLOW_CALL_SECONDS + 1
        return FakeResponse(200, {"docs": []})

    scout._send = slow

    assert scout.lookup_isbn("9781466800113") is None
    with pytest.raises(SourceUnavailableError, match="paused"):
        scout.lookup_isbn("9781466800113")


@pytest.mark.parametrize(
    ("headers", "paused_for"),
    [
        ({"Retry-After": "120"}, 120),
        ({}, open_library.RATE_LIMIT_PAUSE_SECONDS),
        ({"Retry-After": "86400"}, open_library.MAX_RATE_LIMIT_PAUSE_SECONDS),
        ({"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}, open_library.RATE_LIMIT_PAUSE_SECONDS),
    ],
)
def test_a_429_pauses_open_library_for_its_retry_after_within_bounds(headers, paused_for):
    clock = Clock()
    scout = OpenLibraryScout(gate=_gate(clock))
    _scripted(scout, FakeResponse(429, None, headers))

    assert scout.search("Cinder", "Marissa Meyer", format="paperback") == {}

    clock.now += paused_for - 1
    with pytest.raises(SourceUnavailableError, match="paused"):
        scout.lookup_isbn("9781466800113")
    clock.now += 2
    _scripted(scout, FakeResponse(200, {"docs": []}))
    assert scout.lookup_isbn("9781466800113") is None


@pytest.mark.parametrize(
    ("answer", "pauses"),
    [
        pytest.param(FakeResponse(500, None), True, id="server_error"),
        pytest.param(requests.ConnectionError("refused"), True, id="refused_connection"),
        pytest.param(FakeResponse(200, ValueError("not json")), True, id="not_json"),
        # A refusal of the client (a User-Agent policy change) repeats on every call.
        pytest.param(FakeResponse(403, None), True, id="forbidden"),
        pytest.param(FakeResponse(401, None), True, id="unauthorized"),
        # A refusal of one request (an odd title: 400, 414) does not repeat for the next title;
        # pausing would silence Open Library for everyone each time that import row retries.
        pytest.param(FakeResponse(400, None), False, id="bad_request"),
        pytest.param(FakeResponse(414, None), False, id="uri_too_long"),
    ],
)
def test_which_failures_pause_open_library(answer, pauses):
    clock = Clock()
    scout = OpenLibraryScout(gate=_gate(clock))
    _scripted(scout, answer)

    with pytest.raises(SourceUnavailableError):
        scout.lookup_isbn("9781466800113")

    _scripted(scout, FakeResponse(200, {"docs": []}))
    if pauses:
        with pytest.raises(SourceUnavailableError, match="paused"):
            scout.lookup_isbn("9781466800113")
    else:
        assert scout.lookup_isbn("9781466800113") is None


def test_a_404_is_no_record_and_no_pause():
    scout = OpenLibraryScout(gate=_gate())
    _scripted(scout, FakeResponse(404, None), FakeResponse(200, {"docs": []}))

    assert scout.lookup_isbn("9781466800113") is None
    assert scout.lookup_isbn("9781466800113") is None


def test_requests_are_paced_one_a_second_across_scouts():
    clock = Clock()
    gate = _gate(clock)
    first, second = OpenLibraryScout(gate=gate), OpenLibraryScout(gate=gate)
    _scripted(first, FakeResponse(200, {"docs": []}))
    _scripted(second, FakeResponse(200, {"docs": []}), FakeResponse(200, {"docs": []}))

    first.lookup_isbn("9781466800113")
    second.lookup_isbn("9781466800113")
    clock.now += 5
    second.lookup_isbn("9781466800113")

    assert clock.slept == [open_library.UNIDENTIFIED_INTERVAL_SECONDS]


def test_a_request_whose_turn_is_too_far_away_is_not_sent_and_reserves_nothing():
    clock = Clock()
    gate = _Gate(clock=clock, sleep=lambda seconds: None, min_interval=1.0, max_wait=2.0)

    for _ in range(3):
        gate.acquire()  # turns at +0, +1, +2
    with pytest.raises(SourceUnavailableError, match="away"):
        gate.acquire()  # +3 is more than 2 s away
    clock.now += 1.5
    gate.acquire()  # the refused request took no turn: +3 is now 1.5 s away


def test_concurrent_requests_get_distinct_turns():
    clock = Clock()
    waits: list[float] = []
    lock = threading.Lock()

    def record(seconds: float) -> None:
        with lock:
            waits.append(seconds)

    gate = _Gate(clock=clock, sleep=record, min_interval=1.0, max_wait=2.0)
    refused: list[str] = []

    def worker():
        try:
            gate.acquire()
        except SourceUnavailableError:
            with lock:
                refused.append("refused")

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(waits) == [1.0, 2.0] and len(refused) == 2


# --- what is sent ---------------------------------------------------------------------------------


PLACEHOLDER_CONTACT = "ops@example.invalid"  # RFC 2606: never a real mailbox


def _sent_headers(monkeypatch, scout: OpenLibraryScout) -> dict:
    seen = {}

    def request(session, method, url, **kwargs):
        seen.update(headers=dict(session.headers), timeout=kwargs.get("timeout"))
        return FakeResponse(200, {"docs": []})

    monkeypatch.setattr(requests.Session, "request", request)
    REAL_SEND(scout, "GET", f"{open_library.BASE_URL}/search.json", params={"isbn": "9781466800113"})
    return seen


@pytest.mark.parametrize(
    ("environ", "user_agent", "interval"),
    [
        pytest.param({}, "Shelfwright (https://shelfwright.app)", 1.0, id="unset"),
        pytest.param({"OPEN_LIBRARY_CONTACT": ""}, "Shelfwright (https://shelfwright.app)", 1.0, id="empty"),
        pytest.param({"OPEN_LIBRARY_CONTACT": "   "}, "Shelfwright (https://shelfwright.app)", 1.0, id="blank"),
        pytest.param(
            {"OPEN_LIBRARY_CONTACT": PLACEHOLDER_CONTACT},
            f"Shelfwright (https://shelfwright.app; {PLACEHOLDER_CONTACT})",
            open_library.IDENTIFIED_INTERVAL_SECONDS,
            id="set",
        ),
        pytest.param(
            {"OPEN_LIBRARY_CONTACT": f"  {PLACEHOLDER_CONTACT} "},
            f"Shelfwright (https://shelfwright.app; {PLACEHOLDER_CONTACT})",
            open_library.IDENTIFIED_INTERVAL_SECONDS,
            id="set_with_spaces",
        ),
    ],
)
def test_the_contact_decides_the_user_agent_and_the_pace_together(monkeypatch, environ, user_agent, interval):
    monkeypatch.delenv("OPEN_LIBRARY_CONTACT", raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)

    gate = _Gate()  # as production builds it: from the environment
    sent = _sent_headers(monkeypatch, OpenLibraryScout(gate=gate))

    assert (sent["headers"]["User-Agent"], gate.min_interval) == (user_agent, interval)
    assert gate.identity == open_library.identity(environ)
    assert sent["timeout"] == md_scout.LIGHT_TIMEOUT


def test_identified_pace_stays_under_three_a_second_and_unidentified_at_one():
    assert 1 / open_library.IDENTIFIED_INTERVAL_SECONDS < 3
    assert open_library.IDENTIFIED_INTERVAL_SECONDS < 0.4  # and actually uses the allowance
    assert open_library.UNIDENTIFIED_INTERVAL_SECONDS == 1.0


@pytest.mark.parametrize(
    "contact",
    [
        "not an address",
        "ops-at-example.invalid",
        "ops@localhost",
        "ops@example.invalid\r\nX-Injected: 1",
        "ops@example.invalid, other@example.invalid",
        "Ops <ops@example.invalid>",
        "ops@example.invalid)",
        "ops@example.invalid; more",
    ],
)
def test_a_contact_that_is_not_a_plain_address_falls_back_to_unidentified_and_is_not_logged(contact, caplog):
    with caplog.at_level("WARNING"):
        who = open_library.identity({"OPEN_LIBRARY_CONTACT": contact})

    assert (who.user_agent, who.min_interval, who.identified) == ("Shelfwright (https://shelfwright.app)", 1.0, False)
    assert "OPEN_LIBRARY_CONTACT is set but is not an email address" in caplog.text
    assert contact not in caplog.text


def test_the_module_gate_is_built_from_the_environment_at_import():
    """Production's one gate: whatever identity it was built with, its pace is that one's."""
    gate = _Gate()
    assert gate.min_interval == gate.identity.min_interval


def test_light_requests_retry_once_and_never_a_slow_read_or_a_429():
    retry = md_scout._LIGHT_RETRY

    assert (retry.total, retry.connect, retry.read, retry.status) == (1, 1, 0, 1)
    assert 429 not in retry.status_forcelist and retry.respect_retry_after_header is False


def test_open_library_never_resends_on_a_5xx():
    """A status retry would go out at once and outside the gate's pacing; a 5xx pauses Open
    Library instead."""
    retry = OpenLibraryScout(gate=_gate())._light_retry

    assert (retry.total, retry.connect, retry.read, retry.status) == (1, 1, 0, 0)


@pytest.mark.parametrize(
    ("pages", "expected"),
    [(448, 448), ("448", None), (448.0, None), (True, None), (0, None), (-3, None), (2**31, None), (None, None)],
)
def test_only_a_plausible_integer_page_count_is_taken(pages, expected):
    scout = OpenLibraryScout(gate=_gate())
    _scripted(
        scout,
        FakeResponse(200, _search_body(_doc("Cinder", ["Marissa Meyer"]))),
        FakeResponse(200, {"entries": [_edition(number_of_pages=pages)]}),
    )

    assert scout.search("Cinder", "Marissa Meyer", format="paperback")["page_count"] == expected


def test_author_names_that_are_not_strings_are_left_out():
    """A list in `author_name` would reach the merge's set of (name, role) and raise there,
    outside the per-scout guard: a 500."""
    scout = OpenLibraryScout(gate=_gate())
    body = _search_body(_doc("Cinder", ["Marissa Meyer", ["nested"], {"name": "x"}, "  ", None]))
    _scripted(scout, FakeResponse(200, body), FakeResponse(200, {"entries": []}))
    manager = md_scout.ScoutManager()
    manager.register_scout(scout, priority=1)

    merged = manager.enrich("Cinder", "Marissa Meyer", format="paperback")

    assert merged["contributors"] == [{"name": "Marissa Meyer", "role": "Author"}]


def test_a_paused_or_paced_out_call_is_a_skip_not_a_failure():
    clock = Clock()
    gate = _Gate(clock=clock, sleep=lambda seconds: None, min_interval=1.0, max_wait=0.5)
    gate.acquire()

    with pytest.raises(md_scout.SourceSkippedError):
        gate.acquire()
    gate.pause(10)
    clock.now += 2
    with pytest.raises(md_scout.SourceSkippedError):
        gate.acquire()


def test_unit_tests_cannot_reach_open_library():
    """test/conftest.py: a scout built the ordinary way fails like a refused connection."""
    scout = OpenLibraryScout()

    assert scout.search("Cinder", "Marissa Meyer", format="paperback") == {}


# --- lookup by ISBN -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "title", "author", "outcome"),
    [
        pytest.param(
            "isbn_cinder_ebook",
            "Cinder (The Lunar Chronicles, #1)",
            "Marissa Meyer",
            isbn_check.CONFIRMED,
            id="the_book",
        ),
        pytest.param(
            "isbn_cinder_excerpt", "Cinder", "Marissa Meyer", isbn_check.REFUTED, id="an_excerpt_filed_under_it"
        ),
        pytest.param(
            "isbn_dungeon_crawler_carl", "Dungeon Crawler Carl", "Matt Dinniman", isbn_check.CONFIRMED, id="dcc"
        ),
        pytest.param("isbn_dungeon_crawler_carl", "Cinder", "Marissa Meyer", isbn_check.REFUTED, id="another_book"),
    ],
)
def test_replayed_isbn_lookup_judged_by_the_guard(name, title, author, outcome):
    fixture = _fixture(name)
    scout = OpenLibraryScout(gate=_gate())
    _replay(scout, fixture["responses"])

    record = scout.lookup_isbn(fixture["asked"]["isbn"])

    assert isbn_check.judge_lookup(record, title=title, author=author)[0] == outcome


def test_isbn_lookup_record_shape():
    fixture = _fixture("isbn_cinder_ebook")
    scout = OpenLibraryScout(gate=_gate())
    _replay(scout, fixture["responses"])

    assert scout.lookup_isbn("9781466800113") == {
        "title": "Cinder",
        "subtitle": "Book One of the Lunar Chronicles",
        "alternative_titles": ["Cinder"],
        "contributors": [{"name": "Marissa Meyer", "role": "Author"}],
    }


@pytest.mark.parametrize(
    "editions",
    [
        pytest.param({"docs": [{"title": "Other", "isbn": ["9780000000099"]}]}, id="another_editions_isbn"),
        pytest.param({"docs": []}, id="no_edition_listed"),
        pytest.param(None, id="no_editions_field"),
    ],
)
def test_isbn_lookup_without_the_edition_that_holds_it_is_no_record(editions):
    """The work's title can be any edition's language ("סינדר" for Cinder): judged alone it
    could refute a correct English ISBN, so a work with no edition holding the ISBN says
    nothing."""
    scout = OpenLibraryScout(gate=_gate())
    _scripted(scout, FakeResponse(200, _search_body(_doc("סינדר", ["Marissa Meyer"], editions=editions))))

    assert scout.lookup_isbn("9781466800113") is None
