"""GH #347: a look-up in the chat asks its book sources at the same time (`ScoutManager.collect(at_once=True)`).

Only the search by ideas asks so (`ideas/finds._look_up` → `look_up_book` → `enrich_fast` → `_run_scouts`). Every other
caller asks one source after the other, as before: the import, adding a book, the edition fill (whose `must_answer`
stops at a Hardcover that did not answer) and the operator's edition sweep, which plans the fill.

The probes here measure the rule itself: how many requests are in flight at once, per source and in all.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from agentic_librarian.core import background, request_tally, turn_context
from agentic_librarian.core.background import TimeLeft
from agentic_librarian.enrichment import two_phase
from agentic_librarian.scouts import metadata_scout as md_scout
from agentic_librarian.scouts.errors import RequiredSourceUnavailableError, SourceUnavailableError

# A thread that raises is a failure here, not a line in the output.
pytestmark = pytest.mark.filterwarnings("error::pytest.PytestUnhandledThreadExceptionWarning")

TITLE = "The Eye of the World"
AUTHOR = "Robert Jordan"
ISBN = "9780812511819"
OTHER_ISBN = "9780765334336"


def _people(*names: str) -> list[dict]:
    return [{"name": name, "role": "Author"} for name in names]


def _record(**more: Any) -> dict:
    return {"title": TITLE, "contributors": _people(AUTHOR), "direct_candidate": True, **more}


class _Probe:
    """How many requests are in flight, per source and in all, and the most there ever were."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._now: Counter[str] = Counter()
        self.most: Counter[str] = Counter()
        self.most_in_all = 0
        self.started: list[str] = []

    @contextmanager
    def request(self, source: str) -> Iterator[None]:
        with self._lock:
            self._now[source] += 1
            self.started.append(source)
            self.most[source] = max(self.most[source], self._now[source])
            self.most_in_all = max(self.most_in_all, sum(self._now.values()))
        try:
            yield
        finally:
            with self._lock:
                self._now[source] -= 1

    def in_flight(self) -> int:
        with self._lock:
            return sum(self._now.values())


class _Source(md_scout.BaseScout):
    """A catalog source with a scripted answer, that notes what it saw in its own thread."""

    catalog_record = True

    def __init__(
        self,
        name: str,
        answer: dict | BaseException,
        probe: _Probe,
        *,
        delay: float = 0.0,
        barrier: threading.Barrier | None = None,
        release: threading.Event | None = None,
    ) -> None:
        super().__init__()
        self.source_name = name
        self.answer, self.probe, self.delay, self.barrier, self.release = answer, probe, delay, barrier, release
        self.calls: list[tuple] = []
        self.seen: list[dict] = []
        self.finished = threading.Event()

    def search(self, title: str, author: str, **kwargs: Any) -> dict:
        try:
            self.calls.append((title, author, kwargs))
            self.seen.append(
                {
                    "left": background.seconds_left_here(),
                    "over": turn_context.turn_over(),
                    "thread": threading.current_thread().name,
                }
            )
            with self.probe.request(self.source_name):
                if self.barrier is not None:
                    self.barrier.wait()
                if self.release is not None:
                    self.release.wait(5)
                time.sleep(self.delay)
            if isinstance(self.answer, BaseException):
                raise self.answer
            return dict(self.answer)
        finally:
            self.finished.set()


