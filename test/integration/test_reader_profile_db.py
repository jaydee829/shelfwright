"""`get_reader_profile` against Postgres: the real statements, every field asserted (GH #258).

The unit tests prove the arithmetic on made-up readers and inspect the SQL text; these run the
statements. Dana is inserted from the same description the unit tests use
(`test/reader_profile_fakes.py`), so the database path has to arrive at the design's Appendix A
too. Beside her are a second reader who read all of her books and rated every one of them 1,
and a third with no history: three readers in one database, each with their own profile.

Every reader, title and author here is invented.
"""

from __future__ import annotations

import json
from datetime import date
from uuid import UUID

import pytest
from sqlalchemy import select

from agentic_librarian.agents.genre_list import closed_list
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    TROPE_PROPOSED,
    Author,
    Edition,
    ReadingHistory,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.tag_seed import tag
from test.reader_profile_fakes import DANA_PROFILE, FakeReader, dana

pytestmark = pytest.mark.db_integration

SHADOW_ID = UUID("00000000-0000-4000-8000-0000000000e2")
NOBODY_ID = UUID("00000000-0000-4000-8000-0000000000e3")
EDGE_ID = UUID("00000000-0000-4000-8000-0000000000e4")
PRIVATE_TITLE = "A Private Title Nobody Should See"
PRIVATE_AUTHOR = "Quillon Vantablack"

EMPTY_PROFILE = {
    "books_read": 0,
    "books_rated": 0,
    "basis": "thin",
    "tropes": [],
    "genres": [],
    "style": {"books_tagged": 0, "usual": {}, "tags": []},
}


@pytest.fixture
def manager(db_url, monkeypatch):
    """The tools module on the test database, and every road to a model or an embedder shut."""
    test_manager = DatabaseManager(db_url)
    original = mcp_server.db_manager
    mcp_server.set_db_manager(test_manager)

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the reader profile must not embed or call a model")

    for name in ("get_cached_embedding", "_warm_embeddings", "_embed_style", "_warm_tag_embeddings", "TropeManager"):
        monkeypatch.setattr(mcp_server, name, refuse)
    yield test_manager
    mcp_server.set_db_manager(original)


def _trope(session, cache: dict[str, Trope], name: str, **columns) -> Trope:
    if name not in cache:
        cache[name] = Trope(name=name, **columns)
        session.add(cache[name])
        session.flush()
    return cache[name]


def _catalog_work(session, title: str, trope: Trope, justification: str | None = "evidence") -> Work:
    work = Work(title=title)
    session.add(work)
    session.flush()
    session.add(WorkTrope(work_id=work.id, trope_id=trope.id, justification=justification))
    return work


def _seed(test_manager, reader: FakeReader, user_id: UUID) -> dict[str, UUID]:
    """Insert a made-up reader and the catalog around them.

    Returns:
        ``{book key: edition id}`` for the reader's books.
    """
    editions: dict[str, UUID] = {}
    tagged: dict[UUID, dict[str, list[str]]] = {}
    with test_manager.get_session() as session:
        author = Author(name=PRIVATE_AUTHOR)
        session.add(author)
        session.flush()
        tropes: dict[str, Trope] = {}
        carried: dict[str, int] = {}
        for book in reader.books:
            work = Work(title=f"{PRIVATE_TITLE}: {book.key}", genres=list(book.genres) or None)
            session.add(work)
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            edition = Edition(work_id=work.id, format="ebook")
            session.add(edition)
            session.flush()
            editions[book.key] = edition.id
            for finished, rating in ((book.finished, book.rating), *book.earlier_reads):
                session.add(
                    ReadingHistory(edition_id=edition.id, user_id=user_id, date_completed=finished, user_rating=rating)
                )
            for name in book.tropes:
                session.add(
                    WorkTrope(work_id=work.id, trope_id=_trope(session, tropes, name).id, justification="evidence")
                )
                carried[name] = carried.get(name, 0) + 1
            if book.style is not None:
                tagged[work.id] = {name: list(tags) for name, tags in book.style.items()}
        # The rest of the catalog: enough other books per trope to reach the stated counts, then
        # books with an unrelated trope up to the stated number of books carrying any trope.
        troped = sum(1 for book in reader.books if book.tropes)
        for name, count in reader.catalog_counts.items():
            for n in range(count - carried.get(name, 0)):
                _catalog_work(session, f"Catalog {name} {n}", _trope(session, tropes, name))
                troped += 1
        for n in range(reader.catalog_books - troped):
            _catalog_work(session, f"Catalog filler {n}", _trope(session, tropes, "Unrelated Filler"))
    for work_id, styles in tagged.items():
        tag(test_manager, Entity.WORK, work_id, styles)
    return editions


def _no_private_text(profile: dict) -> None:
    text = json.dumps(profile)
    assert PRIVATE_TITLE not in text and "Private" not in text
    assert PRIVATE_AUTHOR not in text and "Quillon" not in text
    assert "2026-" not in text and "2025-" not in text


