"""`get_work_details` opens a book by its title when exactly one book found in this turn has it (GH #182).

The Librarian often names books to the Critic by title only, and the Critic passes those titles on.
Opening the wrong book is worse than opening none, so half of these tests are look-ups that must
open nothing. No database: a small catalog stands in for it and counts what is opened. The real
read runs in CI (`test_work_details_by_title_db.py`).
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from agentic_librarian.agents import candidates
from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import FoundBook, as_turn
from agentic_librarian.core.user_context import as_user, get_required_user_id
from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.mcp import server
from test.unit.chat_conformance import (
    CONVERSATION,
    HISTORY_USER_FIRST,
    MESSAGE,
    NOTE,
    REPLY,
    TURN,
    USER,
    CallTools,
    Reply,
    TurnOutcome,
    drive_turn,
)
from test.unit.conformance_gemini import GeminiHarness

BOOKS = {
    "burn": ("Cibola Burn", ["James S. A. Corey"]),
    "gambit": ("The Final Gambit (The Inheritance Games, #3)", ["Jennifer Lynn Barnes"]),
    "lie": ("First Lie Wins: A Novel", ["Ashley Elston"]),
    "koontz": ("Relentless", ["Dean Koontz"]),
    "campbell": ("Relentless", ["Jack Campbell"]),
}
DETAILS = {"title", "description", "genres", "tropes", "styles"}
NOT_OPENED = {"error": server._NOT_OPENED_REPLY}
USER_B = UUID("00000000-0000-4000-8000-0000000000b2")


class FakeCatalog:
    """Works by id, behind the session calls `get_work_details` makes. `opened` lists the ids read."""

    def __init__(self) -> None:
        self.works: dict[UUID, Work] = {}
        self.opened: list[UUID] = []
        self.sessions = 0
        self.before_session: Callable[[], object] = lambda: None

    def add(self, title: str, authors: list[str], work_id: UUID | None = None) -> str:
        work = Work(id=work_id or uuid4(), title=title, description=f"About {title}.", genres=["Invented"])
        work.contributors = [WorkContributor(author=Author(name=name), role="Author") for name in authors]
        self.works[work.id] = work
        return str(work.id)

    def row(self, work_id: str) -> dict:
        """The work as a search returns it."""
        work = self.works[UUID(work_id)]
        return {
            "id": work_id,
            "title": work.title,
            "authors": [c.author.name for c in work.contributors],
            "genres": work.genres,
            "description": work.description,
            "tropes": [],
        }

    @contextmanager
    def get_session(self) -> Iterator[SimpleNamespace]:
        self.before_session()
        self.sessions += 1

        def filter_by(id: UUID) -> SimpleNamespace:  # noqa: A002 - the keyword the query is written with
            self.opened.append(id)
            return SimpleNamespace(first=lambda: self.works.get(id))

        yield SimpleNamespace(query=lambda _model: SimpleNamespace(filter_by=filter_by))


@pytest.fixture
def catalog(monkeypatch: pytest.MonkeyPatch) -> FakeCatalog:
    fake = FakeCatalog()
    monkeypatch.setattr(server, "db_manager", fake)
    monkeypatch.setattr(server.style_reads, "work_style_tags", lambda _session, _ids: {})
    return fake


@pytest.fixture
def ids(catalog: FakeCatalog) -> dict[str, str]:
    return {key: catalog.add(title, authors) for key, (title, authors) in BOOKS.items()}


@pytest.fixture
def search_finds(monkeypatch: pytest.MonkeyPatch, catalog: FakeCatalog) -> Callable[..., None]:
    """Let every catalog search return these works, below the tools: the tools themselves run."""

    def finds(*work_ids: str) -> None:
        def search(*_args: object, **_kwargs: object) -> server.CatalogSearch:
            return server.CatalogSearch(rows=[catalog.row(w) for w in work_ids], unknown_genres=[])

        monkeypatch.setattr(server, "search_catalog", search)
        monkeypatch.setattr(candidates, "search_catalog", search)

    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda _ids: {})
    return finds


def _turn() -> object:
    return as_turn(uuid4(), uuid4())


# --- by id ------------------------------------------------------------------------------------


def test_an_id_opens_its_book_as_before_in_a_turn_and_outside_one(catalog, ids, search_finds) -> None:
    search_finds(ids["koontz"])
    outside = server.get_work_details(ids["burn"])
    with _turn():
        server.search_internal_database(["x"])
        inside = server.get_work_details(f" {ids['burn']} ")

    assert inside == outside
    assert set(outside) == DETAILS
    assert (outside["title"], outside["description"]) == ("Cibola Burn", "About Cibola Burn.")
    assert catalog.opened == [UUID(ids["burn"])] * 2


# --- by title -----------------------------------------------------------------------------------

SEARCHES = {
    "search_internal_database": lambda: server.search_internal_database(["x"]),
    "search_internal_database, genres": lambda: server.search_internal_database_with_genres(["x"], target_genres=["G"]),
    "get_recommendation_candidates": lambda: server.get_recommendation_candidates(["x"])["candidates"],
    "get_recommendation_candidates, genres": lambda: server.get_recommendation_candidates_with_genres(
        ["x"], target_genres=["G"]
    )["candidates"],
}


@pytest.mark.parametrize("search", SEARCHES.values(), ids=SEARCHES)
def test_a_book_any_search_of_the_turn_found_is_opened_by_its_title(catalog, ids, search_finds, search) -> None:
    search_finds(ids["koontz"], ids["burn"])
    with _turn():
        rows = search()
        details = server.get_work_details("Cibola Burn")

    assert [row["id"] for row in rows] == [ids["koontz"], ids["burn"]]  # noting the finds changes no result
    assert details == {
        # Which book the title opened, so that a wrong one could be seen and the id be used from here on.
        "work_id": ids["burn"],
        "authors": ["James S. A. Corey"],
        **server.get_work_details(ids["burn"]),
    }
    assert set(catalog.opened) == {UUID(ids["burn"])}


@pytest.mark.parametrize(
    ("given", "book"),
    [
        ("CIBOLA burn!", "burn"),
        ("Cibola Burn by James S. A. Corey", "burn"),
        ("Cibola Burn - James S.A. Corey", "burn"),
        ("Cibola Burn (James S. A. Corey)", "burn"),
        ("cibola_burn_corey", "burn"),
        ("The Final Gambit", "gambit"),
        ("the-final-gambit-jennifer-lynn-barnes", "gambit"),
        ("First Lie Wins", "lie"),
        ("First Lie Wins - A Novel", "lie"),
        ("Relentless by Dean Koontz", "koontz"),
        ("Relentless (Jack Campbell)", "campbell"),
    ],
)
def test_the_ways_a_title_is_written(catalog, ids, search_finds, given, book) -> None:
    search_finds(*ids.values())
    with _turn():
        server.search_internal_database(["x"])
        assert server.get_work_details(given)["work_id"] == ids[book]
    assert catalog.opened == [UUID(ids[book])]


def test_a_book_found_twice_is_still_one_book(catalog, ids, search_finds) -> None:
    search_finds(ids["burn"])
    with _turn():
        server.get_recommendation_candidates(["x"])
        server.search_internal_database(["x"])
        assert server.get_work_details("Cibola Burn")["work_id"] == ids["burn"]


# --- a discovery that was looked up --------------------------------------------------------------


@pytest.fixture
def enriches(monkeypatch: pytest.MonkeyPatch) -> Callable[[object, bool], None]:
    def returns(resolved: str | None, created: bool = False) -> None:
        answer = None if resolved is None else (UUID(resolved), created)
        monkeypatch.setattr(server.two_phase, "enrich_fast", lambda *_args: answer)

    monkeypatch.setattr(server, "enqueue_enrichment", lambda *_args, **_kwargs: True)
    return returns


@pytest.mark.parametrize("created", [False, True])
def test_a_discovery_is_opened_by_the_title_it_was_looked_up_under(catalog, ids, enriches, created) -> None:
    enriches(ids["gambit"], created)
    with _turn():
        assert server.enrich_and_persist_work("Final Gambit, The Third One", "J. L. Barnes") == ids["gambit"]
        details = server.get_work_details("Final Gambit, The Third One by J. L. Barnes")

    assert details["work_id"] == ids["gambit"]
    # The catalog's own title and author, not the ones the model wrote.
    assert (details["title"], details["authors"]) == (BOOKS["gambit"][0], ["Jennifer Lynn Barnes"])


def test_a_discovery_that_shares_a_candidates_title_makes_the_bare_title_open_nothing(
    catalog, ids, search_finds, enriches
) -> None:
    search_finds(ids["koontz"])
    enriches(ids["campbell"])
    with _turn():
        server.get_recommendation_candidates(["x"])
        assert server.get_work_details("Relentless")["work_id"] == ids["koontz"]
        server.enrich_and_persist_work("Relentless", "Jack Campbell")
        assert server.get_work_details("Relentless") == NOT_OPENED
        assert server.get_work_details("Relentless by Jack Campbell")["work_id"] == ids["campbell"]


def _enrich_fails(monkeypatch: pytest.MonkeyPatch, how: str) -> tuple[str, ...]:
    """Make every look-up of a discovery fail in this way; returns extra arguments it needs."""

    def enrich_fast(*_args: object) -> None:
        if how == "raises":
            raise RuntimeError("scout down")

    monkeypatch.setattr(server.two_phase, "enrich_fast", enrich_fast)
    return ("papyrus",) if how == "wrong format" else ()


FAILURES = ("nothing found", "raises", "wrong format")


@pytest.mark.parametrize("how", FAILURES)
def test_a_title_that_did_not_resolve_opens_nothing_itself(catalog, ids, monkeypatch, how) -> None:
    """It is kept without an id: the turn knows that such a book was meant, not which one it is."""
    extra = _enrich_fails(monkeypatch, how)
    with _turn():
        answer = server.enrich_and_persist_work("Cibola Burn", "James S. A. Corey", *extra)
        assert (answer or "").startswith("Error:") if extra else answer is None
        assert turn_context.found_books() == [FoundBook(None, "Cibola Burn", ("James S. A. Corey",))]
        assert server.get_work_details("Cibola Burn") == NOT_OPENED
        assert server.get_work_details("Cibola Burn by James S. A. Corey") == NOT_OPENED
    assert catalog.opened == []


@pytest.mark.parametrize("how", FAILURES)
def test_a_web_book_looked_up_in_vain_keeps_its_title_from_opening_a_namesake(
    catalog, ids, search_finds, monkeypatch, how
) -> None:
    search_finds(ids["campbell"])
    extra = _enrich_fails(monkeypatch, how)
    with _turn():
        server.get_recommendation_candidates(["x"])
        assert server.get_work_details("Relentless")["work_id"] == ids["campbell"]
        server.enrich_and_persist_work("Relentless", "R. A. Salvatore", *extra)
        catalog.opened.clear()
        assert server.get_work_details("Relentless") == NOT_OPENED
        assert server.get_work_details("Relentless by R. A. Salvatore") == NOT_OPENED
        assert catalog.opened == []
        assert server.get_work_details("Relentless by Jack Campbell")["work_id"] == ids["campbell"]
    with _turn():  # it does not outlive its turn either
        server.get_recommendation_candidates(["x"])
        assert server.get_work_details("Relentless")["work_id"] == ids["campbell"]


@pytest.mark.parametrize("how", FAILURES)
def test_a_failed_look_up_of_the_found_book_itself_does_not_close_it(
    catalog, ids, search_finds, monkeypatch, how
) -> None:
    search_finds(ids["campbell"])
    extra = _enrich_fails(monkeypatch, how)
    with _turn():
        server.get_recommendation_candidates(["x"])
        server.enrich_and_persist_work("Relentless", "Jack Campbell", *extra)
        assert server.get_work_details("Relentless")["work_id"] == ids["campbell"]


def test_a_second_try_that_resolves_opens_the_book(catalog, ids, enriches, monkeypatch) -> None:
    _enrich_fails(monkeypatch, "raises")
    with _turn():
        assert server.enrich_and_persist_work("Third Game", "J. L. Barnes") is None
        enriches(ids["gambit"])
        assert server.enrich_and_persist_work("Third Game", "J. L. Barnes") == ids["gambit"]
        assert server.get_work_details("Third Game")["work_id"] == ids["gambit"]


def test_a_look_up_that_still_runs_already_counts(catalog, ids, search_finds, monkeypatch) -> None:
    """The scouts take seconds, and the Critic can be asked in the same breath."""
    search_finds(ids["campbell"])
    during: list[dict] = []

    def enrich_fast(*_args: object) -> tuple[UUID, bool]:
        during.append(server.get_work_details("Relentless"))
        return UUID(ids["koontz"]), False

    monkeypatch.setattr(server.two_phase, "enrich_fast", enrich_fast)
    with _turn():
        server.search_internal_database(["x"])
        assert server.enrich_and_persist_work("Relentless", "Dean Koontz") == ids["koontz"]
        assert server.get_work_details("Relentless by Dean Koontz")["work_id"] == ids["koontz"]
    assert during == [NOT_OPENED]


@pytest.mark.parametrize(("title", "author"), [("", "Jack Campbell"), (None, "Jack Campbell"), ("Relentless", " ")])
def test_a_look_up_refused_for_its_arguments_leaves_no_trace(catalog, ids, search_finds, title, author) -> None:
    search_finds(ids["campbell"])
    with _turn():
        server.search_internal_database(["x"])
        assert server.enrich_and_persist_work(title, author) is None
        assert [book.work_id for book in turn_context.found_books()] == [ids["campbell"]]


# --- what opens nothing ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [
        "The Mountain in the Sea",
        "Relentless",  # two found books have this title
        "Relentless by Lisa Gardner",  # a third one, which no search found
        "Relentless Pursuit",
        "cibola_burn_expanse_4",
        "Cibola Burn, First Lie Wins: A Novel",
        "0a7c5b30",
        "",
        None,
    ],
)
def test_a_title_that_does_not_name_one_found_book_opens_nothing(catalog, ids, search_finds, given) -> None:
    search_finds(*ids.values())
    with _turn():
        server.search_internal_database(["x"])
        assert server.get_work_details(given) == NOT_OPENED
    assert catalog.sessions == 0


def test_an_id_no_book_has_opens_nothing_and_says_so(catalog, ids) -> None:
    unknown = uuid4()
    with _turn():
        assert server.get_work_details(str(unknown)) == NOT_OPENED
    assert server.get_work_details(str(unknown)) == {}
    assert catalog.opened == [unknown, unknown]


def test_a_found_book_that_has_left_the_catalog_opens_nothing(catalog, ids, search_finds) -> None:
    """Works are merged and rebuilt while readers chat."""
    search_finds(ids["burn"])
    with _turn():
        server.search_internal_database(["x"])
        del catalog.works[UUID(ids["burn"])]
        assert server.get_work_details("Cibola Burn") == NOT_OPENED
    assert catalog.opened == [UUID(ids["burn"])]


def test_the_answer_for_a_failed_look_up_asks_for_the_id_and_gives_a_way_out() -> None:
    """A book from the web has no id to send, and the Critic must not keep looking for one."""
    assert "says nothing about the book" in server._NOT_OPENED_REPLY
    assert "id exactly as a search returned it" in server._NOT_OPENED_REPLY
    assert "do not keep trying" in server._NOT_OPENED_REPLY


def test_a_catalog_book_that_no_search_of_this_turn_found_is_not_opened(catalog, ids, search_finds) -> None:
    """The Critic may mean a book from the web that has the same title and is not in the catalog."""
    search_finds(ids["gambit"])
    with _turn():
        server.search_internal_database(["x"])
        assert server.get_work_details("Cibola Burn by James S. A. Corey") == NOT_OPENED
    assert catalog.sessions == 0


def test_a_book_found_in_an_earlier_turn_is_not_opened(catalog, ids, search_finds) -> None:
    search_finds(ids["burn"])
    conversation = uuid4()
    with as_turn(conversation, uuid4()):
        server.search_internal_database(["x"])
        assert server.get_work_details("Cibola Burn")["work_id"] == ids["burn"]
    catalog.opened.clear()
    with as_turn(conversation, uuid4()):
        assert server.get_work_details("Cibola Burn") == NOT_OPENED
    assert catalog.opened == []


def test_outside_a_turn_nothing_is_noted_and_a_title_still_gets_an_empty_answer(
    catalog, ids, search_finds, enriches
) -> None:
    """The command line, the one-shot pipeline and the Claude backend run without a turn."""
    search_finds(ids["burn"])
    enriches(ids["gambit"])
    for search in SEARCHES.values():
        assert [row["id"] for row in search()] == [ids["burn"]]
    assert server.enrich_and_persist_work("The Final Gambit", "Jennifer Lynn Barnes") == ids["gambit"]
    assert server.get_work_details("Cibola Burn") == {}
    assert server.get_work_details("The Final Gambit") == {}
    assert catalog.sessions == 0
    with _turn():
        assert turn_context.found_books() == []


# --- calls at the same time ---------------------------------------------------------------------------


def test_two_readers_turns_at_once_each_open_their_own_find(catalog, monkeypatch) -> None:
    """The same title is another book in each turn. Both searches end before either look-up starts."""
    own = {USER: catalog.add("The Return", ["Rachel Harrison"]), USER_B: catalog.add("The Return", ["Hisham Matar"])}

    def search(*_args: object, **_kwargs: object) -> server.CatalogSearch:
        return server.CatalogSearch(rows=[catalog.row(own[get_required_user_id()])], unknown_genres=[])

    monkeypatch.setattr(server, "search_catalog", search)
    both_searched = asyncio.Barrier(2)

    async def turn(user: UUID) -> tuple[dict, list[FoundBook]]:
        with as_user(user), _turn():
            await make_async_tool(server.search_internal_database)(["x"])
            await both_searched.wait()
            details = await make_async_tool(server.get_work_details)("The Return")
            return details, list(turn_context.found_books())

    async def both() -> list[tuple[dict, list[FoundBook]]]:
        return await asyncio.gather(turn(USER), turn(USER_B))

    for user, (details, found) in zip((USER, USER_B), asyncio.run(both()), strict=True):
        assert details["work_id"] == own[user]
        assert [book.work_id for book in found] == [own[user]]
    assert turn_context.found_books() is None


def test_searches_and_look_ups_of_one_turn_can_overlap(catalog, monkeypatch) -> None:
    """A model may ask for several calls at once. Look-ups read the list while searches add to it."""
    rows = [catalog.row(catalog.add(f"Volume of {n} Winters", [f"Author Nr{n}"])) for n in range(400)]
    chunks = [rows[start : start + 10] for start in range(0, len(rows), 10)]
    monkeypatch.setattr(
        server, "search_catalog", lambda chunk, *_rest: server.CatalogSearch(rows=chunk, unknown_genres=[])
    )
    search, details = make_async_tool(server.search_internal_database), make_async_tool(server.get_work_details)

    async def turn() -> list[dict]:
        with _turn():
            await search(rows[:1])
            pairs = [call for chunk in chunks for call in (search(chunk), details("Volume of 0 Winters"))]
            overlapping = await asyncio.gather(*pairs)
            last = await details("volume-of-399-winters")
            return [*overlapping[1::2], last]

    *during, last = asyncio.run(turn())
    assert {answer["work_id"] for answer in during} == {rows[0]["id"]}
    assert last["work_id"] == rows[-1]["id"]


# --- whole turns on ADK, with scripted models -----------------------------------------------------------


@pytest.fixture
def mesh(monkeypatch: pytest.MonkeyPatch, catalog: FakeCatalog) -> GeminiHarness:
    harness = GeminiHarness()
    harness.install(monkeypatch)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(candidates, "get_read_status", lambda _ids: {})
    return harness


def _drive(harness: GeminiHarness, user: UUID = USER, turn: UUID = TURN) -> object:
    return drive_turn(
        harness,
        user_id=user,
        conversation_id=CONVERSATION,
        turn_id=turn,
        history=HISTORY_USER_FIRST,
        note=NOTE,
        message=MESSAGE,
    )


SEARCH = CallTools((("get_recommendation_candidates", {"target_tropes": ["schism"]}),), 10, 1)
ASK_CRITIC = CallTools((("Critic", {"request": "Rank Cibola Burn and Relentless."}),), 10, 1)


def _look_up(*titles: str) -> CallTools:
    return CallTools(tuple(("get_work_details", {"work_id": title}) for title in titles), 10, 1)


def _answers_to_the_critic(harness: GeminiHarness) -> list[dict]:
    """The tool results in the Critic's model calls, as the model was sent them."""
    prefix = "function_response get_work_details "
    return [
        json.loads(part.removeprefix(prefix))
        for call in harness.received()
        if call.agent == "Critic"
        for _role, parts in call.contents
        for part in parts
        if part.startswith(prefix)
    ]