class _Verifier(_Source):
    """A source that can also look an ISBN up (the cross-check, GH #201): Open Library's place, asked first."""

    isbn_lookup_order = 0

    def __init__(self, *args: Any, by_isbn: dict | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.by_isbn = by_isbn
        self.isbn_lookups: list[tuple[str, str, int]] = []

    def lookup_isbn(self, isbn: str) -> dict | None:
        self.isbn_lookups.append((isbn, threading.current_thread().name, self.probe.in_flight()))
        return dict(self.by_isbn) if self.by_isbn else None


class _Hardcover(md_scout.HardcoverScout):
    """The real class (`corroborate` looks for it) with its search and its lookup by ISBN scripted."""

    def __init__(self, answer: dict | BaseException, probe: _Probe, *, by_isbn: dict | None = None, **kw: Any) -> None:
        super().__init__(api_key="scripted")
        self.source_name = "HardcoverScout"
        self._inner = _Source("HardcoverScout", answer, probe, **kw)
        self.by_isbn = by_isbn
        self.isbns_asked: list[tuple[str, str]] = []

    @property
    def calls(self) -> list[tuple]:
        return self._inner.calls

    @property
    def seen(self) -> list[dict]:
        return self._inner.seen

    def search(self, title: str, author: str, **kwargs: Any) -> dict:
        return self._inner.search(title, author, **kwargs)

    def lookup_by_isbn(self, isbn: str, title: str, **kwargs: Any) -> dict:
        self.isbns_asked.append((isbn, threading.current_thread().name))
        return dict(self.by_isbn or {})


def _manager(*scouts: md_scout.BaseScout) -> md_scout.ScoutManager:
    manager = md_scout.ScoutManager()
    for priority, scout in enumerate(scouts, start=1):
        manager.register_scout(scout, priority=priority)
    return manager


def _names(found: list[tuple[md_scout.BaseScout, dict]]) -> list[tuple[str, dict]]:
    return [(scout.source_name, answer) for scout, answer in found]


# --- the rule itself ---------------------------------------------------------------------------------------------------


def test_at_once_the_three_sources_are_in_flight_together():
    probe = _Probe()
    # Each source waits until all three are in a request: only sources asked at the same time get past it.
    barrier = threading.Barrier(3, timeout=3)
    scouts = [
        _Hardcover(_record(isbn_13=ISBN), probe, barrier=barrier),
        _Source("GoogleBooksScout", _record(page_count=400), probe, barrier=barrier),
        _Source("OpenLibraryScout", _record(publication_date="1990-01-15"), probe, barrier=barrier),
    ]

    found = _manager(*scouts).collect(TITLE, AUTHOR, "ebook", at_once=True)

    assert probe.most_in_all == 3
    assert probe.most == Counter({"HardcoverScout": 1, "GoogleBooksScout": 1, "OpenLibraryScout": 1})
    assert _names(found) == [
        ("HardcoverScout", _record(isbn_13=ISBN)),
        ("GoogleBooksScout", _record(page_count=400)),
        ("OpenLibraryScout", _record(publication_date="1990-01-15")),
    ]
    for scout in scouts:
        assert scout.calls == [(TITLE, AUTHOR, {"format": "ebook"})]
    threads = {scout.seen[0]["thread"] for scout in scouts}
    assert len(threads) == 3 and threading.current_thread().name not in threads


def test_by_default_the_sources_are_asked_one_after_another_in_the_callers_thread():
    probe = _Probe()
    scouts = [
        _Hardcover(_record(isbn_13=ISBN), probe, delay=0.02),
        _Source("GoogleBooksScout", _record(page_count=400), probe, delay=0.02),
        _Source("OpenLibraryScout", _record(), probe, delay=0.02),
    ]

    found = _manager(*scouts).collect(TITLE, AUTHOR, "ebook")

    assert probe.most_in_all == 1
    assert probe.started == ["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"]
    assert [name for name, _answer in _names(found)] == probe.started
    assert {scout.seen[0]["thread"] for scout in scouts} == {threading.current_thread().name}


def test_at_once_with_must_answer_is_refused_before_any_source_is_asked():
    probe = _Probe()
    hardcover = _Hardcover(_record(), probe)

    with pytest.raises(ValueError, match="must_answer"):
        _manager(hardcover).collect(TITLE, AUTHOR, "ebook", at_once=True, must_answer=("HardcoverScout",))

    assert hardcover.calls == [] and probe.started == []


def test_at_once_asks_only_the_scouts_the_sequential_path_would():
    probe = _Probe()
    catalog = _Source("GoogleBooksScout", _record(page_count=1), probe)
    model = _Source("Model", {"narrator_names": ["Someone"]}, probe)
    model.catalog_record = False

    found = _manager(catalog, model).collect(TITLE, AUTHOR, "ebook", catalog=True, at_once=True)

    assert _names(found) == [("GoogleBooksScout", _record(page_count=1))]
    assert model.calls == []


# --- the same answer as the sequential path ----------------------------------------------------------------------------


def _scenario(name: str, probe: _Probe, barrier: threading.Barrier | None = None) -> list[md_scout.BaseScout]:
    """Three sources that finish in the reverse of their priority when asked at once. With ``barrier`` each waits
    until all three are in a request, so the overlap is made rather than hoped for."""
    answers: dict[str, dict | BaseException] = {
        "HardcoverScout": _record(isbn_13=ISBN, genres=["Fantasy"], page_count=800),
        "GoogleBooksScout": _record(isbn_13=ISBN, page_count=782, description="A boy from a village."),
        "OpenLibraryScout": _record(publication_date="1990-01-15"),
    }
    if name == "one_raises":
        answers["GoogleBooksScout"] = RuntimeError("boom")
    elif name == "one_does_not_answer":
        answers["OpenLibraryScout"] = SourceUnavailableError("Open Library: HTTP 503")
    elif name == "one_finds_nothing":
        answers["HardcoverScout"] = {}
    elif name == "two_isbns":
        answers["GoogleBooksScout"] = _record(isbn_13=OTHER_ISBN, page_count=782)
    return [
        _Hardcover(answers["HardcoverScout"], probe, delay=0.06, barrier=barrier),
        _Source("GoogleBooksScout", answers["GoogleBooksScout"], probe, delay=0.03, barrier=barrier),
        _Verifier("OpenLibraryScout", answers["OpenLibraryScout"], probe, by_isbn=_record(), barrier=barrier),
    ]


@pytest.mark.parametrize(
    "scenario", ["all_answer", "one_raises", "one_does_not_answer", "one_finds_nothing", "two_isbns"]
)
def test_at_once_gives_the_sequential_answer_and_merged_row(scenario):
    in_turn_manager = _manager(*_scenario(scenario, _Probe()))
    at_once_scouts = _scenario(scenario, probe := _Probe(), threading.Barrier(3, timeout=3))
    at_once_manager = _manager(*at_once_scouts)

    in_turn = in_turn_manager.collect(TITLE, AUTHOR, "ebook")
    at_once = at_once_manager.collect(TITLE, AUTHOR, "ebook", at_once=True)

    assert _names(at_once) == _names(in_turn)
    assert at_once_manager.merge(at_once, title=TITLE, author=AUTHOR, format="ebook") == in_turn_manager.merge(
        in_turn, title=TITLE, author=AUTHOR, format="ebook"
    )
    assert at_once_manager.enrich(TITLE, AUTHOR, "ebook", at_once=True) == in_turn_manager.enrich(
        TITLE, AUTHOR, "ebook"
    )
    assert probe.most_in_all == 3


def test_the_isbn_cross_check_runs_after_every_source_answered_in_the_callers_thread():
    probe = _Probe()
    hardcover = _Hardcover(_record(isbn_13=ISBN), probe, delay=0.05)
    open_library = _Verifier("OpenLibraryScout", _record(), probe, by_isbn=_record())

    row = _manager(hardcover, open_library).enrich(TITLE, AUTHOR, "ebook", at_once=True)

    assert row["isbn_13"] == ISBN
    assert open_library.isbn_lookups == [(ISBN, threading.current_thread().name, 0)]


def test_corroborate_still_replaces_a_contradicted_hardcover_record_after_the_others_answered():
    probe = _Probe()
    comic = {
        "title": "Robert Jordan's Wheel of Time: Eye of the World #1",
        "alternative_titles": ["The Eye of the World: Book One of The Wheel of Time"],
        "contributors": _people("Robert Jordan", "Chuck Dixon"),
        "genres": {"fantasy", "comics", "comics-graphic-novels"},
        "isbn_13": "9781613770009",
        "direct_candidate": True,
        "hardcover_book_id": 706485,
    }
    novel = {**_record(isbn_13=ISBN, genres={"fantasy"}), "hardcover_book_id": 77104, "found_by_isbn": ISBN}
    google = _record(isbn_13=ISBN, genres=["Fiction"])

    results = []
    for at_once in (False, True):
        hardcover = _Hardcover(comic, probe, by_isbn=novel)
        found = _manager(hardcover, _Source("GoogleBooksScout", google, probe, delay=0.03)).collect(
            TITLE, AUTHOR, "Paperback", at_once=at_once
        )
        assert hardcover.isbns_asked == [(ISBN, threading.current_thread().name)]
        results.append([(name, answer.get("hardcover_book_id")) for name, answer in _names(found)])

    assert results[0] == results[1] == [("HardcoverScout", 77104), ("GoogleBooksScout", None)]


def test_corroborate_still_drops_a_contradicted_record_that_nothing_replaces():
    comic = {
        "title": "Robert Jordan's Wheel of Time: Eye of the World #1",
        "alternative_titles": ["The Eye of the World: Book One of The Wheel of Time"],
        "contributors": _people("Robert Jordan", "Chuck Dixon"),
        "genres": {"fantasy", "comics"},
        "isbn_13": "9781613770009",
        "direct_candidate": True,
    }
    google = _record(isbn_13=ISBN, genres=["Fiction"])
    results = []
    for at_once in (False, True):
        probe = _Probe()
        found = _manager(_Hardcover(comic, probe), _Source("GoogleBooksScout", google, probe)).collect(
            TITLE, AUTHOR, "Paperback", at_once=at_once
        )
        results.append(_names(found))

    assert results[0] == results[1] == [("GoogleBooksScout", google)]


# --- a late source ------------------------------------------------------------------------------------------------------


class _Response:
    def __init__(self, body: dict) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return self._body


class _Transport:
    """Stands in for a scout's `requests.Session`: notes each request it is given."""

    def __init__(self, body: dict) -> None:
        self.body = body
        self.sent: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def request(self, method: str, url: str, **kwargs: Any) -> _Response:
        with self._lock:
            self.sent.append((method, url))
        return _Response(self.body)


class _SlowApi(md_scout.APIScout):
    """A source that sends one request, is held up, and then would send a second one."""

    def __init__(self, release: threading.Event) -> None:
        super().__init__(api_key=None)
        self.source_name = "OpenLibraryScout"
        self.release = release
        self._session = _Transport({"title": TITLE})
        self.finished = threading.Event()
        self.second: dict | None = None

    def search(self, title: str, author: str, **kwargs: Any) -> dict:
        try:
            first = self._make_request("GET", "https://example.invalid/search")
            self.release.wait(5)
            self.second = self._make_request("GET", "https://example.invalid/editions")
            return {**_record(), **first}
        finally:
            self.finished.set()


def test_a_late_source_is_left_behind_and_its_thread_sends_and_adds_nothing_afterwards():
    probe = _Probe()
    release = threading.Event()
    slow = _SlowApi(release)
    hardcover = _Hardcover(_record(isbn_13=ISBN), probe)
    google = _Source("GoogleBooksScout", _record(page_count=400), probe)
    manager = _manager(hardcover, google, slow)

    started = time.monotonic()
    with background.within(TimeLeft(0.4)):
        found = manager.collect(TITLE, AUTHOR, "ebook", at_once=True)
    waited = time.monotonic() - started
    answered = list(found)
    release.set()
    assert slow.finished.wait(5)

    assert waited < 1.5
    assert (
        _names(found)
        == _names(answered)
        == [
            ("HardcoverScout", _record(isbn_13=ISBN)),
            ("GoogleBooksScout", _record(page_count=400)),
        ]
    )
    assert slow._session.sent == [("GET", "https://example.invalid/search")]  # the second was never sent
    assert slow.second == {}


def test_a_late_source_is_also_left_out_of_the_merged_row():
    release = threading.Event()
    slow = _SlowApi(release)
    probe = _Probe()
    manager = _manager(_Hardcover(_record(isbn_13=ISBN), probe), slow)
    with background.within(TimeLeft(0.3)):
        row = manager.enrich(TITLE, AUTHOR, "ebook", at_once=True)
    release.set()
    assert slow.finished.wait(5)

    assert row["source_priority"] == ["HardcoverScout"]


def test_with_no_time_left_no_source_is_asked():
    probe = _Probe()
    scouts = [_Hardcover(_record(), probe), _Source("GoogleBooksScout", _record(), probe)]
    with background.within(TimeLeft(0)):
        found = _manager(*scouts).collect(TITLE, AUTHOR, "ebook", at_once=True)

    assert found == [] and probe.started == []


def test_when_the_reader_leaves_the_wait_ends_and_the_late_source_is_left_out():
    probe = _Probe()
    release = threading.Event()
    late = _Source("OpenLibraryScout", _record(), probe, release=release)
    over: Future[None] = Future()
    token = turn_context.current_turn_over.set(over)
    try:
        threading.Timer(0.2, over.set_result, args=(None,)).start()
        started = time.monotonic()
        with background.within(TimeLeft(10)):
            found = _manager(_Source("GoogleBooksScout", _record(), probe), late).collect(
                TITLE, AUTHOR, "ebook", at_once=True
            )
        waited = time.monotonic() - started
    finally:
        turn_context.current_turn_over.reset(token)
        release.set()
    assert late.finished.wait(5)

    assert waited < 2
    assert _names(found) == [("GoogleBooksScout", _record())]


# --- what each source's thread sees -------------------------------------------------------------------------------------


def test_each_sources_thread_sees_the_callers_time_limit_and_turn():
    probe = _Probe()
    scouts = [_Source(name, _record(), probe) for name in ("HardcoverScout", "GoogleBooksScout", "OpenLibraryScout")]
    over: Future[None] = Future()
    token = turn_context.current_turn_over.set(over)
    try:
        with background.within(TimeLeft(5)):
            _manager(*scouts).collect(TITLE, AUTHOR, "ebook", at_once=True)
    finally:
        turn_context.current_turn_over.reset(token)

    for scout in scouts:
        (seen,) = scout.seen
        assert seen["over"] is over
        assert seen["left"] is not None and 0 < seen["left"] <= 5
        assert seen["thread"] != threading.current_thread().name


class _CountedHardcover(md_scout.HardcoverScout):
    """The real request path of Hardcover (`_make_request`, which counts), over a stand-in transport: two POSTs."""

    def __init__(self) -> None:
        super().__init__(api_key="scripted")
        self._session = _Transport({"data": {}})

    def search(self, title: str, author: str, **kwargs: Any) -> dict:
        self._make_request("POST", "https://api.hardcover.app/v1/graphql", json={})
        self._make_request("POST", "https://api.hardcover.app/v1/graphql", json={})
        return _record()


@pytest.mark.parametrize("role", [None, "scouts"])
def test_hardcovers_requests_are_counted_once_each_for_the_callers_role_as_in_sequence(role):
    totals = []
    for at_once in (False, True):
        tally = request_tally.Tally()
        probe = _Probe()
        manager = _manager(_CountedHardcover(), _Source("GoogleBooksScout", _record(), probe))
        with request_tally.counting(tally):
            if role is None:
                manager.collect(TITLE, AUTHOR, "ebook", at_once=at_once)
            else:
                with request_tally.as_role(role):
                    manager.collect(TITLE, AUTHOR, "ebook", at_once=at_once)
        totals.append(tally.counts())

    expected_role = role or "look_ups"
    assert totals[0] == totals[1]
    assert totals[1][expected_role]["sent"] == 2
    assert sum(counts["sent"] for counts in totals[1].values()) == 2


# --- who asks at once, and who still asks in turn -----------------------------------------------------------------------


class _Sessions:
    """A database manager whose sessions are counted while they are open."""

    def __init__(self) -> None:
        self.open = 0
        self._lock = threading.Lock()

    @contextmanager
    def get_session(self) -> Iterator[MagicMock]:
        with self._lock:
            self.open += 1
        try:
            yield MagicMock()
        finally:
            with self._lock:
                self.open -= 1


def _probing_sources(probe: _Probe, sessions: _Sessions, barrier: threading.Barrier | None = None) -> list:
    """Three sources that find nothing, and note how many sessions were open while each was asked."""
    open_while_asked: list[int] = []

    class _Noting(_Source):
        def search(self, title: str, author: str, **kwargs: Any) -> dict:
            open_while_asked.append(sessions.open)
            return super().search(title, author, **kwargs)

    scouts = [
        _Noting(name, {}, probe, delay=0.02, barrier=barrier)
        for name in ("HardcoverScout", "GoogleBooksScout", "OpenLibraryScout")
    ]
    return [scouts, open_while_asked]


def _fast_manager_of(scouts: list) -> md_scout.ScoutManager:
    return _manager(*scouts)


def test_enrich_fast_for_the_search_asks_at_once_with_no_session_open(monkeypatch):
    probe, sessions = _Probe(), _Sessions()
    scouts, open_while_asked = _probing_sources(probe, sessions, threading.Barrier(3, timeout=3))
    monkeypatch.setattr(two_phase, "db_manager", sessions)
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _fast_manager_of(scouts))

    with background.within(TimeLeft(5)):
        result = two_phase.enrich_fast(TITLE, AUTHOR, "ebook", may_store=lambda row: True, sources_at_once=True)

    assert result is None  # nothing found, and a caller with may_store never searches the web
    assert probe.most_in_all == 3
    assert open_while_asked == [0, 0, 0]  # open_sessions_during_scout == 0


