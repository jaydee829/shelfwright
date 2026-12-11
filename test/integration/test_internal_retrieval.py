import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp.server import (
    get_to_read_list,
    get_user_trope_preferences,
    search_internal_database,
    set_db_manager,
)

FIXTURE = json.loads((Path(__file__).parent.parent / "data" / "trope_embeddings.json").read_text())
ROMANCE = ["enemies to lovers", "slow burn romance"]
GRIMDARK = ["grimdark war", "brutal military strategy"]


def _seed_work(session, title, author_name, trope_names):
    author = Author(name=author_name)
    session.add(author)
    session.flush()
    work = Work(title=title)
    session.add(work)
    session.flush()
    session.add(WorkContributor(work=work, author=author, role="Author"))
    for name in trope_names:
        trope = Trope(name=name, embedding=FIXTURE[name])
        session.add(trope)
        session.flush()
        session.add(WorkTrope(work=work, trope=trope))
    return work


@pytest.mark.db_integration
def test_search_ranks_semantically_near_work_first(db_url, monkeypatch):
    # TropeManager/StyleManager read GOOGLE_SEARCH_API_KEY to construct a genai.Client in
    # __init__ (no network call at construction); set a dummy so the tool can be called.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        # Seed the FAR (grimdark) work first so insertion/heap order is the opposite of the
        # expected ranked order. The assertion then only holds if cosine ranking is applied
        # — an unordered IN-filter would return the grimdark work first and fail.
        _seed_work(session, "The Long War", "Grimdark Author", GRIMDARK)
        _seed_work(session, "A Courtship", "Romance Author", ROMANCE)
        session.commit()

    # The query-side embedding resolves a known string to the same cached real vector,
    # so cosine distances are deterministic.
    def fake_embedding(self, text):
        return FIXTURE[text]

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", fake_embedding):
        results = search_internal_database(target_tropes=["enemies to lovers"])

    titles = [r["title"] for r in results]
    assert titles[:2] == ["A Courtship", "The Long War"], titles


@pytest.mark.db_integration
def test_search_pool_selection_is_ranked_at_limit_one(db_url, monkeypatch):
    """#125 regression: the candidate POOL itself must be relevance-ranked. The old code
    joined works to the nearest tropes with an unordered LIMIT, so at limit=1 the pool was
    whatever the heap returned first (the grimdark work, seeded first) and the ranking pass
    never saw the romance work at all."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        _seed_work(session, "The Long War", "Grimdark Author", GRIMDARK)
        _seed_work(session, "A Courtship", "Romance Author", ROMANCE)
        session.commit()

    def fake_embedding(self, text):
        return FIXTURE[text]

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", fake_embedding):
        results = search_internal_database(target_tropes=["enemies to lovers"], limit=1)

    assert [r["title"] for r in results] == ["A Courtship"]


@pytest.mark.db_integration
def test_search_drops_candidates_matching_negative_targets(db_url, monkeypatch):
    """#125: 'less fantasy, more thriller' must structurally exclude, not politely request.
    A work whose tropes sit closer to an exclude target than to the positive target is
    dropped from the results entirely."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        _seed_work(session, "The Long War", "Grimdark Author", GRIMDARK)
        _seed_work(session, "A Courtship", "Romance Author", ROMANCE)
        session.commit()

    def fake_embedding(self, text):
        return FIXTURE[text]

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", fake_embedding):
        results = search_internal_database(target_tropes=["enemies to lovers"], exclude_tropes=["grimdark war"])

    titles = [r["title"] for r in results]
    assert "A Courtship" in titles
    assert "The Long War" not in titles


def _seed_troped_work(session, title, links, *, genres=None):
    """A work whose tropes are (name, relevance, justification). Embedded names come from
    the fixture and are shared between works; any other name is stored without a vector."""
    author = Author(name=f"{title} Author")
    work = Work(title=title, genres=genres)
    session.add_all([author, work])
    session.flush()
    session.add(WorkContributor(work=work, author=author, role="Author"))
    for name, relevance, justification in links:
        trope = session.query(Trope).filter(Trope.name == name).one_or_none()
        if trope is None:
            trope = Trope(name=name, embedding=FIXTURE.get(name))
            session.add(trope)
            session.flush()
        session.add(WorkTrope(work=work, trope=trope, relevance_score=relevance, justification=justification))
    session.flush()
    return work


