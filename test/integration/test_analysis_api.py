from datetime import date, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func

from agentic_librarian.api import analysis as analysis_mod
from agentic_librarian.api import auth
from agentic_librarian.api import main as api_main
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import (
    TROPE_PROPOSED,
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
    # GH #257: a signature trope needs a justified link on 3 books; these two books have none.
    assert body["top_tropes"] == []
    assert body["signature_min_books"] == 3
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
    assert body["signature_min_books"] == 3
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
    assert body["author_radars"] == {"min_tagged_works": 3, "min_axis_works": 3, "authors": []}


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


def test_author_radars_score_each_author_like_the_aggregate_for_this_reader_only(client, db_url):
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

    styles = body["author_radars"]
    assert styles["min_tagged_works"] == 3
    rows = styles["authors"]
    assert [r["author"] for r in rows] == ["Le Guin", "Butcher", "Sanderson"]
    le_guin, butcher, sanderson = rows
    assert (le_guin["work_count"], le_guin["tagged_work_count"], le_guin["enough_data"]) == (3, 3, True)
    no_books = dict.fromkeys(("depth", "inner_focus", "humor", "warmth", "lexicon", "world_building"), 0)
    assert le_guin["axis_work_counts"] == {"pace": 3, "density": 3, **no_books}
    assert butcher["axis_work_counts"] == {"pace": 2, "density": 2, **no_books}
    assert sanderson["axis_work_counts"] == {"pace": 0, "density": 0, **no_books}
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


def test_author_radars_withhold_a_shape_whose_spoke_rests_on_one_book_reread_or_not(client, db_url):
    """GH #267 through the endpoint. Three books by one author all carry Pace and Density;
    one also carries Warmth, and it was read twice. The reader's own shape draws Warmth, so
    the author's shape would have drawn that one book's tag as the author's Warmth. It is
    withheld whole, and the second read of the book adds no support. A second author with
    three books on every drawn spoke is still drawn."""
    manager = DatabaseManager(db_url)
    warm = {**_SLOW, "emotional_distance": ["Intimate"]}
    _read_by(manager, "Ada Writer", 1, styles=warm, prefix="warm ")
    _read_by(manager, "Ada Writer", 2, styles=_SLOW)
    _read_by(manager, "Bea Author", 3, styles={**_FAST, "emotional_distance": ["Clinical"]})
    with manager.get_session() as s:
        edition_id = (
            s.query(Edition.id)
            .join(Work, Work.id == Edition.work_id)
            .filter(Work.title == "warm Ada Writer 0")
            .scalar()
        )
        s.add(
            ReadingHistory(
                edition_id=edition_id,
                user_id=DEFAULT_USER_ID,
                date_completed=date.today() - timedelta(days=400),
                user_rating=5,
            )
        )

    body = client.get("/api/analysis").json()

    assert body["style_radar"]["warmth"] == pytest.approx(2 / 5)  # the reader's own shape still draws it
    styles = body["author_radars"]
    assert (styles["min_tagged_works"], styles["min_axis_works"]) == (3, 3)
    ada, bea = styles["authors"]
    no_books = dict.fromkeys(("depth", "inner_focus", "humor", "lexicon", "world_building"), 0)
    assert (ada["author"], ada["work_count"], ada["tagged_work_count"]) == ("Ada Writer", 3, 3)
    assert ada["axis_work_counts"] == {"pace": 3, "density": 3, "warmth": 1, **no_books}
    assert (ada["enough_data"], ada["scores"]) == (False, None)
    assert (bea["author"], bea["work_count"], bea["tagged_work_count"]) == ("Bea Author", 3, 3)
    assert bea["axis_work_counts"] == {"pace": 3, "density": 3, "warmth": 3, **no_books}
    assert bea["enough_data"] is True
    assert (bea["scores"]["pace"], bea["scores"]["density"], bea["scores"]["warmth"]) == (1.0, 0.0, 0.0)


def test_author_radars_add_no_query_per_author(client, db_url):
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

    assert len(body["author_radars"]["authors"]) == 5
    assert all(r["enough_data"] for r in body["author_radars"]["authors"])
    assert five_authors == one_author


# --- signature tropes (GH #257, ADR-132) -------------------------------------------------------------


def _seed_troped_books(manager, *, user_id, prefix, links, rereads=(), status=None):
    """Books ``{prefix}0..`` read once each by ``user_id``, unrated, with the given trope links.

    ``links`` maps a trope name to ``[(book index, justified?), ...]``; one Trope row per name is
    shared by every book that carries it, as in the catalog. ``status`` maps a name to a
    non-default status. ``rereads`` are book indexes read a second time, a year earlier.
    Returns each book's work id, captured before the session closes.
    """
    status = status or {}
    count = 1 + max(i for on in links.values() for i, _ in on)
    work_ids = []
    with manager.get_session() as s:
        editions = []
        for i in range(count):
            work = Work(title=f"{prefix}{i}", genres=["Fantasy"], moods=["calm"])
            s.add(work)
            s.flush()
            edition = Edition(work_id=work.id, format="ebook")
            s.add(edition)
            s.flush()
            work_ids.append(work.id)
            editions.append(edition.id)
        for name, on in links.items():
            trope = s.query(Trope).filter(Trope.name == name).one_or_none()
            if trope is None:
                trope = Trope(name=name, **({"status": status[name]} if name in status else {}))
                s.add(trope)
                s.flush()
            for i, justified in on:
                s.add(
                    WorkTrope(
                        work_id=work_ids[i],
                        trope_id=trope.id,
                        relevance_score=1.0,
                        justification="The plot turns on it." if justified else None,
                    )
                )
        for i, edition_id in enumerate(editions):
            s.add(ReadingHistory(edition_id=edition_id, user_id=user_id, date_completed=date.today(), user_rating=None))
            if i in rereads:
                s.add(
                    ReadingHistory(
                        edition_id=edition_id,
                        user_id=user_id,
                        date_completed=date.today() - timedelta(days=365),
                        user_rating=None,
                    )
                )
        s.flush()
    return work_ids


def _yes(*indexes):
    return [(i, True) for i in indexes]


def test_signature_tropes_are_the_distinctive_ones_on_three_books_by_the_chats_ranking(client, db_url):
    manager = DatabaseManager(db_url)
    other_id = uuid4()
    with manager.get_session() as s:
        s.add(User(id=other_id, email="other257@example.com"))
        s.flush()
    # Another reader's twenty books all carry Found Family: it is common in the catalog.
    _seed_troped_books(manager, user_id=other_id, prefix="Theirs ", links={"Found Family": _yes(*range(20))})
    _seed_troped_books(
        manager,
        user_id=DEFAULT_USER_ID,
        prefix="Mine ",
        links={
            "Heist": _yes(0, 1, 2),
            "Found Family": _yes(0, 1, 2, 3, 4),
            # On five books but never justified: the chat does not read it, nor does the page.
            "Pioneer Spirit": [(i, False) for i in range(5)],
            "Two Books": _yes(3, 4),
            # Read three times over two books: still two books.
            "Reread Twice": _yes(4, 5),
            "Not Approved": _yes(0, 1, 2),
        },
        rereads=(5,),
        status={"Not Approved": TROPE_PROPOSED},
    )

    body = client.get("/api/analysis").json()

    assert body["snapshot"]["total_read"] == 7  # six books, one read twice
    assert body["signature_min_books"] == 3
    # Heist: (3/6) / (4/27); Found Family: (5/6) / (26/27). The catalog has 26 books with a
    # justified, approved trope: these six and the other reader's twenty.
    assert body["top_tropes"] == [
        {"name": "Heist", "count": 3, "weight": 1.0},
        {"name": "Found Family", "count": 5, "weight": 0.917},
    ]
    # The other lists still count history rows.
    assert {g["name"]: g["count"] for g in body["genres"]} == {"Fantasy": 7}


def test_signature_tropes_cost_a_fixed_number_of_statements(client, db_url):
    """The ranking reads the profile's four statements, one of them the catalog counts for every
    trope at once: the page's statement count does not grow with the reader's tropes."""
    from sqlalchemy import event

    manager = DatabaseManager(db_url)
    engine = analysis_mod.db_manager.engine
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    _seed_troped_books(manager, user_id=DEFAULT_USER_ID, prefix="First ", links={"Heist": _yes(0, 1, 2)})
    event.listen(engine, "before_cursor_execute", record)
    try:
        client.get("/api/analysis")
        few = len(statements)
        more = {f"Trope {k}": _yes(k, k + 1, k + 2) for k in range(8)}
        _seed_troped_books(manager, user_id=DEFAULT_USER_ID, prefix="Second ", links=more)
        statements.clear()
        body = client.get("/api/analysis").json()
        many = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(body["top_tropes"]) == 9
    assert many == few
    assert sum(1 for sql in statements if "GROUP BY tropes.name" in sql) == 1