def test_enrich_fast_as_the_import_worker_calls_it_asks_in_turn(monkeypatch):
    probe, sessions = _Probe(), _Sessions()
    scouts, open_while_asked = _probing_sources(probe, sessions)
    monkeypatch.setattr(two_phase, "db_manager", sessions)
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _fast_manager_of(scouts))
    monkeypatch.setattr(two_phase.web_fallback, "rescue", lambda *a, **k: None)

    data = {"title": TITLE, "author": AUTHOR, "fmt": "ebook"}
    assert two_phase.enrich_fast(data["title"], data["author"], data["fmt"]) is None  # imports/worker.py

    assert probe.most_in_all == 1
    assert probe.started == ["HardcoverScout", "GoogleBooksScout", "OpenLibraryScout"]
    assert open_while_asked == [0, 0, 0]


def test_the_edition_fill_and_the_sweeps_fill_still_ask_in_turn_and_stop_at_hardcover(monkeypatch):
    """`complete_edition` (queued by a read, a history edit and the operator's sweep) asks through `_scout_edition`."""
    for authors in ([AUTHOR], [AUTHOR, "Brandon Sanderson"]):
        probe = _Probe()
        scouts = [
            _Hardcover(_record(isbn_13=ISBN), probe, delay=0.02),
            _Source("GoogleBooksScout", _record(page_count=1), probe, delay=0.02),
        ]
        monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda scouts=scouts: _manager(*scouts))
        two_phase._scout_edition(uuid4(), TITLE, authors, "ebook")
        assert probe.most_in_all == 1, authors
        assert probe.started[:2] == ["HardcoverScout", "GoogleBooksScout"]

    probe = _Probe()
    google = _Source("GoogleBooksScout", _record(page_count=1), probe)
    failing = _Hardcover(SourceUnavailableError("Hardcover did not answer"), probe)
    monkeypatch.setattr(two_phase, "create_completion_scout_manager", lambda: _manager(failing, google))
    with pytest.raises(RequiredSourceUnavailableError):
        two_phase._scout_edition(uuid4(), TITLE, [AUTHOR], "ebook")
    assert google.calls == []  # stopped at Hardcover, as before


