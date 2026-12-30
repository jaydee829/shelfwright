"""The catalog searched for each idea, on a real Postgres (GH #347, ADR-122). CI only.

The decisions are tested over a made-up library in `test/unit/test_ideas_search.py`, whose Python answers the
statements. Here Postgres does: the names, the distances, the holds, the history and the places in a series.
Every vector lies in one plane and is named by its angle, so a test can put two story elements at an exact
distance. Books, series and readers are invented.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from google import genai
from google.genai import types
from sqlalchemy import event, select

from agentic_librarian.agents import gemini_helper
from agentic_librarian.core import usage
from agentic_librarian.core.turn_context import as_turn
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    TROPE_PROPOSED,
    TROPE_REJECTED,
    Author,
    Conversation,
    Edition,
    ReadingHistory,
    Series,
    Suggestions,
    ToRead,
    Trope,
    Usage,
    User,
    Work,
    WorkContributor,
    WorkSeries,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.ideas import analyst, names
from agentic_librarian.ideas.analyst import IdeasRequest
from agentic_librarian.ideas.search import CatalogAnswer, IdeaResult, check_find, search_for_ideas
from agentic_librarian.mcp import server
from test.unit.ideas_harness import brainstorm, idea, titles

pytestmark = pytest.mark.db_integration

ME = DEFAULT_USER_ID
FRIEND = UUID("00000000-0000-4000-8000-0000000000f1")
TODAY = date(2026, 12, 28)
HEIST, CREW, MASK, WAR, FAMILY = "The Heist / Long Con", "Assembling the Crew", "The Masquerade", "War", "Found Family"
WANTED = idea(HEIST, CREW, MASK, kind="narrative history")


def _at(angle: float) -> list[float]:
    return [math.cos(angle), math.sin(angle)] + [0.0] * 1534


class Catalog:
    """Builds the made-up catalog one row at a time."""

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self.ids: dict[str, UUID] = {}
        with manager.get_session() as session:
            session.add(User(id=FRIEND, email="friend@example.test"))
            for angle, name in enumerate((HEIST, CREW, MASK, WAR, FAMILY)):
                session.add(Trope(name=name, embedding=_at(angle * 0.7)))

    def trope(self, name: str, angle: float | None, **columns: object) -> None:
        with self.manager.get_session() as session:
            session.add(Trope(name=name, embedding=None if angle is None else _at(angle), **columns))

    def book(
        self,
        title: str,
        tropes: Sequence[str] = (),
        *,
        unjustified: Sequence[str] = (),
        genres: Sequence[str] | None = None,
        moods: Sequence[str] | None = None,
        year: int | None = 2015,
        author: str = "Ada Vane",
        read: Sequence[tuple[UUID, date, int | None]] = (),
        series: tuple[str, int] | None = None,
    ) -> UUID:
        """A work with its author, story elements, one edition, reads by (reader, date, rating) and series."""
        with self.manager.get_session() as session:
            work = Work(
                title=title, genres=genres, moods=moods, original_publication_year=year, description="About it."
            )
            by = session.scalars(select(Author).where(Author.name == author)).one_or_none() or Author(name=author)
            session.add_all([work, by])
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=by.id, role="Author"))
            for name in (*tropes, *unjustified):
                trope_id = session.scalars(select(Trope.id).where(Trope.name == name)).one()
                why = None if name in unjustified else "It is one."
                session.add(WorkTrope(work_id=work.id, trope_id=trope_id, relevance_score=0.9, justification=why))
            edition = Edition(work_id=work.id, format="ebook")
            session.add(edition)
            session.flush()
            for reader, finished, rating in read:
                session.add(
                    ReadingHistory(edition_id=edition.id, user_id=reader, date_completed=finished, user_rating=rating)
                )
            if series:
                row = session.scalars(select(Series).where(Series.name == series[0])).one_or_none()
                if row is None:
                    row = Series(name=series[0], match_key=series[0].lower())
                    session.add(row)
                    session.flush()
                session.add(
                    WorkSeries(work_id=work.id, series_id=row.id, position=Decimal(series[1]), source="hardcover")
                )
            self.ids[title] = work.id
            return work.id

    def pitched(self, title: str, *, status: str = "Suggested", days_ago: int = 3) -> None:
        with self.manager.get_session() as session:
            when = datetime.now(UTC) - timedelta(days=days_ago)
            session.add(Suggestions(work_id=self.ids[title], user_id=ME, status=status, suggested_at=when))

    def on_list(self, title: str, reader: UUID = ME) -> None:
        with self.manager.get_session() as session:
            session.add(ToRead(work_id=self.ids[title], user_id=reader, source="reader", state="saved"))

    @contextmanager
    def statements(self) -> Iterator[list[str]]:
        """The statements issued inside the block."""
        seen: list[str] = []

        def record(_connection, _cursor, statement, *_rest) -> None:
            seen.append(statement)

        event.listen(self.manager.engine, "before_cursor_execute", record)
        try:
            yield seen
        finally:
            event.remove(self.manager.engine, "before_cursor_execute", record)

    def rows(self) -> dict[str, list[str]]:
        """Every row of every table a search could touch."""
        models = (Suggestions, ToRead, ReadingHistory, Series, WorkSeries, Work, WorkTrope, Edition, Usage)
        with self.manager.get_session() as session:
            return {
                model.__tablename__: sorted(repr(tuple(row)) for row in session.execute(select(model.__table__)))
                for model in models
            }


@pytest.fixture
def catalog(db_url, monkeypatch) -> Iterator[Catalog]:
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(server, "db_manager", manager)
    monkeypatch.setattr(usage, "db_manager", manager)
    monkeypatch.setattr(names, "WARM_WAIT_SECONDS", 60.0)  # a slow CI machine is not what is tested here
    names._CACHE.reset()
    yield Catalog(manager)
    names._CACHE.reset()
    manager.engine.dispose()


def _search(catalog: Catalog, *ideas, reader: UUID = ME, **options) -> CatalogAnswer:
    found_names = names.for_turn()
    with catalog.manager.get_session() as session:
        return search_for_ideas(
            session,
            user_id=reader,
            brainstorm=brainstorm(*(ideas or (WANTED,)), **options),
            names=found_names,
            today=TODAY,
        )


def _first(catalog: Catalog, **options) -> IdeaResult:
    return _search(catalog, **options).ideas[0]


def _fill(catalog: Catalog, books: int = 20) -> None:
    """Enough other books that no name under test is on a fifth of the catalog."""
    for n in range(books):
        catalog.book(f"Filler {n}", author=f"Filler {n}")


# --- the names ----------------------------------------------------------------------------------------------------------


def test_the_names_are_the_catalogs_own(catalog) -> None:
    catalog.trope("Waiting", 1.0, status=TROPE_PROPOSED)
    catalog.trope("Turned Down", 1.0, status=TROPE_REJECTED)
    catalog.book("Vault", [HEIST, CREW], unjustified=[MASK], genres=["Thriller", "Thriller", "Crime"], moods=["Dark"])
    catalog.book("Gilt", [HEIST], genres=["Thriller"], moods=None)

    with catalog.statements() as seen:
        found = names.for_turn()

    assert set(found.tropes) == {HEIST, CREW, MASK, WAR, FAMILY}
    assert found.trope_books == {HEIST: 2, CREW: 1}  # an unjustified link is no evidence
    assert (dict(found.genres), dict(found.moods), found.books) == ({"Thriller": 2, "Crime": 1}, {"Dark": 1}, 2)
    assert found.listed == tuple(sorted((HEIST, CREW, MASK, WAR, FAMILY)))
    assert len([statement for statement in seen if statement.lstrip().startswith("SELECT")]) == 4


# --- the search -----------------------------------------------------------------------------------------------------------


def test_a_search_answers_every_idea_in_one_pass_and_writes_nothing(catalog) -> None:
    _fill(catalog)
    catalog.book("Vault", [HEIST, CREW])
    catalog.book("All Three", [HEIST, CREW, MASK])
    catalog.book("Siege", [WAR, MASK])
    before = catalog.rows()
    names.for_turn()

    with catalog.statements() as seen:
        answer = _search(catalog, WANTED, idea(WAR, MASK, "unheard of", reach="stretch"))

    first, second, third = answer.ideas
    assert titles(first.good) == ["All Three", "Vault"] and first.met
    assert [(book.shares, book.authors, book.description) for book in first.good] == [
        ((HEIST, CREW, MASK), ("Ada Vane",), "About it."),
        ((HEIST, CREW), ("Ada Vane",), "About it."),
    ]
    assert set(first.good[0].tropes) == {HEIST, CREW, MASK}  # for the pick's because_tropes
    assert titles(second.good) == ["Siege"] and not second.met and second.unknown_tropes == ("unheard of",)
    assert third.good == () and third.nearest == ()
    assert len(seen) == 11 and all(statement.lstrip().startswith(("SELECT", "WITH")) for statement in seen)
    assert catalog.rows() == before


def test_a_story_element_asked_for_costs_one_statement_more(catalog) -> None:
    _fill(catalog)
    catalog.book("Vault", [HEIST, CREW])
    catalog.book("Ball", [CREW, MASK])
    catalog.book("Siege", [HEIST, CREW, WAR])
    names.for_turn()

    with catalog.statements() as seen:
        result = _first(catalog, asked_for=["with a heist in it"], avoid=["war books"])

    assert titles(result.good) == ["Vault"]
    assert [(book.title, book.not_known) for book in result.nearest] == [("Ball", ("with a heist in it",))]
    assert result.left_out == {"to_avoid": 1}
    assert len(seen) == 12


def test_equal_matches_are_ordered_by_how_near_their_other_elements_come(catalog) -> None:
    """MASK is at angle 1.4. "Disguise" is beside it and "Farce" is not."""
    _fill(catalog)
    catalog.trope("Disguise", 1.45)
    catalog.trope("Farce", 3.0)
    catalog.trope("Unmeasured", None)
    catalog.book("A Far One", [HEIST, CREW, "Farce"])
    catalog.book("B Near One", [HEIST, CREW, "Disguise"])
    catalog.book("C Unmeasured One", [HEIST, "Unmeasured"], genres=["History"])

    result = _first(catalog)

    assert titles(result.good) == ["B Near One", "A Far One", "C Unmeasured One"]


def test_a_link_nobody_justified_and_an_element_nobody_approved_are_not_seen(catalog) -> None:
    _fill(catalog)
    catalog.trope("Waiting", 0.0, status=TROPE_PROPOSED)
    catalog.book("Stray", [HEIST], unjustified=[CREW])
    catalog.book("Early", [HEIST, "Waiting"])

    result = _search(catalog, idea(HEIST, CREW, "Waiting")).ideas[0]

    assert result.good == () and sorted(titles(result.nearest)) == ["Early", "Stray"]
    assert {book.shares for book in result.nearest} == {(HEIST,)}
    assert result.unknown_tropes == ("Waiting",)


def test_an_element_on_a_fifth_of_the_books_reaches_none(catalog) -> None:
    for n in range(4):
        catalog.book(f"Home {n}", [FAMILY], author=f"Author {n}")
    catalog.book("Vault", [FAMILY, HEIST])
    _fill(catalog, 5)

    result = _search(catalog, idea(FAMILY, HEIST, MASK)).ideas[0]

    assert result.good == () and [(book.title, book.shares) for book in result.nearest] == [("Vault", (HEIST,))]


def test_the_kind_of_book_is_read_from_its_genres(catalog) -> None:
    _fill(catalog)
    catalog.book("True Gold", [HEIST], genres=["History"])
    catalog.book("Fool's Gold", [HEIST, CREW], genres=["History", "Fantasy"])

    result = _first(catalog)

    assert titles(result.good) == ["True Gold"] and result.left_out == {"another_kind": 1}


# --- the reader's side ------------------------------------------------------------------------------------------------------


def test_every_hold_of_the_chat_applies_to_this_reader_alone(catalog) -> None:
    _fill(catalog, 40)
    for title in ("Free", "Listed", "Refused", "Pitched", "Pitched Long Ago", "The Friend's"):
        catalog.book(title, [HEIST, CREW], author=f"{title} Author")
    catalog.on_list("Listed")
    catalog.on_list("The Friend's", FRIEND)
    catalog.pitched("Refused", status="Dismissed", days_ago=900)
    catalog.pitched("Pitched")
    catalog.pitched("Pitched Long Ago", days_ago=400)

    result = _first(catalog)

    assert sorted(titles(result.good)) == ["Free", "Pitched Long Ago", "The Friend's"]
    assert result.left_out == {"held_back": 3}


def test_what_was_read_is_new_never_and_offered_again_after_five_years(catalog) -> None:
    _fill(catalog)
    long_ago, lately = date(2019, 5, 1), date(2025, 5, 1)
    catalog.book("Old Friend", [HEIST, CREW], read=[(ME, date(2012, 1, 1), 3), (ME, long_ago, 5)])
    catalog.book("Old Bore", [HEIST, CREW], read=[(ME, long_ago, 1)])
    catalog.book("Lately", [HEIST, CREW], read=[(ME, lately, 5)])
    catalog.book("A Friend Read It", [HEIST, CREW], read=[(FRIEND, lately, 5)])

    mine, theirs = _first(catalog), _search(catalog, WANTED, reader=FRIEND).ideas[0]

    assert titles(mine.good) == ["A Friend Read It"] and not mine.met
    (again,) = mine.re_reads
    assert (again.title, again.re_read, again.last_read, again.rating) == ("Old Friend", True, long_ago, 5)
    assert mine.left_out == {"already_read": 2}
    assert sorted(titles(theirs.good)) == ["Lately", "Old Bore", "Old Friend"] and theirs.re_reads == ()


def test_a_book_read_as_another_copy_is_not_new(catalog) -> None:
    """One book stored twice, its author spelled in two ways."""
    _fill(catalog)
    catalog.book("Twin", [HEIST, CREW], author="James S. A. Corey")
    catalog.book("Twin", author="James S.A. Corey", read=[(ME, date(2025, 1, 1), None)])
    catalog.book("Namesake", [HEIST, CREW], author="Ada Vane")
    catalog.book("Namesake", author="Somebody Else", read=[(ME, date(2025, 1, 1), None)])

    result = _first(catalog)

    assert titles(result.good) == ["Namesake"] and result.left_out == {"already_read": 1}


def test_a_copy_that_shares_nothing_with_the_idea_leaves_the_book_out_for_its_reader_alone(catalog) -> None:
    """An imported copy has no story elements, and its title carries the series' label."""
    _fill(catalog)
    long_ago = date(2010, 1, 1)
    for title in ("Read", "Refused", "Listed", "Namesake"):
        catalog.book(title, [HEIST, CREW], author=f"{title} Author")
    catalog.book("Read (Vaults, #1)", author="Read Author", read=[(ME, long_ago, 5), (FRIEND, long_ago, 5)])
    catalog.book("Refused (Vaults, #2)", author="Refused Author")
    catalog.pitched("Refused (Vaults, #2)", status="Dismissed", days_ago=900)
    catalog.book("Listed: A Novel", author="Listed Author")
    catalog.on_list("Listed: A Novel")
    catalog.book("Namesake (Vaults, #3)", author="Somebody Else", read=[(ME, long_ago, 5)])

    mine, theirs = _first(catalog), _search(catalog, WANTED, reader=FRIEND).ideas[0]

    assert titles(mine.good) == ["Namesake"] and mine.left_out == {"already_read": 1, "held_back": 2}
    assert sorted(titles(theirs.good)) == ["Listed", "Namesake", "Refused"] and theirs.re_reads == ()