def test_the_critic_opens_by_title_what_the_librarians_search_found(mesh, catalog, ids, monkeypatch) -> None:
    """The recorded failure: the Librarian searches, then hands the Critic titles without ids. The
    Critic runs in an ADK run of its own, nested in the turn."""
    found = [catalog.row(ids[key]) for key in ("burn", "koontz")]
    monkeypatch.setattr(
        server, "search_catalog", lambda *_args, **_kw: server.CatalogSearch(rows=found, unknown_genres=[])
    )
    mesh.script("Librarian", [SEARCH, ASK_CRITIC, Reply(REPLY, 10, 1), ASK_CRITIC, Reply(REPLY, 10, 1)])
    mesh.script(
        "Critic",
        [
            _look_up("Cibola Burn by James S. A. Corey", "relentless", "The Final Gambit"),
            Reply("Cibola Burn.", 10, 1),
            _look_up("Cibola Burn"),
            Reply("Cibola Burn.", 10, 1),
        ],
    )

    first = asyncio.run(_drive(mesh))

    assert first.error is None and first.reply == REPLY
    burn, relentless, gambit = _answers_to_the_critic(mesh)
    assert (burn["work_id"], burn["title"]) == (ids["burn"], "Cibola Burn")
    assert (relentless["work_id"], relentless["authors"]) == (ids["koontz"], ["Dean Koontz"])
    assert set(burn) == set(relentless) == DETAILS | {"work_id", "authors"}
    assert gambit == NOT_OPENED
    assert sorted(catalog.opened) == sorted([UUID(ids["burn"]), UUID(ids["koontz"])])
    assert turn_context.found_books() is None

    # The next turn of the same chat: no search in it, so the title opens nothing.
    second = asyncio.run(_drive(mesh, turn=uuid4()))

    assert second.error is None and second.reply == REPLY
    assert _answers_to_the_critic(mesh)[3:] == [NOT_OPENED]
    assert len(catalog.opened) == 2