_COURTSHIP_LINKS = [
    ("slow burn romance", 0.6, "j"),
    ("enemies to lovers", 0.9, "j"),
    ("Mentor's Death", 0.8, "j"),
    ("Letters Never Sent", 0.7, "j"),
    ("A Rival's Wedding", 0.5, "j"),
    ("Road Trip", 0.4, "j"),
    ("romance", 1.0, None),  # the genre re-encoded as a trope by the fast pass
]


@pytest.mark.db_integration
@pytest.mark.parametrize("path", ["candidates", "search"])
def test_candidates_carry_each_books_top_catalog_tropes(db_url, monkeypatch, path):
    """GH #68: the Librarian can only name a book's tropes if a tool returns them. Five
    names, in the To Read card's display order, the genre fallback left out — and copied
    into because_tropes they are kept as sent."""
    from agentic_librarian.core.turn_context import as_turn
    from agentic_librarian.mcp.server import get_recommendation_candidates, present_recommendations

    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    manager = DatabaseManager(db_url)
    set_db_manager(manager)
    with manager.get_session() as session:
        _seed_troped_work(session, "A Courtship", _COURTSHIP_LINKS, genres=["Romance"])
        _seed_troped_work(session, "Bare", [("enemies to lovers", 1.0, None)])

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", lambda self, text: FIXTURE[text]):
        if path == "candidates":
            rows = get_recommendation_candidates(target_tropes=["enemies to lovers"])["candidates"]
        else:
            rows = search_internal_database(target_tropes=["enemies to lovers"])

    by_title = {r["title"]: r for r in rows}
    expected = ["enemies to lovers", "Mentor's Death", "Letters Never Sent", "slow burn romance", "A Rival's Wedding"]
    assert by_title["A Courtship"]["tropes"] == expected
    assert by_title["Bare"]["tropes"] == ["enemies to lovers"]
    assert set(by_title["A Courtship"]) >= {"id", "title", "authors", "genres", "description", "tropes"}

    pick = {
        "work_id": by_title["A Courtship"]["id"],
        "title": "A Courtship",
        "justification": "Fits.",
        "because_tropes": expected[:3],
    }
    with as_turn(uuid4(), uuid4()):
        out = present_recommendations([pick])
    assert out["presented"][0]["because_tropes"] == expected[:3]


