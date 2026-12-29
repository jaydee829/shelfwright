"""`find_books` on a real Postgres (GH #347, ADR-124). CI only.

The order of the steps, the failures and the limits are tested over a made-up world in `test/unit/test_find_books.py`.
Here the statements, the threads' own sessions and the storing of a new book are real; the two models, the web and the
book sources are made up. No embedding is made: a new book comes in without story elements.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from agentic_librarian.agents import helpers
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.core import usage
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import as_user
from agentic_librarian.db.models import Suggestions, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.ideas import names
from agentic_librarian.ideas.cycle import Limits, find_books
from agentic_librarian.ideas.turn_state import TurnState
from agentic_librarian.ideas.web import WebFinds
from agentic_librarian.mcp import server
from test.integration.test_ideas_search_db import CREW, HEIST, MASK, ME, TODAY, WAR, Catalog
from test.unit.find_books_harness import titles, web_book
from test.unit.ideas_harness import brainstorm, idea

pytestmark = pytest.mark.db_integration

THREE = brainstorm(
    idea(HEIST, CREW, MASK, kind="heist novel"),
    idea(WAR, "unheard of", "unknown", kind="war memoir"),
    idea("nothing", "of", "ours", kind="garden memoir", reach="stretch"),
)


class World:
    """What the web names for each kind of idea and what the sources know of each title."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.web: dict[str, list] = {}
        self.sources: dict[str, dict] = {}
        self.queued: list[str] = []

    def answer(self, request: HelperRequest) -> HelperAnswer:
        if request.helper == "Analyst":
            return HelperAnswer(data=THREE)
        books = next((found for kind, found in self.web.items() if f"Kind of book: {kind}" in request.text), [])
        return HelperAnswer(data=WebFinds(books=books))

    def enrich(self, title: str, author: str, format: str) -> dict:
        row = self.sources.get(title)
        return {} if row is None else {"title": title, "contributors": [{"name": author, "role": "Author"}], **row}


@pytest.fixture
def world(db_url, monkeypatch) -> Iterator[World]:
    manager = DatabaseManager(db_url)
    for module in (server, usage, two_phase):
        monkeypatch.setattr(module, "db_manager", manager)
    monkeypatch.setattr(names, "WARM_WAIT_SECONDS", 60.0)  # a slow CI machine is not what is tested here
    monkeypatch.setattr("agentic_librarian.ideas.cycle.LIMITS", Limits(300, 60, 60, 60, 60, 60, 900))
    names._CACHE.reset()
    made = World(Catalog(manager))
    monkeypatch.setattr(helpers, "_registered", lambda _provider: made.answer)
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: made)
    monkeypatch.setattr(server, "enqueue_enrichment", lambda work_id, user_id: made.queued.append((work_id, user_id)))
    for n in range(20):
        made.catalog.book(f"Filler {n}", author=f"Filler {n}")
    yield made
    names._CACHE.reset()
    manager.engine.dispose()


def _find(world: World, state: TurnState | None = None, **arguments) -> dict:
    names.for_turn()
    with as_user(ME), as_turn(None, uuid4(), "What next?", today=TODAY, search_state=state or TurnState()):
        return find_books("Their next book.", **arguments)


def test_a_whole_search_reads_the_shelf_and_brings_in_the_new_book_with_its_analysis_queued(world) -> None:
    world.catalog.book("Vault", [HEIST, CREW], genres=["Thriller"])
    world.catalog.book("Known", genres=["Memoir"], author="Wil Webb")
    world.catalog.book("Read", author="Wil Webb", read=[(ME, date(2020, 1, 1), 4)])
    world.web = {
        "war memoir": [web_book("Read"), web_book("Known")],
        "garden memoir": [web_book("Invented"), web_book("Arrival")],
    }
    world.sources = {"Arrival": {"genres": ["Memoir"], "moods": [], "original_publication_year": 2025}}

    answer = _find(world)

    assert titles(answer["books"]) == ["Vault", "Arrival", "Known"] and "missing" not in answer
    arrival = answer["books"][1]
    assert arrival["analysis"] == "new to us, analysis still running" and arrival["year"] == 2025
    assert world.queued == [(arrival["work_id"], str(ME))]
    assert answer["left_out"] == {"read already": 1, "was named by the web, and no such book was found": 1}
    with world.catalog.manager.get_session() as session:
        assert session.execute(select(Work.title).where(Work.title.in_(("Arrival", "Invented")))).scalars().all() == [
            "Arrival"
        ]
        assert session.execute(select(func.count(Suggestions.id))).scalar_one() == 0  # looking pitches nothing


