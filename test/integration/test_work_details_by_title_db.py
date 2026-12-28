"""`get_work_details` by title, on a real catalog: a real search finds the books, the real read opens
one (GH #182). The rule itself is pinned without a database in `test_work_details_by_title.py`."""

from __future__ import annotations

from uuid import uuid4

import pytest

from agentic_librarian.core import turn_context
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server
from test.integration.seed_helpers import _FIXTURE, ROMANCE, _work

pytestmark = pytest.mark.db_integration

SHARED = "The Return"


@pytest.fixture
def manager(db_url, monkeypatch):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    m = DatabaseManager(db_url)
    monkeypatch.setattr(server, "db_manager", m)
    monkeypatch.setattr(server.TropeManager, "_get_embedding", lambda _self, text: _FIXTURE[text])
    yield m
    m.engine.dispose()


@pytest.fixture
def ids(manager) -> dict[str, str]:
    """Two books a trope search finds, and one with no tropes, which it cannot, under the title of the first."""
    with manager.get_session() as session:
        found = _work(session, SHARED, "Romance Author", ROMANCE)
        labelled = _work(session, "Second Chances (The Vow Cycle, #2)", "Other Romance Author", ROMANCE)
        hidden = Work(title=SHARED, genres=["History"])
        session.add(hidden)
        session.flush()
        hidden_author = Author(name="Memoir Author")
        session.add(hidden_author)
        session.flush()
        session.add(WorkContributor(work=hidden, author=hidden_author, role="Author"))
        session.flush()
        return {"found": str(found.id), "labelled": str(labelled.id), "hidden": str(hidden.id)}


def _search_ids() -> set[str]:
    return {c["id"] for c in server.get_recommendation_candidates(["enemies to lovers"])["candidates"]}


def test_a_title_opens_the_book_the_turns_search_found_with_everything_its_id_gives(manager, ids):
    with as_turn(uuid4(), uuid4()):
        assert _search_ids() == {ids["found"], ids["labelled"]}
        by_title = server.get_work_details("the return")
        with_author = server.get_work_details("Second Chances by Other Romance Author")
        by_id = {key: server.get_work_details(work_id) for key, work_id in ids.items()}

    assert by_title == {"work_id": ids["found"], "authors": ["Romance Author"], **by_id["found"]}
    assert with_author == {"work_id": ids["labelled"], "authors": ["Other Romance Author"], **by_id["labelled"]}
    assert sorted(t["name"] for t in by_title["tropes"]) == sorted(ROMANCE)
    assert {t["justification"] for t in by_title["tropes"]} == {f"{SHARED} embodies {name}." for name in ROMANCE}
    assert set(by_id["hidden"]) == {"title", "description", "genres", "tropes", "styles"}


def test_the_other_book_of_that_title_is_never_opened_by_it(manager, ids):
    nothing = {"error": server._NOT_OPENED_REPLY}
    with as_turn(uuid4(), uuid4()):
        assert server.get_work_details(SHARED) == nothing  # before any search: in the catalog, not found
        _search_ids()
        assert server.get_work_details(f"{SHARED} by Memoir Author") == nothing
        # Once it is found as well, the bare title says too little.
        turn_context.note_found([{"id": ids["hidden"], "title": SHARED, "authors": ["Memoir Author"]}])
        assert server.get_work_details(SHARED) == nothing
        assert server.get_work_details(f"{SHARED} by Memoir Author")["work_id"] == ids["hidden"]
        assert server.get_work_details(str(uuid4())) == nothing

    with as_turn(uuid4(), uuid4()):  # the next turn has found nothing yet
        assert server.get_work_details(f"{SHARED} by Romance Author") == nothing


def test_without_a_turn_a_title_gets_the_empty_answer_it_always_got(manager, ids):
    assert _search_ids() == {ids["found"], ids["labelled"]}
    assert server.get_work_details(SHARED) == {}
    assert server.get_work_details(str(uuid4())) == {}
    assert server.get_work_details(ids["found"])["title"] == SHARED
    assert turn_context.found_books() is None