def test_one_book_stored_twice_is_one_match(catalog) -> None:
    """Told by the authors that Postgres gathers with the facts, as the catalog holds them: spelled in two ways."""
    _fill(catalog)
    catalog.book("Fourth Vault", [HEIST, CREW], author="James S. A. Corey")
    catalog.book("Fourth Vault (The Vaults, #1)", [HEIST, CREW, MASK], author="James S.A. Corey")
    catalog.book("Fourth Vault: A Novel", [HEIST, CREW], author="Somebody Else")
    with catalog.manager.get_session() as session:
        nobody = Work(title="Fourth Vault", genres=None, moods=None)
        session.add(nobody)
        session.flush()
        heist = session.scalars(select(Trope.id).where(Trope.name.in_((HEIST, CREW)))).all()
        session.add_all(WorkTrope(work_id=nobody.id, trope_id=trope, justification="It is one.") for trope in heist)

    result = _first(catalog)

    assert [(book.title, book.authors) for book in result.good] == [
        ("Fourth Vault (The Vaults, #1)", ("James S.A. Corey",)),
        *sorted([("Fourth Vault: A Novel", ("Somebody Else",)), ("Fourth Vault", ())], key=lambda b: _id_of(result, b)),
    ]
    assert result.good_count == 3 and result.nearest == ()