def test_three_readers_in_one_database_each_get_their_own_profile(manager):
    reader = dana()
    editions = _seed(manager, reader, DEFAULT_USER_ID)
    with manager.get_session() as session:
        session.add_all(
            [User(id=SHADOW_ID, email="shadow@example.invalid"), User(id=NOBODY_ID, email="nobody@example.invalid")]
        )
        session.flush()
        # The shadow reader finished every one of Dana's books and rated each of them 1.
        for edition_id in editions.values():
            session.add(
                ReadingHistory(edition_id=edition_id, user_id=SHADOW_ID, date_completed=date(2024, 2, 2), user_rating=1)
            )

    with as_user(DEFAULT_USER_ID):
        danas = mcp_server.get_reader_profile()
    with as_user(SHADOW_ID):
        shadows = mcp_server.get_reader_profile()
    with as_user(NOBODY_ID):
        nobodys = mcp_server.get_reader_profile()

    # Dana: the design's Appendix A, untouched by a hundred 1-star ratings on the same books.
    assert danas == DANA_PROFILE
    # The shadow reader rates everything the same, so every count of liked and rated low is 0
    # and the order is the catalog comparison alone, with the single-book trope last.
    assert shadows == {
        "books_read": 100,
        "books_rated": 100,
        "basis": "ratings",
        "tropes": [
            {"trope": "Amateur Sleuth", "books": 15, "liked": 0, "rated_low": 0},
            {"trope": "Enemies to Lovers", "books": 20, "liked": 0, "rated_low": 0},
            {"trope": "Found Family", "books": 30, "liked": 0, "rated_low": 0},
            {"trope": "Heist", "books": 1, "liked": 0, "rated_low": 0},
        ],
        "genres": DANA_PROFILE["genres"],
        "style": {
            "books_tagged": 34,
            # By plain count no pacing reaches half of the 34 (16, 14 and 4).
            "usual": {"humor": "Occasional Humor"},
            "tags": [
                {"tag": "First-Person", "books": 18, "liked": 0, "rated_low": 0},
                {"tag": "Dual POV", "books": 14, "liked": 0, "rated_low": 0},
                {"tag": "Single POV", "books": 12, "liked": 0, "rated_low": 0},
                {"tag": "Atmospheric", "books": 11, "liked": 0, "rated_low": 0},
            ],
        },
    }
    assert nobodys == EMPTY_PROFILE
    for profile in (danas, shadows, nobodys):
        _no_private_text(profile)


def test_rereads_bad_ratings_unapproved_tropes_and_unjustified_links(manager):
    """One reader whose rows hold every state the statements must sort out.

    Four books. A was read twice, in two editions: rated 2 in 2020 and 5 in 2026. B's rating
    is 0 and C's is 6 (old rows), so both are unrated. D is rated 4. The baseline is
    (5 + 3 + 3 + 4) / 4 = 3.75, so A is liked and nothing is rated low.

    "Heist" is on A and D and on 2 other catalog books; "Quiet" on B and C and on 1 other.
    Seven catalog books carry an approved, justified trope, so with add-one smoothing
    Heist scores (2/4) / (5/8) x 1.2 = 0.96 and Quiet (2/4) / (4/8) x 1 = 1.0: Quiet first.
    Six more books carry "Quiet" on a link with no justification; counted by mistake they
    would put Heist first. "Polluted" (no justification) and "Proposed Thing" (not approved)
    sit on the reader's own books and must not be listed.
    """
    with manager.get_session() as session:
        session.add(User(id=EDGE_ID, email="edge@example.invalid"))
        author = Author(name=PRIVATE_AUTHOR)
        session.add(author)
        session.flush()
        tropes: dict[str, Trope] = {}
        heist, quiet, polluted = (_trope(session, tropes, name) for name in ("Heist", "Quiet", "Polluted"))
        proposed = _trope(session, tropes, "Proposed Thing", status=TROPE_PROPOSED)
        works = {}
        for key, genres in (("A", ["Crime", "Thriller"]), ("B", ["Crime"]), ("C", None), ("D", [])):
            works[key] = Work(title=f"{PRIVATE_TITLE}: {key}", genres=genres)
            session.add(works[key])
            session.flush()
            session.add(WorkContributor(work_id=works[key].id, author_id=author.id, role="Author"))
            session.add(WorkTrope(work_id=works[key].id, trope_id=polluted.id, justification=None))
        for key, trope in (("A", heist), ("D", heist), ("B", quiet), ("C", quiet), ("A", proposed), ("B", proposed)):
            session.add(WorkTrope(work_id=works[key].id, trope_id=trope.id, justification="evidence"))
        reads = [
            ("A", "ebook", date(2020, 1, 1), 2),
            ("A", "audiobook", date(2026, 1, 1), 5),
            ("B", "ebook", date(2025, 6, 1), 0),
            ("C", "ebook", date(2025, 5, 1), 6),
            ("D", "ebook", date(2025, 4, 1), 4),
        ]
        for key, fmt, finished, rating in reads:
            edition = Edition(work_id=works[key].id, format=fmt)
            session.add(edition)
            session.flush()
            session.add(
                ReadingHistory(edition_id=edition.id, user_id=EDGE_ID, date_completed=finished, user_rating=rating)
            )
        for n in range(2):
            _catalog_work(session, f"Catalog Heist {n}", heist)
        _catalog_work(session, "Catalog Quiet 0", quiet)
        for n in range(6):
            _catalog_work(session, f"Catalog unjustified Quiet {n}", quiet, justification=None)
        _catalog_work(session, "Catalog proposed only", proposed)
        tagged_work = works["D"].id
    tag(manager, Entity.WORK, tagged_work, {"pacing": ["Brisk"], "tone": ["Hopeful"]})

    with as_user(EDGE_ID):
        profile = mcp_server.get_reader_profile()

    assert profile == {
        "books_read": 4,
        "books_rated": 2,
        "basis": "thin",
        "tropes": [
            {"trope": "Quiet", "books": 2, "liked": 0, "rated_low": 0},
            {"trope": "Heist", "books": 2, "liked": 1, "rated_low": 0},
        ],
        "genres": [{"genre": "Crime", "books": 2}, {"genre": "Thriller", "books": 1}],
        # One tagged book: under the five a usual tag or a listed tag needs.
        "style": {"books_tagged": 1, "usual": {}, "tags": []},
    }
    _no_private_text(profile)
    # The default user, who has read nothing here, sees none of it.
    with as_user(DEFAULT_USER_ID):
        assert mcp_server.get_reader_profile() == EMPTY_PROFILE


