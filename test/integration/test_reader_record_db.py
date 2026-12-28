"""`reader_record` on a real Postgres (GH #334, ADR-115): the reads behind it, through both tools.

The unit tests prove the counting on made-up readers and inspect the SQL text; these run the
statements. Every reader and book is made up.

The reader. Twenty books read last year, so the baseline is (10 x 1 + 10 x 5) / 20 = 3:

* ten Fantasy novels rated 1, five of them also Adventure, those five tagged Dark;
* ten History books rated 5, three of them also Adventure.

So Fantasy is 0 liked and 10 rated low of 10, History 10 and 0 of 10, Adventure 3 and 5 of 8.
"Chosen One" is on every fantasy novel and "Sworn Brotherhood" on every history. On every one of
the twenty sit a trope that is only proposed and a link without a justification: neither counts.
A second reader finished the same books and rated them the other way round; a third read three.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from uuid import UUID

import pytest
from sqlalchemy import event, select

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
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile import reads
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.tag_seed import tag
from test.integration.test_genre_search_db import TARGET, Catalog, _angle, catalog  # noqa: F401 - a fixture

pytestmark = pytest.mark.db_integration

OPPOSITE_ID = UUID("00000000-0000-4000-8000-0000000000e5")
THIN_ID = UUID("00000000-0000-4000-8000-0000000000e6")
LAST_YEAR = date.today() - timedelta(days=300)

FANTASY = {"name": "Fantasy", "books": 10, "liked": 0, "rated_low": 10}
HISTORY = {"name": "History", "books": 10, "liked": 10, "rated_low": 0}
ADVENTURE = {"name": "Adventure", "books": 8, "liked": 3, "rated_low": 5}
CHOSEN_ONE = {"name": "Chosen One", "books": 10, "liked": 0, "rated_low": 10}
BROTHERHOOD = {"name": "Sworn Brotherhood", "books": 10, "liked": 10, "rated_low": 0}
DARK = {"name": "Dark", "books": 5, "liked": 0, "rated_low": 5}


def _reversed(entry: dict) -> dict:
    return {**entry, "liked": entry["rated_low"], "rated_low": entry["liked"]}


@pytest.fixture
def library(catalog: Catalog) -> Iterator[Catalog]:  # noqa: F811
    """The three readers, and three books none of them has read, which the search finds."""
    far = _angle(0.9)
    for name in ("Chosen One", "Sworn Brotherhood", "Polluted"):
        catalog.trope(name, far)
    catalog.trope("Proposed Thing", far, status=TROPE_PROPOSED)
    # Of the twenty nearest tropes only this one is on a book, so the search finds those books alone.
    catalog.trope("Near", _angle(0.005))
    catalog.fill_the_nearest(19)

    dark: list[UUID] = []
    with catalog.manager.get_session() as session:
        session.add_all(
            [
                User(id=OPPOSITE_ID, email="opposite@example.invalid"),
                User(id=THIN_ID, email="thin@example.invalid"),
            ]
        )
        author = Author(name="Ondine Marlowe-Fisk")
        session.add(author)
        session.flush()
        trope_ids = dict(session.execute(select(Trope.name, Trope.id)).all())
        for n in range(20):
            fantasy = n < 10
            genres = ["Fantasy" if fantasy else "History", *(["Adventure"] if n < 5 or n >= 17 else [])]
            work = Work(title=f"Shelf {n}", genres=genres)
            session.add(work)
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            edition = Edition(work_id=work.id, format="ebook")
            session.add(edition)
            session.flush()
            for trope, why in (
                ("Chosen One" if fantasy else "Sworn Brotherhood", "evidence"),
                ("Proposed Thing", "evidence"),
                ("Polluted", None),
            ):
                session.add(WorkTrope(work_id=work.id, trope_id=trope_ids[trope], justification=why))
            finished = LAST_YEAR - timedelta(days=n)
            for reader, rating in ((DEFAULT_USER_ID, 1 if fantasy else 5), (OPPOSITE_ID, 5 if fantasy else 1)):
                session.add(
                    ReadingHistory(edition_id=edition.id, user_id=reader, date_completed=finished, user_rating=rating)
                )
            if n < 3:
                session.add(
                    ReadingHistory(edition_id=edition.id, user_id=THIN_ID, date_completed=finished, user_rating=1)
                )
            if n < 5:
                dark.append(work.id)
    for work_id in dark:
        tag(catalog.manager, Entity.WORK, work_id, {"tone": ["Dark"]})

    catalog.work(
        "A Fantasy",
        [("Near", 1.0), ("Chosen One", 0.9), ("Proposed Thing", 0.8)],
        genres=["Fantasy", "Young Adult"],
        style={"tone": ["Dark"], "pacing": ["Brisk"]},
    )
    catalog.work("A Sea History", [("Near", 0.99), ("Sworn Brotherhood", 0.9)], genres=["History", "Adventure"])
    catalog.work("Not Described Yet", [("Near", 0.98)])
    with catalog.manager.get_session() as session:
        session.add(WorkTrope(work_id=catalog.ids["A Fantasy"], trope_id=trope_ids["Polluted"], justification=None))
    yield catalog


def _candidates(reader: UUID) -> dict[str, dict]:
    with as_user(reader):
        found = server.get_recommendation_candidates_with_reader_record([TARGET])
    return {candidate["title"]: candidate["reader_record"] for candidate in found["candidates"]}


def test_each_reader_gets_their_own_record_of_the_same_books(library: Catalog) -> None:
    assert _candidates(DEFAULT_USER_ID) == {
        "A Fantasy": {
            "basis": "ratings",
            "genres": {"rated_low": [FANTASY]},
            "tropes": {"rated_low": [CHOSEN_ONE]},
            "styles": {"rated_low": [DARK]},
        },
        "A Sea History": {
            "basis": "ratings",
            "genres": {"rated_low": [ADVENTURE], "liked": [HISTORY]},
            "tropes": {"liked": [BROTHERHOOD]},
        },
        "Not Described Yet": {"basis": "ratings"},
    }
    assert _candidates(OPPOSITE_ID) == {
        "A Fantasy": {
            "basis": "ratings",
            "genres": {"liked": [_reversed(FANTASY)]},
            "tropes": {"liked": [_reversed(CHOSEN_ONE)]},
            "styles": {"liked": [_reversed(DARK)]},
        },
        "A Sea History": {
            "basis": "ratings",
            "genres": {"rated_low": [_reversed(HISTORY)], "liked": [_reversed(ADVENTURE)]},
            "tropes": {"rated_low": [_reversed(BROTHERHOOD)]},
        },
        "Not Described Yet": {"basis": "ratings"},
    }
    # Three books, all rated 1: too little to hold against any book.
    assert _candidates(THIN_ID) == dict.fromkeys(("A Fantasy", "A Sea History", "Not Described Yet"), {"basis": "thin"})


def test_the_details_of_a_book_carry_the_record_its_candidate_has(library: Catalog) -> None:
    records = _candidates(DEFAULT_USER_ID)
    for title, record in records.items():
        work_id = str(library.ids[title])
        with as_user(DEFAULT_USER_ID):
            details = server.get_work_details_with_reader_record(work_id)
            assert details == {**server.get_work_details(work_id), "reader_record": record}
    with as_user(DEFAULT_USER_ID):
        assert server.get_work_details_with_reader_record(str(OPPOSITE_ID)) == {}


def test_the_readers_books_are_read_with_the_same_statements_for_one_book_and_for_ten(
    library: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[UUID] = []
    real = reads.load_inputs
    monkeypatch.setattr(
        reads, "load_inputs", lambda session, user, **given: loaded.append(user) or real(session, user, **given)
    )
    sent: list[str] = []

    def keep(_connection: object, _cursor: object, statement: str, *_rest: object) -> None:
        sent.append(statement)

    with library.manager.get_session() as session:
        read = [str(i) for i in session.scalars(select(Work.id).where(Work.title.like("Shelf%")).limit(9))]
    ten = [str(library.ids["A Fantasy"]), *read]
    event.listen(library.manager.engine, "before_cursor_execute", keep)
    try:
        with as_user(DEFAULT_USER_ID):
            one = server.read_reader_records(ten[:1])
            for_one, sent[:] = list(sent), []
            all_ten = server.read_reader_records(ten)
    finally:
        event.remove(library.manager.engine, "before_cursor_execute", keep)

    assert loaded == [DEFAULT_USER_ID] * 2
    assert len(for_one) == len(sent) and any("reading_history" in statement for statement in sent)
    assert list(all_ten) == ten and all_ten[ten[0]] == one[ten[0]]
    assert not [s for s in [*for_one, *sent] if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


def test_a_search_with_genres_carries_the_record_too_and_writes_nothing(library: Catalog) -> None:
    def rows() -> dict[str, int]:
        with library.manager.get_session() as session:
            models = (Work, Edition, ReadingHistory, Trope, WorkTrope)
            return {model.__tablename__: session.query(model).count() for model in models}

    before = rows()
    with as_user(DEFAULT_USER_ID):
        found = server.get_recommendation_candidates_with_reader_record([TARGET], target_genres=["History"])
    by_title = {candidate["title"]: candidate for candidate in found["candidates"]}
    # The reader's own ten History books were finished last year, so none is offered.
    assert set(by_title) == {"A Fantasy", "A Sea History", "Not Described Yet"}
    assert by_title["A Sea History"]["in_wanted_genres"] is True
    assert by_title["A Sea History"]["reader_record"]["genres"] == {"rated_low": [ADVENTURE], "liked": [HISTORY]}
    assert rows() == before