def test_the_statements_of_a_search_do_not_grow_with_what_it_finds(world) -> None:
    for n in range(3):  # on a fifth of the catalog the two would say too little to find anything
        world.catalog.book(f"Vault {n}", [HEIST, CREW], author=f"Author {n}")
    world.catalog.book("Known", author="Wil Webb")
    names.for_turn()

    with world.catalog.statements() as without:
        _find(world)
    world.web = {"war memoir": [web_book("Known")]}
    with world.catalog.statements() as with_one:
        answer = _find(world)

    assert "Known" in titles(answer["books"])
    # The profile of a reader without a history is one; the search eleven, behind two that limit it.
    assert len(without) == 1 + 2 + 11
    # A find that we hold: two to know it by its title, and nine to check it, behind two that limit them.
    assert len(with_one) - len(without) == 2 + 2 + 9
    assert not [text for text in (*without, *with_one) if text.lstrip().startswith(("INSERT", "UPDATE", "DELETE"))]


def test_a_book_that_the_reader_refuses_is_not_brought_in(world) -> None:
    world.web = {"war memoir": [web_book("Hearts at War")]}
    world.sources = {"Hearts at War": {"genres": ["Romance"], "moods": []}}
    with world.catalog.manager.get_session() as session:
        before = session.execute(select(func.count(Work.id))).scalar_one()

    answer = _find(world, avoid=["romance"])

    assert answer["books"] == [] and answer["left_out"] == {"has something they want to avoid": 1}
    with world.catalog.manager.get_session() as session:
        assert session.execute(select(func.count(Work.id))).scalar_one() == before and world.queued == []


def test_no_connection_is_left_behind_and_no_thread(world) -> None:
    """Up to five threads of a search read at once; each gives its connection back."""
    world.web = {kind: [web_book(f"{kind} {n}") for n in range(3)] for kind in ("heist novel", "war memoir")}

    _find(world)

    assert world.catalog.manager.engine.pool.checkedout() == 0
    assert not [thread for thread in threading.enumerate() if thread.name.startswith("find-books")]


def test_a_later_volume_is_known_before_it_is_stored(world) -> None:
    """By the label in the title, as `two_phase._plan_series` reads it: the reader has read the first of "Tides"."""
    world.catalog.book("Tides One", author="Wil Webb", series=("Tides", 1), read=[(ME, date(2026, 1, 1), 5)])
    titles_named = ("Third (Tides, #3)", "Unknown (Reefs, #2)", "Next (Tides, #2)")
    world.web = {"war memoir": [web_book(title) for title in titles_named]}
    world.sources = {title: {"genres": ["Fiction"], "moods": []} for title in titles_named}

    answer = _find(world)

    (book,) = answer["books"]
    # Stored without the label that its link carries (ADR-129), and found again under either title.
    assert book["title"] == "Next" and book["series"] == "volume 2 of 'Tides', the reader's next volume"
    assert answer["left_out"] == {"is a later volume than their next": 2} and len(world.queued) == 1
    with world.catalog.manager.get_session() as session:
        held = session.execute(select(Work.title).where(Work.title.in_((*titles_named, "Next")))).scalars().all()
    assert held == ["Next"]
    for title in ("Next (Tides, #2)", "Next"):
        assert server.look_up_book(title, "Wil Webb", "ebook") == (UUID(book["work_id"]), False)
    assert len(world.queued) == 1


def test_the_search_without_ideas_holds_its_books_against_the_same_rules(world, monkeypatch) -> None:
    """Today's search is replaced, since it needs a vector; the check of its books is real."""
    world.catalog.book("Free", author="A")
    world.catalog.book("Sad", moods=["Sad"], author="B")
    world.catalog.book("Life", genres=["Biography"], author="C")
    world.catalog.book("Part Two", series=("Parts", 2), author="D")
    world.catalog.book("Hated", author="E", read=[(ME, date(2010, 1, 1), 1)])
    world.catalog.book("Loved", author="F", read=[(ME, date(2010, 1, 1), 5)])
    named = ("Hated", "Loved", "Sad", "Life", "Part Two", "Free")
    monkeypatch.setattr(
        "agentic_librarian.ideas.cycle.curate_candidates",
        lambda *_args, **_options: {"candidates": [{"id": str(world.catalog.ids[title])} for title in named]},
    )
    names.for_turn()

    def no_ideas(_request: HelperRequest) -> HelperAnswer:
        return HelperAnswer(problem="failed", detail="down")

    monkeypatch.setattr(helpers, "_registered", lambda _provider: no_ideas)
    answer = _find(world, avoid=["sad books", "nonfiction"])

    assert titles(answer["books"]) == ["Free", "Loved"]
    assert answer["left_out"] == {
        "read already": 1,
        "has something they want to avoid": 1,
        "is not what they asked for": 1,
        "is a later volume than their next": 1,
    }