def _id_of(result: IdeaResult, book: tuple[str, tuple[str, ...]]) -> str:
    """Equal matches are ordered by their id, which the database gave them."""
    return next(str(found.work_id) for found in result.good if (found.title, found.authors) == book)


def test_a_later_volume_gives_way_to_the_readers_next_one(catalog) -> None:
    _fill(catalog)
    catalog.book("Coast One", [WAR], series=("Coast", 1), read=[(ME, date(2026, 1, 1), 5)])
    catalog.book("Coast Two", [HEIST, CREW], series=("Coast", 2))
    catalog.book("Coast Three", [HEIST, CREW, MASK], series=("Coast", 3))
    catalog.book("Case One", [HEIST], series=("Cases", 1))
    catalog.book("Case Nine", [HEIST, CREW], series=("Cases", 9))

    mine, theirs = _first(catalog), _search(catalog, WANTED, reader=FRIEND).ideas[0]

    assert titles(mine.good) == ["Coast Two"] and mine.left_out == {"later_volume": 2}
    assert [(book.title, book.stands_in_for) for book in mine.nearest] == [("Case One", "Case Nine")]
    assert theirs.good == () and theirs.left_out == {"later_volume": 3}


def test_the_next_volume_of_one_bare_title_is_no_copy_of_the_first(catalog) -> None:
    """GH #378: volume 1 is stored bare and linked (ADR-129), volume 2 keeps its label because the short title is taken.
    A true second copy is still one book. One statement more, for the links of the bare titles, and only then."""
    _fill(catalog)
    catalog.book("Hollow Tide", [HEIST, CREW], series=("Marrow Coast", 1), read=[(ME, date(2026, 1, 1), 5)])
    catalog.book("Hollow Tide (Marrow Coast, #2)", [HEIST, CREW], series=("Marrow Coast", 2))
    catalog.book("Old Vault", [HEIST], series=("Vaults", 1), read=[(ME, date(2026, 1, 1), 5)])
    catalog.book("Old Vault (Vaults, #1)", [HEIST, CREW])
    names.for_turn()

    with catalog.statements() as seen:
        result = _first(catalog)

    assert titles(result.good) == ["Hollow Tide (Marrow Coast, #2)"]
    assert result.re_reads == () and result.nearest == ()
    assert len(seen) == 12 and all(statement.lstrip().startswith(("SELECT", "WITH")) for statement in seen)