@pytest.mark.db_integration
def test_search_loads_tropes_in_a_fixed_number_of_queries(db_url, monkeypatch):
    """No N+1: returning tropes costs the same number of statements for one matching work
    as for four."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    manager = DatabaseManager(db_url)
    set_db_manager(manager)
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    def search() -> tuple[int, list[dict]]:
        statements.clear()
        with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", lambda self, text: FIXTURE[text]):
            rows = search_internal_database(target_tropes=["enemies to lovers"])
        return len(statements), rows

    with manager.get_session() as session:
        _seed_troped_work(session, "Book 0", _COURTSHIP_LINKS)
    event.listen(manager.engine, "before_cursor_execute", record)
    try:
        one, rows_one = search()
        with manager.get_session() as session:
            for n in range(1, 4):
                _seed_troped_work(session, f"Book {n}", _COURTSHIP_LINKS)
        four, rows_four = search()
    finally:
        event.remove(manager.engine, "before_cursor_execute", record)

    assert (len(rows_one), len(rows_four)) == (1, 4)
    assert all(len(r["tropes"]) == 5 for r in rows_four)
    assert four == one


def _set_pitch(manager, work_id, **columns):
    with manager.get_session() as session:
        session.execute(Suggestions.__table__.update().where(Suggestions.work_id == work_id).values(**columns))


def _candidate_titles(path: str) -> set[str]:
    from agentic_librarian.mcp.server import get_recommendation_candidates

    def fake_embedding(self, text):
        return FIXTURE[text]

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", fake_embedding):
        if path == "candidates":
            return {
                c["title"] for c in get_recommendation_candidates(target_tropes=["enemies to lovers"])["candidates"]
            }
        return {r["title"] for r in search_internal_database(target_tropes=["enemies to lovers"])}


@pytest.mark.db_integration
@pytest.mark.parametrize("path", ["candidates", "search"])
def test_search_excludes_dismissed_cooled_and_listed(db_url, monkeypatch, path):
    """GH #163, both search paths (the Librarian's curated candidates and the Critic's
    direct search): a book pitched within the cooldown, a book whose latest verdict is Not
    for me, and a book on the To Read list are all held back; an untouched one is not."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    manager = DatabaseManager(db_url)
    set_db_manager(manager)
    long_ago = datetime.now(UTC) - timedelta(days=400)

    with manager.get_session() as session:
        tropes = {}
        for name in ROMANCE:
            tropes[name] = Trope(name=name, embedding=FIXTURE[name])
            session.add(tropes[name])
        author = Author(name="Romance Author")
        session.add(author)
        session.flush()
        works = {}
        for title in ("Fresh", "Pitched Recently", "Dismissed Long Ago", "On The List", "Pitched Long Ago"):
            work = Work(title=title)
            session.add(work)
            session.flush()
            session.add(WorkContributor(work=work, author=author, role="Author"))
            for trope in tropes.values():
                session.add(WorkTrope(work=work, trope=trope))
            works[title] = work.id
        session.add(Suggestions(work_id=works["Pitched Recently"], user_id=DEFAULT_USER_ID, status="Suggested"))
        session.add(
            Suggestions(
                work_id=works["Dismissed Long Ago"], user_id=DEFAULT_USER_ID, status="Dismissed", suggested_at=long_ago
            )
        )
        session.add(
            Suggestions(
                work_id=works["Pitched Long Ago"], user_id=DEFAULT_USER_ID, status="Suggested", suggested_at=long_ago
            )
        )
        session.add(ToRead(work_id=works["On The List"], user_id=DEFAULT_USER_ID, source="reader", state="saved"))

    assert _candidate_titles(path) == {"Fresh", "Pitched Long Ago"}


@pytest.mark.db_integration
@pytest.mark.parametrize("path", ["candidates", "search"])
def test_search_readmits_after_cooldown(db_url, monkeypatch, path):
    """A pitched book is held back for the cooldown and is a candidate again after it; a
    dismissal then holds it back with no expiry (before #163, dismissing FREED the book)."""
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS", raising=False)
    manager = DatabaseManager(db_url)
    set_db_manager(manager)

    with manager.get_session() as session:
        work = _seed_work(session, "A Courtship", "Romance Author", ROMANCE)
        session.add(Suggestions(work=work, user_id=DEFAULT_USER_ID, status="Suggested", justification="prior"))
        session.commit()
        work_id = work.id

    assert _candidate_titles(path) == set()

    _set_pitch(manager, work_id, suggested_at=datetime.now(UTC) - timedelta(days=61))
    assert _candidate_titles(path) == {"A Courtship"}

    monkeypatch.setenv("PITCH_COOLDOWN_DAYS", "90")  # tunable without a deploy
    assert _candidate_titles(path) == set()
    monkeypatch.delenv("PITCH_COOLDOWN_DAYS")

    _set_pitch(manager, work_id, status="Dismissed")
    assert _candidate_titles(path) == set()