def test_two_readers_turns_at_once_on_adk_do_not_mix(mesh, catalog, monkeypatch) -> None:
    """Both Librarians search, both Critics look up the same title. The searches wait for each
    other, and so do the look-ups, so the two scripts are used up in step."""
    own = {USER: catalog.add("The Return", ["Rachel Harrison"]), USER_B: catalog.add("The Return", ["Hisham Matar"])}
    searching, opening = threading.Barrier(2, timeout=10), threading.Barrier(2, timeout=10)
    opened_by: list[tuple[UUID, str]] = []

    def search(*_args: object, **_kwargs: object) -> server.CatalogSearch:
        searching.wait()
        return server.CatalogSearch(rows=[catalog.row(own[get_required_user_id()])], unknown_genres=[])

    monkeypatch.setattr(server, "search_catalog", search)
    catalog.before_session = opening.wait
    monkeypatch.setattr(
        server.style_reads,
        "work_style_tags",
        lambda _session, work_ids: opened_by.append((get_required_user_id(), str(work_ids[0]))) or {},
    )
    mesh.script("Librarian", [SEARCH, SEARCH, ASK_CRITIC, ASK_CRITIC, Reply(REPLY, 10, 1), Reply(REPLY, 10, 1)])
    mesh.script("Critic", [_look_up("The Return"), _look_up("The Return"), Reply("It.", 10, 1), Reply("It.", 10, 1)])

    async def both() -> list[TurnOutcome]:
        return await asyncio.gather(_drive(mesh, USER), _drive(mesh, USER_B, uuid4()))

    outcomes = asyncio.run(both())

    assert [(o.error, o.reply) for o in outcomes] == [(None, REPLY)] * 2
    assert dict(opened_by) == own and len(opened_by) == 2
    assert {answer["work_id"] for answer in _answers_to_the_critic(mesh)} == set(own.values())