# --- a book the web found ------------------------------------------------------------------------------------------------------


def _check(catalog: Catalog, title: str, **asked) -> object:
    found_names = names.for_turn()
    with catalog.manager.get_session() as session:
        return check_find(
            session,
            user_id=ME,
            work_id=catalog.ids[title],
            idea=WANTED,
            brainstorm=brainstorm(WANTED, **asked),
            names=found_names,
            today=TODAY,
        )


def test_a_book_the_web_found_is_held_against_the_readers_side_and_the_request(catalog) -> None:
    _fill(catalog)
    catalog.book("New", genres=["Thriller"], year=2026)
    catalog.book("Known", [HEIST, WAR], unjustified=[CREW], genres=["History"])
    catalog.book("Read", read=[(ME, date(2001, 1, 1), 5)])
    catalog.book("Refused")
    catalog.pitched("Refused", status="Dismissed", days_ago=900)
    catalog.book("Two", series=("Coast", 2))
    names.for_turn()

    with catalog.statements() as seen:
        new = _check(catalog, "New")
    known = _check(catalog, "Known")

    assert (new.title, new.authors, new.shares, new.year, new.place) == ("New", ("Ada Vane",), (), 2026, None)
    assert len(seen) == 9 and all(statement.lstrip().startswith("SELECT") for statement in seen)
    assert (known.shares, known.of_kind) == ((HEIST,), True)  # the unjustified link is no evidence
    assert _check(catalog, "Known", avoid=["war books"]) == "to_avoid"
    assert _check(catalog, "Known", asked_for=["a novel"]) == "not_as_asked"
    assert [_check(catalog, title) for title in ("Read", "Refused", "Two")] == [
        "already_read",
        "held_back",
        "later_volume",
    ]


