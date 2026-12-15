from datetime import date
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    ReadingHistory,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.tag_seed import tag

pytestmark = pytest.mark.db_integration


@pytest.fixture
def client(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(api_main, "db_manager", manager)
    monkeypatch.setattr(analysis_mod, "db_manager", manager)
    monkeypatch.setitem(
        api_main.app.dependency_overrides,
        auth.get_current_user,
        lambda: auth.AuthenticatedUser(id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL),
    )
    yield TestClient(api_main.app)


def _seed_read(
    manager,
    *,
    user_id,
    title,
    author,
    genres,
    moods,
    tropes,
    narrator=None,
    fmt="audiobook",
    rating=4,
    completed=None,
    styles=None,
):
    with manager.get_session() as s:
        work = Work(title=title, genres=genres, moods=moods)
        s.add(work)
        s.flush()
        # uq_authors_name_lower: one author across several books, as the catalog holds it.
        a = s.query(Author).filter(func.lower(Author.name) == author.lower()).one_or_none()
        if a is None:
            a = Author(name=author)
            s.add(a)
            s.flush()
        s.add(WorkContributor(work_id=work.id, author_id=a.id, role="Author"))
        for tname in tropes:
            t = Trope(name=f"{tname}-{uuid4().hex[:6]}")  # unique() on tropes.name
            s.add(t)
            s.flush()
            s.add(WorkTrope(work_id=work.id, trope_id=t.id, relevance_score=1.0))
        work_id = work.id
        edition = Edition(work_id=work.id, format=fmt)
        if narrator:
            # uq_narrators_name_lower (GH #95): reuse an existing narrator by
            # case-insensitive name instead of blindly inserting, so callers can pass
            # the same narrator name across multiple _seed_read calls (e.g. to model
            # one narrator across two books) without a UniqueViolation.
            n = s.query(Narrator).filter(func.lower(Narrator.name) == narrator.lower()).one_or_none()
            if n is None:
                n = Narrator(name=narrator)
                s.add(n)
                s.flush()
            edition.narrators.append(n)
        s.add(edition)
        s.flush()
        s.add(
            ReadingHistory(
                edition_id=edition.id,
                user_id=user_id,
                date_completed=completed or date.today(),
                user_rating=rating,
            )
        )
        s.flush()
    if styles:
        tag(manager, Entity.WORK, work_id, styles)


def test_analysis_aggregates_the_users_reading(client, db_url):
    manager = DatabaseManager(db_url)
    _seed_read(
        manager,
        user_id=DEFAULT_USER_ID,
        title="Dune",
        author="Herbert",
        genres=["Sci-Fi"],
        moods=["epic"],
        tropes=["chosen-one"],
        narrator="Vance",
        rating=5,
    )
    _seed_read(
        manager,
        user_id=DEFAULT_USER_ID,
        title="Hyperion",
        author="Simmons",
        genres=["Sci-Fi"],
        moods=["dark"],
        tropes=["chosen-one"],
        narrator="Vance",
        rating=3,
    )

    body = client.get("/api/analysis").json()

    snap = body["snapshot"]
    assert snap["total_read"] == 2
    assert snap["average_rating"] == 4.0
    assert snap["distinct_authors"] == 2
    assert {f["name"]: f["count"] for f in snap["formats"]} == {"audiobook": 2}
    assert {g["name"]: g["count"] for g in body["genres"]} == {"Sci-Fi": 2}
    assert {m["name"] for m in body["moods"]} == {"epic", "dark"}
    assert len(body["top_tropes"]) == 2
    assert {a["name"]: a["count"] for a in body["authors"]} == {"Herbert": 1, "Simmons": 1}
    assert {n["name"]: n["count"] for n in body["narrators"]} == {"Vance": 2}


def test_analysis_empty_for_user_with_no_reading(client):
    body = client.get("/api/analysis").json()
    assert body["snapshot"] == {
        "total_read": 0,
        "read_this_year": 0,
        "average_rating": None,
        "distinct_authors": 0,
        "formats": [],
    }
    assert body["genres"] == []
    assert body["moods"] == []
    assert body["top_tropes"] == []
    assert body["authors"] == []
    assert body["narrators"] == []


def test_analysis_excludes_other_users(client, db_url):
    manager = DatabaseManager(db_url)
    other_id = uuid4()
    with manager.get_session() as s:
        s.add(User(id=other_id, email="other3@example.com"))
        s.flush()
    _seed_read(
        manager,
        user_id=other_id,
        title="NotMine",
        author="Ghost",
        genres=["Horror"],
        moods=["creepy"],
        tropes=["haunting"],
    )

    body = client.get("/api/analysis").json()
    assert body["snapshot"]["total_read"] == 0  # other user's reading is invisible


def test_analysis_includes_style_radar_and_cloud_keys(client, db_url):
    manager = DatabaseManager(db_url)
    _seed_read(
        manager,
        user_id=DEFAULT_USER_ID,
        title="Dune",
        author="Herbert",
        genres=["Sci-Fi"],
        moods=["epic"],
        tropes=["chosen-one"],
        styles={"pacing": ["Measured"], "tone": ["Atmospheric"], "perspective": ["Third-Person Omniscient"]},
    )
    body = client.get("/api/analysis").json()

    assert body["style_radar"] == {
        "pace": pytest.approx(1 / 3),  # Measured: step 1 of 0..3
        "density": None,
        "depth": None,
        "inner_focus": None,
        "humor": None,
        "warmth": None,
        "lexicon": None,
        "world_building": None,
    }
    cloud = {row["name"]: row["count"] for row in body["style_cloud"]}
    assert cloud == {"Atmospheric": 1, "Third-Person Omniscient": 1}


def test_analysis_empty_user_has_empty_style_fields(client):
    body = client.get("/api/analysis").json()
    assert body["style_cloud"] == []
    assert all(v is None for v in body["style_radar"].values())
    assert body["author_styles"] == {"min_tagged_works": 3, "authors": []}


# --- per-author radars (GH #71) ---------------------------------------------------------------------

_SLOW = {"pacing": ["Slow-Burn"], "prose_density": ["Ornate"]}
_FAST = {"pacing": ["Fast-Paced"], "prose_density": ["Spare"]}


def _read_by(manager, author, n, *, user_id=DEFAULT_USER_ID, styles=None, prefix=""):
    for i in range(n):
        _seed_read(
            manager,
            user_id=user_id,
            title=f"{prefix}{author} {i}",
            author=author,
            genres=["Fantasy"],
            moods=["calm"],
            tropes=[],
            styles=styles,
        )


def test_author_styles_score_each_author_like_the_aggregate_for_this_reader_only(client, db_url):
    manager = DatabaseManager(db_url)
    other_id = uuid4()
    with manager.get_session() as s:
        s.add(User(id=other_id, email="other71@example.com"))
        s.flush()
    _read_by(manager, "Le Guin", 3, styles=_SLOW)
    _read_by(manager, "Butcher", 2, styles=_FAST)
    _read_by(manager, "Sanderson", 1)  # untagged
    # another reader's books by Le Guin must not count toward this reader's Le Guin
    _read_by(manager, "Le Guin", 4, user_id=other_id, styles=_FAST, prefix="theirs ")

    body = client.get("/api/analysis").json()

    styles = body["author_styles"]
    assert styles["min_tagged_works"] == 3
    rows = styles["authors"]
    assert [r["author"] for r in rows] == ["Le Guin", "Butcher", "Sanderson"]
    le_guin, butcher, sanderson = rows
    assert (le_guin["work_count"], le_guin["tagged_work_count"], le_guin["enough_data"]) == (3, 3, True)
    assert le_guin["scores"] == {
        "pace": 0.0,  # Slow-Burn: step 0 of 0..3
        "density": 1.0,  # Ornate: step 4 of 0..4
        "depth": None,
        "inner_focus": None,
        "humor": None,
        "warmth": None,
        "lexicon": None,
        "world_building": None,
    }
    assert (butcher["tagged_work_count"], butcher["enough_data"], butcher["scores"]) == (2, False, None)
    assert (sanderson["work_count"], sanderson["tagged_work_count"], sanderson["scores"]) == (1, 0, None)
    assert all(r["author_id"] for r in rows)
    # the aggregate over the same five tagged reads: Le Guin's three and Butcher's two
    assert body["style_radar"]["pace"] == pytest.approx(2 / 5)


def test_author_styles_add_no_query_per_author(client, db_url):
    """The per-author radar reads the contributors the endpoint already loads: the statement
    count of a page load does not grow with the number of authors."""
    from sqlalchemy import event

    manager = DatabaseManager(db_url)
    engine = analysis_mod.db_manager.engine
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    _read_by(manager, "Solo", 3, styles=_SLOW)
    event.listen(engine, "before_cursor_execute", record)
    try:
        client.get("/api/analysis")
        one_author = len(statements)
        for name in ("Second", "Third", "Fourth", "Fifth"):
            _read_by(manager, name, 3, styles=_FAST)
        statements.clear()
        body = client.get("/api/analysis").json()
        five_authors = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(body["author_styles"]["authors"]) == 5
    assert all(r["enough_data"] for r in body["author_styles"]["authors"])
    assert five_authors == one_author