def test_only_the_searchs_look_up_asks_at_once(monkeypatch):
    from agentic_librarian.ideas import finds
    from agentic_librarian.mcp import server

    asked: list[dict] = []
    monkeypatch.setattr(two_phase, "enrich_fast", lambda *a, **k: asked.append(k))

    server.look_up_book(TITLE, AUTHOR, "ebook")
    server.enrich_and_persist_work(TITLE, AUTHOR)
    assert asked == [{}, {}]

    asked.clear()
    seen: list[dict] = []

    def look_up_book(title: str, author: str, fmt: str, may_store: Any = None, **kwargs: Any) -> None:
        seen.append(kwargs)
        return None

    monkeypatch.setattr(server, "look_up_book", look_up_book)
    reader = SimpleNamespace(state=SimpleNamespace(give_room_back=lambda: None))
    find = SimpleNamespace(title=TITLE, author=AUTHOR, year=None)
    assert finds._look_up(find, MagicMock(), reader, TimeLeft(5), MagicMock(), 0) == "not_found"
    assert seen == [{"sources_at_once": True}]


def test_look_up_book_passes_the_wish_on(monkeypatch):
    from agentic_librarian.mcp import server

    asked: list[dict] = []
    monkeypatch.setattr(two_phase, "enrich_fast", lambda *a, **k: asked.append(k))

    server.look_up_book(TITLE, AUTHOR, "ebook", lambda row: True, sources_at_once=True)

    assert len(asked) == 1 and asked[0]["sources_at_once"] is True and callable(asked[0]["may_store"])


