"""A made-up world for `find_books` (GH #347): a reader, a library, a web and two models that answer as they are told.

Real: the tool, the helpers' calls down to the provider's one function, the catalog's search and its rules, the fast
look-up with its order of steps, the turn's context. Made up: what the models answer, the statements (the library of
`ideas_harness.py` answers them), what the book sources know, and the database's sessions, which are counted for each
thread: a thread that asks a model, the web or a source may hold none.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents import helpers
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.core import request_tally
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user, get_required_user_id
from agentic_librarian.db.session import pool_share_held
from agentic_librarian.enrichment import two_phase
from agentic_librarian.ideas import cycle, finds, scouts
from agentic_librarian.ideas import names as catalog_names
from agentic_librarian.ideas.answer import Brainstorm
from agentic_librarian.ideas.critic import Judged, Taste, Verdicts
from agentic_librarian.ideas.cycle import Limits
from agentic_librarian.ideas.turn_state import TurnState
from agentic_librarian.ideas.web import WebBook, WebFinds
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile.ranking import Catalog, ProfileInputs
from agentic_librarian.reader_profile.record import ReaderRecord
from test.unit.ideas_harness import READER, TODAY, Book, Library, _install, _Session, brainstorm, idea, key

HEIST, CREW, MASK, WAR = "The Heist / Long Con", "Assembling the Crew", "The Masquerade", "War"
CLOSE = idea(HEIST, CREW, MASK, kind="heist novel")
OTHER = idea("The Siege", "Last Stand", "Comrades", kind="siege story")
STRETCH = idea("The Garden", "Old Letters", "A Late Friendship", kind="garden memoir", reach="stretch")
THREE = brainstorm(CLOSE, OTHER, STRETCH)
SOURCE = {"genres": ["Thriller"], "original_publication_year": 2025}
UNRELATED = Book("Unrelated", (WAR,))  # a catalog without any story element has no names for the Analyst


def vault(title: str = "Vault", *, best: bool = False, **more) -> Book:
    """A good match for the first idea; the best one with all three of its elements."""
    return Book(title, (HEIST, CREW, *([MASK] if best else [])), **more)


def siege(title: str = "Siege", **more) -> Book:
    """A good match for the second."""
    return Book(title, ("The Siege", "Last Stand"), **more)


def garden(title: str = "Garden", **more) -> Book:
    """A good match for the stretch."""
    return Book(title, ("The Garden", "Old Letters"), **more)


PROFILE = {
    "books_read": 40,
    "books_rated": 30,
    "basis": "ratings",
    "tropes": [{"trope": "War", "books": 9, "liked": 6, "rated_low": 1}],
    "genres": [{"genre": "Thriller", "books": 20}],
    "style": {"books_tagged": 0, "usual": {}, "tags": []},
}


def hc_doc(
    title: str, author: str = "Hal Cover", year: int = 2024, says: str = "Hardcover's blurb.", genres: tuple = ()
) -> dict:
    """A book as Hardcover's search names it."""
    return {
        "title": title,
        "author_names": [author],
        "contributions": [{"contribution": None, "author": {"name": author}}],
        "release_year": year,
        "description": says,
        "genres": list(genres),
        "featured_series_position": None,
        "compilation": False,
    }


def hc_new(title: str, author: str = "Nell Newman", released: str = "2026-12-01", says: str = "", genres=()) -> dict:
    """A book as Hardcover's list of new releases names it."""
    return {
        "title": title,
        "release_date": released,
        "description": says or None,
        "contributions": [{"contribution": "Author", "author": {"name": author}}],
        "genres": [{"tag": genre} for genre in genres],
        "moods": [],
        "featured_book_series": None,
        "compilation": False,
    }


def ol_doc(title: str, author: str = "Olive Library", year: int = 2010, subjects=("Survival",)) -> dict:
    """A book as Open Library's search names it."""
    return {"title": title, "author_name": [author], "first_publish_year": year, "subject": list(subjects)}


def web_book(
    title: str, author: str = "Wil Webb", year: int | None = 2025, says: str = "The pages praise it."
) -> WebBook:
    """A book as the web names it."""
    return WebBook(title=title, author=author, year=year, pages_say=says)


NO_TASTE = Taste(ReaderRecord(ProfileInputs([], [], Catalog({}, 0), {}, {}, (), ())))


def told_books(text: str) -> dict[str, str]:
    """{title: number} of the books that the Critic was told of."""
    return {title: label for label, title in re.findall(r'^(B\d+)\. "(.+?)" by ', text, re.MULTILINE)}