@pytest.mark.db_integration
def test_user_trope_preferences_ranked_by_lift(db_url):
    """#125 #70: ranking is by lift vs the catalog baseline, not raw frequency. "Fantasy"
    is on every catalog work (2 read + 2 unread) so it is merely ubiquitous (lift ~= 1);
    "Mystery" only appears on a work the user actually read, so the user over-indexes on
    it relative to the catalog -> Mystery ranks first even though Fantasy has more raw
    links."""
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        fantasy = Trope(name="Fantasy")
        mystery = Trope(name="Mystery")
        session.add_all([fantasy, mystery])
        session.flush()

        def _add_work(title, tropes, *, read):
            author = Author(name=f"Auth {title}")
            session.add(author)
            session.flush()
            work = Work(title=title)
            session.add(work)
            session.flush()
            session.add(WorkContributor(work=work, author=author, role="Author"))
            for t in tropes:
                session.add(WorkTrope(work=work, trope=t, justification="evidence"))
            edition = Edition(work=work, format="hardcover")
            session.add(edition)
            session.flush()
            if read:
                session.add(ReadingHistory(edition=edition, user_id=DEFAULT_USER_ID, date_completed=date(2020, 1, 1)))
            return work

        # Read works: both carry Fantasy; only one also carries Mystery.
        _add_work("Read Book 0", [fantasy, mystery], read=True)
        _add_work("Read Book 1", [fantasy], read=True)
        # Unread catalog works: both carry Fantasy (making it ubiquitous), neither carries Mystery.
        _add_work("Catalog Book 0", [fantasy], read=False)
        _add_work("Catalog Book 1", [fantasy], read=False)
        session.commit()

    prefs = get_user_trope_preferences()
    assert prefs[0] == "Mystery", prefs
    assert set(prefs) == {"Fantasy", "Mystery"}, prefs


@pytest.mark.db_integration
def test_user_trope_preferences_excludes_null_justification_pollution(db_url):
    """#125 #70: fallback-pollution links (justification IS NULL) must not surface in
    preferences at all, even when they dominate the user's raw link counts. The user's
    read works carry a NULL-justification "attractor" trope (fallback pollution) plus a
    justified "specific" trope (a real scout link) -> only the specific trope appears."""
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)

    with test_db_manager.get_session() as session:
        attractor = Trope(name="The Dark Night of the Soul")
        specific = Trope(name="Warrior Romance")
        session.add_all([attractor, specific])
        session.flush()

        author = Author(name="Pollution Author")
        session.add(author)
        session.flush()
        work = Work(title="Polluted Book")
        session.add(work)
        session.flush()
        session.add(WorkContributor(work=work, author=author, role="Author"))
        # Fallback pollution: NULL justification (the default when omitted).
        session.add(WorkTrope(work=work, trope=attractor))
        # Real scout link: justified.
        session.add(WorkTrope(work=work, trope=specific, justification="scout evidence"))
        edition = Edition(work=work, format="hardcover")
        session.add(edition)
        session.flush()
        session.add(ReadingHistory(edition=edition, user_id=DEFAULT_USER_ID, date_completed=date(2020, 1, 1)))
        session.commit()

    prefs = get_user_trope_preferences()
    assert "The Dark Night of the Soul" not in prefs, prefs
    assert prefs == ["Warrior Romance"], prefs


@pytest.mark.db_integration
def test_get_to_read_list_scores_an_embedded_work(db_url, monkeypatch):
    # Regression: a listed work whose trope carries a real (array-valued) embedding must be
    # scorable. `if wt.trope.embedding` raised "truth value of an array is ambiguous" — surfaced by
    # the live recommendation e2e. The fix is an `is not None` check.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    test_db_manager = DatabaseManager(db_url)
    set_db_manager(test_db_manager)
    with test_db_manager.get_session() as session:
        author = Author(name="Romance Author")
        session.add(author)
        session.flush()
        work = Work(title="A Courtship")
        session.add(work)
        session.flush()
        session.add(WorkContributor(work=work, author=author, role="Author"))
        trope = Trope(name="enemies to lovers", embedding=FIXTURE["enemies to lovers"])
        session.add(trope)
        session.flush()
        session.add(WorkTrope(work=work, trope=trope))
        session.add(ToRead(work_id=work.id, user_id=DEFAULT_USER_ID, source="reader", state="saved"))
        session.commit()

    def fake_embedding(self, text):
        return FIXTURE[text]

    with patch("agentic_librarian.mcp.server.TropeManager._get_embedding", fake_embedding):
        results = get_to_read_list(target_tropes=["enemies to lovers"])

    assert [r["title"] for r in results] == ["A Courtship"]