# --- two look-ups of one book at the same time --------------------------------------------------------------------------


def test_two_ideas_naming_one_book_at_once_claim_it_once():
    from agentic_librarian.ideas.turn_state import BookName, TurnState

    state = TurnState()
    start = threading.Barrier(8, timeout=3)
    answers: list[str | None] = []
    lock = threading.Lock()

    def claim(title: str) -> None:
        start.wait()
        answer = state.why_not_try(1, BookName.of(title, [AUTHOR]))
        with lock:
            answers.append(answer)

    threads = [threading.Thread(target=claim, args=(TITLE if n % 2 else TITLE.upper(),)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)

    assert sorted(answers, key=str) == [None, *["same_book"] * 7]


class _PgSessions:
    """Sessions of a Postgres-like database: `pg_advisory_xact_lock` holds its key until the session ends, as a
    transaction-scoped lock does, and the works stored are seen by every session."""

    def __init__(self) -> None:
        self.works: dict[tuple[str, str], str] = {}
        self.statements: list[tuple[str, str]] = []
        self._keys: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _key(self, key: str) -> threading.Lock:
        with self._guard:
            return self._keys.setdefault(key, threading.Lock())

    @contextmanager
    def get_session(self) -> Iterator[Any]:
        held: list[threading.Lock] = []
        sessions = self

        class _Session:
            def get_bind(self) -> Any:
                return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

            def execute(self, statement: Any, params: dict) -> None:
                sessions.statements.append((str(statement), threading.current_thread().name))
                lock = sessions._key(params["k"])
                lock.acquire()
                held.append(lock)

            def flush(self) -> None:
                return None

        try:
            yield _Session()
        finally:
            for lock in reversed(held):
                lock.release()


def test_two_look_ups_of_one_book_at_once_store_one_work(monkeypatch):
    """Both have their sources' answers before either writes: the advisory lock and the re-check inside it let one
    store the book, and the other finds it (GH #95, unchanged by asking the sources at once)."""
    db = _PgSessions()
    monkeypatch.setattr(two_phase, "db_manager", db)
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: db.works.get((title, author)))
    stored: list[str] = []

    def persist(session: Any, row: dict) -> SimpleNamespace:
        time.sleep(0.05)  # a write that takes a moment, so the other waits on the lock rather than missing it
        work_id = f"work-{len(stored) + 1}"
        stored.append(work_id)
        db.works[(row["Title"], row["Author_1"])] = work_id
        return SimpleNamespace(id=work_id, metadata_source=None)

    monkeypatch.setattr(two_phase, "_persist_row", persist)
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_plan_series", lambda row: row.__setitem__("work_series", []))
    monkeypatch.setattr(two_phase.web_fallback, "mark", lambda *a, **k: None)
    probe = _Probe()
    monkeypatch.setattr(
        two_phase,
        "create_fast_scout_manager",
        lambda: _manager(_Source("HardcoverScout", _record(), probe), _Source("GoogleBooksScout", _record(), probe)),
    )
    before_the_write = threading.Barrier(2, timeout=5)
    calls = threading.local()

    def may_store(row: dict) -> bool:
        calls.n = getattr(calls, "n", 0) + 1
        if calls.n == 2:  # its second question comes right before the write
            before_the_write.wait()
        return True

    results: list[Any] = []

    def look_up() -> None:
        with background.within(TimeLeft(10)):
            results.append(two_phase.enrich_fast(TITLE, AUTHOR, "ebook", may_store=may_store, sources_at_once=True))

    threads = [threading.Thread(target=look_up, name=f"look-up-{n}") for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert stored == ["work-1"]
    assert sorted(results, key=lambda r: r[1]) == [("work-1", False), ("work-1", True)]
    locks = [statement for statement, _thread in db.statements]
    assert locks and all("pg_advisory_xact_lock" in statement for statement in locks)
    assert {thread for _statement, thread in db.statements} == {"look-up-0", "look-up-1"}


# --- Open Library's pause, which every caller in the process shares -----------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _OpenLibraryAnswer:
    def __init__(self, status: int) -> None:
        self.status_code = status
        self.headers: dict[str, str] = {}

    def json(self) -> dict:
        return {"docs": []}


@pytest.fixture
def open_library(monkeypatch):
    """The real fast tier with Open Library's process-wide gate on a clock of its own; Hardcover and Google Books
    find nothing. ``answer(status, seconds)`` sets what each Open Library request gets and how long it takes."""
    from agentic_librarian.scouts import open_library as ol

    clock = _Clock()
    gate = ol._Gate(clock=clock, sleep=lambda seconds: None, min_interval=0.0)
    monkeypatch.setattr(ol, "_GATE", gate)
    monkeypatch.setattr(md_scout.HardcoverScout, "search", lambda self, title, author, **kw: {})
    monkeypatch.setattr(md_scout.GoogleBooksScout, "search", lambda self, title, author, **kw: {})
    monkeypatch.setattr(two_phase, "db_manager", _Sessions())
    monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: None)
    monkeypatch.setattr(two_phase.web_fallback, "rescue", lambda *a, **k: None)
    script = {"status": 200, "seconds": 0.0, "hold": None}

    def send(self, method: str, url: str, **kwargs: Any) -> _OpenLibraryAnswer:
        if script["hold"] is not None:
            script["hold"].wait(5)
        clock.now += script["seconds"]
        return _OpenLibraryAnswer(script["status"])

    monkeypatch.setattr(ol.OpenLibraryScout, "_send", send)

    def answer(status: int, seconds: float, hold: threading.Event | None = None) -> None:
        script.update(status=status, seconds=seconds, hold=hold)

    return SimpleNamespace(gate=gate, clock=clock, answer=answer)