@dataclass
class Says:
    """What the made-up Critic answers, by title. It keeps what is not named, and ranks in the order it was told.

    Attributes:
        out: {title: (reason, entry)} of the books it wants out.
        best_first: The titles it ranks first.
        silent_on: The titles it does not mention.
    """

    out: dict[str, tuple[str, str]] = field(default_factory=dict)
    best_first: tuple[str, ...] = ()
    silent_on: tuple[str, ...] = ()

    def answer(self, text: str) -> Verdicts:
        """Its answer to one request."""
        told = {title: label for title, label in told_books(text).items() if title not in self.silent_on}
        ranked = [title for title in (*self.best_first, *told) if title in told and title not in self.out]
        return Verdicts(
            books=[
                Judged(
                    book=label,
                    check="Its facts.",
                    leave_out=self.out.get(title, ("no", ""))[0],
                    entry=self.out.get(title, ("no", ""))[1],
                    why_it_suits="" if title in self.out else f"{title} is one for you.",
                )
                for title, label in told.items()
            ],
            best_first=[told[title] for title in dict.fromkeys(ranked)],
        )


@dataclass
class World:
    """What there is, and what was done with it.

    Attributes:
        library: The catalog and the reader's side of it.
        brainstorm: What the Analyst answers; an exception or a `HelperAnswer` for one that fails.
        web: The books the web has for each kind of idea; an exception or a `HelperAnswer` for a request that fails.
        sources: What the book sources know of titles the catalog lacks: a row, or an exception.
        profile: What the profile's tool returns.
        plain: What today's search of the catalog returns.
        critic: What the Critic answers; an exception or a `HelperAnswer` for one that fails.
        taste: What the reader's own record says to the Critic, or an exception.
        unplaced: {work id: titles} of finished books by a book's author that are linked to no series, or an exception.
        hardcover: {word: Hardcover's books, or an exception} for an idea whose request holds that word.
        open_library: The same for Open Library.
        new_releases: Hardcover's list of new releases, or an exception.
        scouts_asked: (source, word) for every request to a book source that finds books.
        before: Called with ("analyst" | "critic" | "web" | "sources" | "session" | "stored", detail) before that is answered;
            it may wait. "stored" is while a book is being written: too late to stop it.
        asked: Every request to a helper, in order.
        looked_up: The titles the sources were asked for.
        stored: The titles that came into the catalog.
        queued: The works whose analysis was queued, by id.
        steps: The steps shown to the reader.
        open_while_asking: How many sessions the asking thread held at each question to a model, the web or a source.
        sessions: How many sessions were opened in all.
        most_lane_sessions: The most sessions that the look-up lanes held at once.
    """

    library: Library
    brainstorm: Brainstorm | BaseException | HelperAnswer
    web: dict[str, Any] = field(default_factory=dict)
    sources: dict[str, Any] = field(default_factory=dict)
    profile: Any = field(default_factory=lambda: dict(PROFILE))
    plain: Any = field(default_factory=lambda: {"candidates": []})
    critic: Says | BaseException | HelperAnswer = field(default_factory=Says)
    taste: Taste | BaseException = NO_TASTE
    unplaced: Any = field(default_factory=dict)
    hardcover: dict[str, Any] = field(default_factory=dict)
    open_library: dict[str, Any] = field(default_factory=dict)
    new_releases: Any = field(default_factory=list)
    scouts_asked: list[tuple[str, str]] = field(default_factory=list)
    before: Callable[[str, str], None] = lambda what, detail: None
    asked: list[HelperRequest] = field(default_factory=list)
    looked_up: list[str] = field(default_factory=list)
    stored: list[str] = field(default_factory=list)
    queued: list[str] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)
    open_while_asking: list[int] = field(default_factory=list)
    plain_searches: list[dict] = field(default_factory=list)
    sessions: int = 0
    lane_sessions: int = 0
    most_lane_sessions: int = 0
    _open: Counter = field(default_factory=Counter)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- the models and the web

    def run(self, request: HelperRequest) -> HelperAnswer:
        """The provider's one function."""
        assert get_required_user_id() == READER  # or the usage row would have no reader
        with self._lock:
            self.asked.append(request)
        if request.helper == "Analyst":
            self.before("analyst", "")
            return self._answer(self.brainstorm)
        if request.helper == "Critic":
            self.before("critic", "")
            return self._answer(self.critic.answer(request.text) if isinstance(self.critic, Says) else self.critic)
        kind = next(line for line in request.text.splitlines() if line.startswith("Kind of book: ")).split(": ", 1)[1]
        self.before("web", kind)
        came = self.web.get(kind, [])
        return self._answer(WebFinds(books=came) if isinstance(came, list) else came)

    @staticmethod
    def _answer(came: Any) -> HelperAnswer:
        if isinstance(came, BaseException):
            raise came
        return came if isinstance(came, HelperAnswer) else HelperAnswer(data=came)

    def requests_to(self, helper: str) -> list[HelperRequest]:
        """The requests one helper was sent."""
        return [request for request in self.asked if request.helper == helper]

    def noted_ask(self, request: HelperRequest, **options: Any) -> HelperAnswer:
        """`helpers.ask`, after a count of the sessions of the thread that waits for the answer."""
        self.open_while_asking.append(self._open[threading.get_ident()])
        return helpers.ask(request, **options)

    # --- the finding scouts

    def _scouted(self, source: str, request: str, known: dict[str, Any]) -> Any:
        self.open_while_asking.append(self._open[threading.get_ident()])
        first = re.search(r"description:\[`([^`]+)`|subject:\"([^\"]+)\"", request)
        named = next((word for word in known if f"`{word}`" in request or f'"{word}"' in request), None)
        word = named or (next(filter(None, first.groups()), "") if first else "")
        with self._lock:
            self.scouts_asked.append((source, word))
        self.before(source, word)
        came = known.get(word, [])
        if isinstance(came, BaseException):
            raise came
        return came

    def hardcover_send(self, query: str, variables: dict) -> dict:
        """Hardcover's GraphQL endpoint: its search, or its list of new releases. Counted as the real client counts."""
        request_tally.sent()
        if "books(where" in query:
            self.open_while_asking.append(self._open[threading.get_ident()])
            with self._lock:
                self.scouts_asked.append(("hardcover", "new releases"))
            self.before("hardcover", "new releases")
            if isinstance(self.new_releases, BaseException):
                raise self.new_releases
            return {"books": self.new_releases}
        hits = self._scouted("hardcover", variables["f"], self.hardcover)
        return {"search": {"results": {"found": len(hits), "hits": [{"document": doc} for doc in hits]}}}

    def open_library_send(self, params: dict) -> dict:
        """Open Library's search."""
        return {"docs": self._scouted("open_library", params["q"], self.open_library)}

    # --- the look-up

    def find_existing(self, _session: object, title: str, author: str) -> UUID | None:
        """The catalog's book of that title and author, by the catalog's own rule."""
        rows = [(key(book.title), book.title, name) for book in self.library.books for name in book.authors]
        return two_phase.matching_work_id(rows, title, author)

    def scout(self, _manager: object, *, title: str, author: str, **_more: Any) -> dict | None:
        """What the book sources know of a title."""
        self.open_while_asking.append(self._open[threading.get_ident()])
        with self._lock:
            self.looked_up.append(title)
        self.before("sources", title)
        row = self.sources.get(title)
        if isinstance(row, BaseException):
            raise row
        return None if row is None else {"Title": title, "Author_1": author, **row}

    def plan_series(self, row: dict) -> None:
        """The series links of a new book, as `two_phase._plan_series` puts them on its row."""
        row["work_series"] = [row["series"]] if row.get("series") else []

    def places_of_new(self, _session: object, *, user_id: UUID, links: list, author: str) -> tuple:
        """Its place in them, by the real rule over the library's own rows."""
        assert user_id == READER
        ((series, position),) = links
        new = Book("(a new book)", (), series=(series, position), authors=(author,))
        with_it = Library([*self.library.books, new], read=self.library.read)
        return with_it.places(_session, user_id=user_id, work_ids=[key(new.title)]).get(key(new.title), ())

    def persist(self, _session: object, row: dict) -> SimpleNamespace:
        """Store a new book."""
        self.before("stored", row["Title"])
        book = Book(
            row["Title"],
            (),
            genres=tuple(row.get("genres", ())),
            moods=tuple(row.get("moods", ())),
            year=row.get("original_publication_year"),
            authors=(row["Author_1"],),
            series=row.get("series"),
        )
        with self._lock:
            self.library.books.append(book)
            self.stored.append(book.title)
        return SimpleNamespace(id=key(book.title))

    # --- the database

    @contextmanager
    def get_session(self) -> Iterator[_Session]:
        """A session, counted while it is open in the thread that opened it."""
        me = threading.get_ident()
        with self._lock:
            self.sessions += 1
        lane = threading.current_thread().name.startswith("find-books-look-up")
        with pool_share_held():  # as `DatabaseManager.get_session` holds it
            with self._lock:
                self.lane_sessions += lane
                self.most_lane_sessions = max(self.most_lane_sessions, self.lane_sessions)
            self.before("session", threading.current_thread().name)
            self._open[me] += 1
            try:
                session = _Session(self.library)
                session.get_bind = lambda: SimpleNamespace(dialect=SimpleNamespace(name="made-up"))
                session.flush = lambda: None
                yield session
            finally:
                self._open[me] -= 1
                with self._lock:
                    self.lane_sessions -= lane

    def plain_search(self, targets: list[str], **options: Any) -> dict:
        """Today's search of the catalog."""
        self.plain_searches.append({"targets": targets, **options})
        if isinstance(self.plain, BaseException):
            raise self.plain
        return self.plain