def test_the_tool_writes_nothing(manager):
    """A read-only tool: the row counts of the tables it reads are the same after the call."""
    _seed(manager, FakeReader(dana().books[:20], {"Amateur Sleuth": 9, "Found Family": 12}, 30), DEFAULT_USER_ID)

    def counts() -> dict[str, int]:
        with manager.get_session() as session:
            models = (Work, Edition, ReadingHistory, Trope, WorkTrope)
            return {model.__tablename__: session.query(model).count() for model in models}

    before = counts()
    with as_user(DEFAULT_USER_ID):
        profile = mcp_server.get_reader_profile()

    assert counts() == before
    assert profile["books_read"] == 20 and profile["tropes"]


def test_the_preflight_reads_the_same_reader_on_read_only_sessions(manager, db_url):
    """`librarian-eval readers preflight` (evals/preflight.py), executed. Its three tool calls,
    made on sessions the server holds read-only, return what the tools return through the app's
    own manager; its shelf is the reader's books with their titles, genres and approved tropes."""
    from agentic_librarian.evals import preflight
    from agentic_librarian.evals.personas import template_email

    reader = dana()
    _seed(manager, reader, DEFAULT_USER_ID)
    with manager.get_session() as session:
        session.add(User(id=SHADOW_ID, email=template_email("made_up")))
    with as_user(DEFAULT_USER_ID):
        through_the_app = (
            mcp_server.get_user_trope_preferences(),
            mcp_server.get_reader_profile(),
            mcp_server.get_reader_profile_with_genres(),
        )

    old, profile, rated = preflight.taste_tool_results(db_url, DEFAULT_USER_ID)

    assert (old, profile, rated) == through_the_app
    assert rated["genres"] and all({"liked", "rated_low"} <= set(entry) for entry in rated["genres"])
    assert old and isinstance(old, list) and profile["books_read"] == DANA_PROFILE["books_read"]
    lines, ok = preflight.taste_lines("made_up", old, profile, rated)
    assert ok is True and not any("PROBLEM" in line for line in lines)
    # The tools module has the test's manager back.
    assert mcp_server.db_manager is manager

    with manager.get_session() as session:
        shelf, level = preflight.read_shelf(session, DEFAULT_USER_ID)
        names = preflight.approved_trope_names(session)
        users = preflight.template_user_ids(session, ["made_up", "made_up__holdout"])
        listed = preflight.analyst_genres(session)

    assert users == {"made_up": SHADOW_ID}
    # The list is read as the Analyst's is: what each work carries, through the same rule.
    with manager.get_session() as session:
        assert listed and listed == closed_list(session.scalars(select(Work.genres)).all())
    assert level == pytest.approx(4.0)  # Dana's baseline (test/reader_profile_fakes.py)
    assert len(shelf) == profile["books_read"]
    assert sum(1 for book in shelf if book.rating is not None) == profile["books_rated"]
    assert all(book.title.startswith(PRIVATE_TITLE) for book in shelf)
    on_the_shelf = {trope for book in shelf for trope in book.tropes}
    assert {entry["trope"] for entry in profile["tropes"]} <= on_the_shelf <= set(names)
    assert {genre for book in shelf for genre in book.genres} >= {entry["genre"] for entry in profile["genres"]}

    # A read-only session refuses a write at the server, so the tools cannot change a template.
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    read_only = preflight.read_only_manager(db_url)
    try:
        with pytest.raises(DBAPIError), read_only.get_session() as session:
            session.execute(text("UPDATE users SET email = email"))
    finally:
        read_only.engine.dispose()