def test_a_removed_story_element_of_a_found_book_never_refuses_it(catalog) -> None:
    """GH #377: a trope the owner removed keeps its links, unread; its name must not get a book refused."""
    _fill(catalog)
    catalog.trope("Gore", 2.0, status=TROPE_REJECTED)
    catalog.trope("Carnage", 2.5)
    catalog.book("Grim", ["Gore"], genres=["Thriller"])
    catalog.book("Grimmer", ["Carnage"], genres=["Thriller"])
    names.for_turn()

    assert _check(catalog, "Grimmer", avoid=["carnage"]) == "to_avoid"
    grim = _check(catalog, "Grim", avoid=["gore"])
    assert grim != "to_avoid" and grim.shares == ()


# --- the Analyst's call ------------------------------------------------------------------------------------------------------------


def test_the_analysts_call_is_one_usage_row_of_the_reader_and_the_conversation(catalog, monkeypatch) -> None:
    catalog.book("Vault", [HEIST, CREW])
    conversation = uuid4()
    with catalog.manager.get_session() as session:
        session.add(Conversation(id=conversation, user_id=FRIEND))

    def google(request: httpx.Request) -> httpx.Response:
        assert HEIST in json.loads(request.content)["systemInstruction"]["parts"][0]["text"]
        text = brainstorm(WANTED).model_dump_json()
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 8200, "candidatesTokenCount": 300},
                "modelVersion": "gemini-3.5-flash-lite",
            },
        )

    client = genai.Client(
        api_key="not-a-key",
        http_options=types.HttpOptions(httpx_client=httpx.Client(transport=httpx.MockTransport(google))),
    )
    monkeypatch.setattr(gemini_helper, "_client", lambda: client)

    with as_user(FRIEND), as_turn(conversation, uuid4(), reader_message="Next?", today=TODAY):
        answer = analyst.think_up_ideas(IdeasRequest(message="Next?"), names.for_turn())

    assert answer.data is not None and answer.data.ideas[0] == WANTED
    with catalog.manager.get_session() as session:
        rows = session.execute(
            select(Usage.user_id, Usage.conversation_id, Usage.model, Usage.input_tokens, Usage.output_tokens)
        ).all()
    assert [tuple(row) for row in rows] == [(FRIEND, conversation, "gemini-3.5-flash-lite", 8200, 300)]