class FindBooks:
    """``look(world, ...)`` runs the tool in a turn of the made-up reader's."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._monkeypatch = monkeypatch

    def install(self, world: World) -> None:
        """Put the world in the place of the models, the web, the sources and the database."""
        patch = self._monkeypatch.setattr
        _install(self._monkeypatch, world.library)
        patch(helpers, "_registered", lambda _provider: world.run)
        for module in ("analyst", "web", "critic"):
            patch(f"agentic_librarian.ideas.{module}.ask", world.noted_ask)
        patch(catalog_names, "for_turn", world.library.names)
        patch(server, "db_manager", world)
        patch(server, "get_reader_profile", lambda: self._raised(world.profile))
        patch(server, "enqueue_enrichment", lambda work_id, user_id: world.queued.append(work_id))
        patch(cycle, "curate_candidates", world.plain_search)
        patch(cycle.critic, "read_taste", lambda _session, _user_id: self._raised(world.taste))
        patch(cycle, "unplaced_reads", lambda _session, **_asked: self._raised(world.unplaced), raising=False)
        patch(two_phase, "db_manager", world)
        patch(two_phase, "create_fast_scout_manager", lambda: None)
        patch(two_phase, "find_existing_work", world.find_existing)
        patch(two_phase, "_run_scouts", world.scout)
        patch(two_phase, "_persist_row", world.persist)
        patch(two_phase, "_warm_embeddings", lambda _row: None)
        patch(two_phase, "_plan_series", world.plan_series)
        patch(finds, "places_of_new_book", world.places_of_new)
        patch(cycle, "ask_hardcover", lambda *a, **k: scouts.ask_hardcover(*a, **k, send=world.hardcover_send))
        patch(cycle, "ask_open_library", lambda *a, **k: scouts.ask_open_library(*a, **k, send=world.open_library_send))
        patch(
            cycle,
            "ask_hardcover_new_releases",
            lambda *a, **k: scouts.ask_hardcover_new_releases(*a, **k, send=world.hardcover_send),
        )
        patch(scouts, "_HARDCOVER_MINUTE", scouts._Minute(10_000))

    @staticmethod
    def _raised(value: Any) -> Any:
        if isinstance(value, BaseException):
            raise value
        return value

    def limits(self, **seconds: float) -> None:
        """Other time limits, for a test that waits for one."""
        self._monkeypatch.setattr(cycle, "LIMITS", Limits(**seconds))

    @contextmanager
    def turn(self, world: World, message: str = "What next?", **state: Any) -> Iterator[TurnState]:
        """One turn of the reader's."""
        self.install(world)
        kept = TurnState(tell=world.steps.append, **state)
        with as_user(READER), as_turn(uuid4(), uuid4(), reader_message=message, today=TODAY, search_state=kept):
            yield kept

    def __call__(
        self, world: World, request: str = "Their next book.", *, message: str = "What next?", **arguments: Any
    ) -> dict[str, Any]:
        with self.turn(world, message):
            return cycle.find_books(request, **arguments)


def titles(books: list[dict]) -> list[str]:
    """The titles in an answer."""
    return [book["title"] for book in books]


def log_lines(capsys: pytest.CaptureFixture[str]) -> Callable[[], list[dict]]:
    """Reads the log lines of the searches so far."""

    def read() -> list[dict]:
        return [json.loads(row) for row in capsys.readouterr().out.splitlines() if '"find_books"' in row]

    return read


def wait_for(condition: Callable[[], bool], seconds: float = 10.0) -> bool:
    """Whether something another thread does comes true in time."""
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    return condition()