def _paused(open_library: SimpleNamespace) -> bool:
    return open_library.gate._paused_until > open_library.clock.now


def test_a_slow_open_library_answer_in_the_searchs_look_up_pauses_nobody(open_library):
    open_library.answer(200, seconds=7.0)

    with background.within(TimeLeft(5)):
        two_phase.enrich_fast(TITLE, AUTHOR, "ebook", may_store=lambda row: True, sources_at_once=True)

    assert open_library.clock.now == 7.0  # it was asked, and was slow
    assert not _paused(open_library)


def test_a_left_behind_open_library_thread_that_answers_slowly_pauses_nobody(open_library):
    hold = threading.Event()
    open_library.answer(200, seconds=7.0, hold=hold)

    with background.within(TimeLeft(0.3)):
        found = _fast_collect_at_once()
    hold.set()
    deadline = time.monotonic() + 5
    while open_library.clock.now < 7.0 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.05)

    assert found == []
    assert open_library.clock.now == 7.0
    assert not _paused(open_library)


def _fast_collect_at_once() -> list:
    from agentic_librarian.orchestration.scout_tiers import create_fast_scout_manager

    return create_fast_scout_manager().collect(TITLE, AUTHOR, "ebook", at_once=True)


def test_an_open_library_refusal_in_the_searchs_look_up_still_pauses_it(open_library):
    open_library.answer(503, seconds=0.1)

    with background.within(TimeLeft(5)):
        two_phase.enrich_fast(TITLE, AUTHOR, "ebook", may_store=lambda row: True, sources_at_once=True)

    assert _paused(open_library)


def test_a_slow_open_library_answer_in_the_import_still_pauses_it_for_everybody(open_library):
    open_library.answer(200, seconds=7.0)

    two_phase.enrich_fast(TITLE, AUTHOR, "ebook")  # imports/worker.py, no time limit

    assert open_library.clock.now >= 7.0
    assert _paused(open_library)
