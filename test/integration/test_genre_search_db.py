"""The genre search on a real Postgres (GH #334): the pre-query, the scores and the exclusions.

The unit tests read the compiled SQL and check the Python around it on rows worked out in Python
(`test_genre_search_sql.py`, `test_genre_search.py`). Here Postgres works them out.

Every vector lies in one plane and is named by its angle, so a test can put a trope at an exact
cosine distance from the search's target and at another from an exclusion. Every book is made up.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select

from agentic_librarian.agents import genre_list
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import (
    TROPE_PROPOSED,
    Author,
    Edition,
    ReadingHistory,
    ToRead,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.genre_match import genre_key
from agentic_librarian.etl.tag_cleaning import clean_genres
from agentic_librarian.mcp import server
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.tag_seed import tag
from test.unit.search_harness import pin_today

pytestmark = pytest.mark.db_integration

DIMENSIONS = 1536
TARGET = "the target"
AVOIDED = "gore"
TODAY = date(2026, 12, 28)
YESTERDAY = TODAY - timedelta(days=1)
LONG_AGO = TODAY - timedelta(days=4000)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_today(monkeypatch, TODAY)


def _angle(distance: float) -> float:
    """The angle between two vectors at this cosine distance."""
    return math.acos(1.0 - distance)


def _at(angle: float) -> list[float]:
    return [math.cos(angle), math.sin(angle)] + [0.0] * (DIMENSIONS - 2)


class Catalog:
    """Builds the made-up catalog one work at a time."""

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self.vectors: dict[str, list[float]] = {TARGET: _at(0.0)}
        self.ids: dict[str, UUID] = {}

    def trope(self, name: str, angle: float, **columns: object) -> str:
        """A trope at ``angle`` from the target."""
        with self.manager.get_session() as session:
            session.add(Trope(name=name, embedding=_at(angle), **columns))
        return name

    def fill_the_nearest(self, count: int, distance: float = 0.01) -> None:
        """``count`` tropes on no work, all nearer the target than anything a test looks at."""
        for n in range(count):
            self.trope(f"Filler {n}", _angle(distance + n * 0.0001))

    def work(
        self,
        title: str,
        links: Sequence[tuple[str, float]] = (),
        *,
        genres: Sequence[str] | None = None,
        style: dict[str, list[str]] | None = None,
        finished: date | None = None,
        reader: UUID = DEFAULT_USER_ID,
        on_list: bool = False,
    ) -> UUID:
        """A work with its trope links ``(name, relevance)``, genres, style tags, and the date
        ``reader`` finished it."""
        with self.manager.get_session() as session:
            author = Author(name=f"{title} Author")
            work = Work(title=title, genres=None if genres is None else list(genres))
            session.add_all([author, work])
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            for name, relevance in links:
                trope_id = session.execute(select(Trope.id).where(Trope.name == name)).scalar_one()
                session.add(WorkTrope(work_id=work.id, trope_id=trope_id, relevance_score=relevance, justification="j"))
            if finished is not None:
                edition = Edition(work_id=work.id, format="ebook")
                session.add(edition)
                session.flush()
                session.add(ReadingHistory(edition_id=edition.id, user_id=reader, date_completed=finished))
            if on_list:
                session.add(ToRead(work_id=work.id, user_id=DEFAULT_USER_ID, source="reader", state="saved"))
            self.ids[title] = work.id
        if style is not None:
            tag(self.manager, Entity.WORK, self.ids[title], style)
        return self.ids[title]


@pytest.fixture
def catalog(db_url, monkeypatch) -> Catalog:
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    manager = DatabaseManager(db_url)
    built = Catalog(manager)
    monkeypatch.setattr(server, "db_manager", manager)
    monkeypatch.setattr(server, "get_cached_embedding", lambda _model, text: built.vectors[text])
    monkeypatch.setattr(server.TropeManager, "_get_embedding", lambda _self, text: built.vectors[text])
    # Every style a test asks for is an exact tag, so the vocabulary's own embeddings are not needed.
    monkeypatch.setattr(server, "_warm_tag_embeddings", lambda: None)
    yield built
    manager.engine.dispose()


def _titles(genres: list[str] | None = None, **arguments: object) -> list[str]:
    arguments.setdefault("target_tropes", [TARGET])
    return [row["title"] for row in server.search_catalog(**arguments, target_genres=genres).rows]


# --- the fold and the pre-query -----------------------------------------------------------------------


SPELLINGS = [
    "History",
    "Fantasy Romance",
    "Fantasyromance",
    "Biography & Autobiography",
    "LGBTQ+",
    "Science-Fiction",
    "Ciencia Ficción",
    "Café Crime",
    "ÉPOPÉE",
    "Straße",
    "ПРИКЛЮЧЕНИЯ",
    "歴史",
    "80s & 90s",
    "  spaced   out ",
    "&!?",
]


def test_the_sql_fold_and_the_python_fold_agree(catalog: Catalog) -> None:
    catalog.work("Every Spelling", genres=SPELLINGS)
    stored = func.unnest(Work.genres).column_valued("stored", joins_implicitly=True)
    with catalog.manager.get_session() as session:
        folded = dict(session.execute(select(stored, server._genre_key_sql(stored)).select_from(Work)).all())
    assert folded == {spelling: genre_key(spelling) for spelling in SPELLINGS}
    assert folded["歴史"] == folded["ПРИКЛЮЧЕНИЯ"] == ""


def test_the_pre_query_finds_every_spelling_and_a_genre_that_is_on_no_closed_list(catalog: Catalog) -> None:
    one = catalog.work("One", genres=["Fantasy Romance", "Fantasyromance", "War"])
    two = catalog.work("Two", genres=["Fantasyromance"])
    rare = catalog.work("Rare", genres=["Boston Mass"])
    catalog.work("Other", genres=["Fantasy"])
    catalog.work("Bare")
    catalog.work("Unreadable", genres=["歴史"])
    with catalog.manager.get_session() as session:
        rows = session.execute(server._genre_carriers_select(["fantasyromance", "bostonmass", "nowhere"])).all()
    assert {tuple(row) for row in rows} == {(one, "fantasyromance"), (two, "fantasyromance"), (rare, "bostonmass")}


# --- "move only" ----------------------------------------------------------------------------------------


def _scores(catalog: Catalog, wanted: set[UUID], near: Sequence[str]) -> tuple[dict, dict]:
    with catalog.manager.get_session() as session:
        near_ids = list(session.execute(select(Trope.id).where(Trope.name.in_(near))).scalars())
        plain = session.execute(server._trope_rank_select(_at(0.0), near_ids, 1000)).all()
        lifted = session.execute(server._genre_trope_rank_select(_at(0.0), near_ids, wanted, 1000)).all()
    return dict(plain), {wid: (score, raw) for wid, score, raw in lifted}


def test_a_work_outside_the_genre_keeps_its_exact_score_and_a_wanted_one_its_raw_score(catalog: Catalog) -> None:
    rng = random.Random(334)
    names = [catalog.trope(f"T{n}", _angle(rng.uniform(0.05, 0.9))) for n in range(12)]
    near = names[:5]
    links: dict[str, list[tuple[str, float]]] = {}
    for n in range(40):
        title = f"Book {n}"
        links[title] = [(t, rng.choice([0.2, 0.55, 1.0])) for t in rng.sample(names, rng.randint(1, 4))]
        catalog.work(title, links[title])
    wanted_titles = {f"Book {n}" for n in range(0, 40, 3)}
    wanted = {catalog.ids[t] for t in wanted_titles}

    plain, lifted = _scores(catalog, wanted, near)

    outside = {t for t in links if t not in wanted_titles}
    # Bit for bit: a genre changes nothing for a book that has none of it.
    assert {w: lifted[w] for w in lifted if w not in wanted} == {
        w: (score, score) for w, score in plain.items() if w not in wanted
    }
    assert {catalog.ids[t] for t in outside} & plain.keys() == {catalog.ids[t] for t in outside} & lifted.keys()
    for title in wanted_titles:
        work = catalog.ids[title]
        assert work in lifted, "a wanted work is reached by any of its tropes"
        score, raw = lifted[work]
        reached = work in plain
        assert reached == any(t in near for t, _ in links[title])
        if reached:
            assert raw == plain[work]
        assert score <= raw * server.GENRE_FACTOR + 1e-12
        if len(links[title]) == 1:
            assert score == pytest.approx(raw * server.GENRE_FACTOR, abs=1e-12)


def test_only_approved_embedded_tropes_reach_a_wanted_work(catalog: Catalog) -> None:
    catalog.trope("Proposed", _angle(0.1), status=TROPE_PROPOSED)
    catalog.trope("Read", _angle(0.2))
    with catalog.manager.get_session() as session:
        session.add(Trope(name="Not Embedded", embedding=None))
    catalog.work("Proposed Only", [("Proposed", 1.0)], genres=["History"])
    catalog.work("No Vector", [("Not Embedded", 1.0)], genres=["History"])
    catalog.work("Readable", [("Read", 1.0)], genres=["History"])
    assert _titles(["History"]) == ["Readable"]


def test_a_wanted_book_outside_the_nearest_tropes_enters_the_pool_and_a_better_book_stays_ahead(
    catalog: Catalog,
) -> None:
    catalog.fill_the_nearest(18)
    catalog.trope("Close", _angle(0.05))
    catalog.trope("Near", _angle(0.15))
    catalog.trope("Outside", _angle(0.20))
    catalog.work("Fits Best", [("Close", 1.0)], genres=["Fantasy"])
    catalog.work("Fits", [("Near", 0.8)], genres=["Fantasy"])
    catalog.work("History Outside", [("Outside", 1.0)], genres=["History"])
    catalog.work("Fantasy Outside", [("Outside", 1.0)], genres=["Fantasy"])

    assert _titles() == ["Fits Best", "Fits"]
    # 0.20 x 0.8 = 0.16, between 0.05 and 0.15 x 1.2 = 0.18.
    assert _titles(["history"]) == ["Fits Best", "History Outside", "Fits"]
    assert _titles(["Cryptozoology"]) == ["Fits Best", "Fits"]


# --- a stated exclusion ------------------------------------------------------------------------------------


def _avoid(catalog: Catalog, angle: float) -> dict:
    """An exclusion at ``angle``; the arguments that state it."""
    catalog.vectors[AVOIDED] = _at(angle)
    return {"exclude_tropes": [AVOIDED]}


def test_a_pulled_in_book_that_carries_the_excluded_trope_is_dropped(catalog: Catalog) -> None:
    catalog.fill_the_nearest(20)
    catalog.trope("Outside", _angle(0.30))
    catalog.trope("Also Outside", -_angle(0.30))
    catalog.work("Carries It", [("Outside", 1.0)], genres=["History"])
    catalog.work("Does Not", [("Also Outside", 1.0)], genres=["History"])
    assert sorted(_titles(["History"])) == ["Carries It", "Does Not"]
    assert _titles(["History"], **_avoid(catalog, _angle(0.30))) == ["Does Not"]


def test_a_better_link_outside_the_nearest_does_not_save_a_book(catalog: Catalog) -> None:
    """0.10 at relevance 0.2 is 0.18 today; a trope outside the 20 is at 0.15; the exclusion is
    0.16 from that trope."""
    catalog.fill_the_nearest(19)
    catalog.trope("Weak Link", -_angle(0.10))
    catalog.trope("Outside", _angle(0.15))
    catalog.work("Hard Case", [("Weak Link", 0.2), ("Outside", 1.0)], genres=["History"])
    stated = _avoid(catalog, _angle(0.15) + _angle(0.16))

    assert _titles() == _titles(["History"]) == ["Hard Case"]
    assert _titles(**stated) == []
    assert _titles(["History"], **stated) == []


# Two of five styles met is a distance of 0.60.
FIVE_STYLES = ["Dry", "Fast-Paced", "Slow-Burn", "Slow-Burn", "Slow-Burn"]


def test_the_trope_arm_the_genre_opened_does_not_save_a_style_candidate(catalog: Catalog) -> None:
    catalog.fill_the_nearest(20)
    catalog.trope("Outside", _angle(0.30))
    met = {"humor_style": ["Dry"], "pacing": ["Fast-Paced"]}
    catalog.work("Style Only Today", [("Outside", 1.0)], genres=["History"], style=met)
    catalog.work("No Score Today", [("Outside", 1.0)], genres=["History"])
    stated = _avoid(catalog, _angle(0.30) + _angle(0.33))

    assert _titles(target_styles=FIVE_STYLES) == ["Style Only Today"]
    assert _titles(target_styles=FIVE_STYLES, **stated) == []
    # The accepted oddity: the book with no score today is judged on its best link, and kept.
    assert _titles(["History"], target_styles=FIVE_STYLES, **stated) == ["No Score Today"]


def test_the_places_recent_reads_leave_in_the_style_cut_do_not_save_a_trope_candidate(catalog: Catalog) -> None:
    """limit 1 makes each cut 3, and three recent reads fill today's style cut."""
    catalog.trope("Far", _angle(0.80))
    both = {"humor_style": ["Dry"], "pacing": ["Fast-Paced"]}
    for n in range(3):
        catalog.work(f"Recent {n}", style=both, finished=YESTERDAY)
    catalog.work("Trope Only Today", [("Far", 1.0)], genres=["War"], style={"humor_style": ["Dry"]})
    catalog.work("Any History", genres=["History"])
    arguments = {"target_styles": ["Dry", "Fast-Paced"], "limit": 1}

    assert _titles(["History"], **arguments) == ["Trope Only Today"]
    assert _titles(["History"], **arguments, **_avoid(catalog, _angle(0.80) - _angle(0.75))) == []


def _thirty_five_and_twenty_five(catalog: Catalog) -> None:
    """35 books of the genre, which fill the lifted pool of 30, and 25 others a little nearer the target."""
    catalog.trope("Of The Genre", _angle(0.22))
    catalog.trope("Of The Others", -_angle(0.20))
    for n in range(35):
        catalog.work(f"History {n}", [("Of The Genre", 1.0)], genres=["History"])
    for n in range(25):
        catalog.work(f"Other {n}", [("Of The Others", 1.0)], genres=["Fantasy"])


def test_others_fill_the_places_when_every_wanted_book_is_dropped(catalog: Catalog) -> None:
    _thirty_five_and_twenty_five(catalog)
    stated = _avoid(catalog, _angle(0.22))

    assert all(title.startswith("History") for title in _titles(["History"]))
    found = _titles(["History"], **stated)
    assert len(found) == len(set(found)) == 10 and all(title.startswith("Other") for title in found)
    assert set(_titles(**stated)) == set(found)


def test_wanted_books_near_the_exclusion_keep_their_places_beside_books_clear_of_it(catalog: Catalog) -> None:
    _thirty_five_and_twenty_five(catalog)
    # 0.30 from the genre's trope: farther than its 0.22 to the target, and still a near miss.
    found = _titles(["History"], **_avoid(catalog, _angle(0.22) + _angle(0.30)))
    assert len(found) == 10 and all(title.startswith("History") for title in found)


def test_on_a_generated_catalog_what_today_drops_for_an_exclusion_is_absent_with_genres(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(20261226)
    names = [catalog.trope(f"T{n}", rng.choice([-1, 1]) * _angle(rng.uniform(0.05, 0.7))) for n in range(30)]
    for n in range(45):
        catalog.work(
            f"Book {n}",
            [(t, rng.choice([0.2, 0.6, 1.0])) for t in rng.sample(names, rng.randint(1, 4))],
            genres=["History"] if rng.random() < 0.4 else ["Fantasy"],
            style=rng.choice([None, {"humor_style": ["Dry"]}, {"humor_style": ["Dry"], "pacing": ["Fast-Paced"]}]),
            finished=rng.choice([None, None, YESTERDAY, LONG_AGO]),
        )
    with catalog.manager.get_session() as session:
        finished = select(Edition.work_id).join(ReadingHistory).where(ReadingHistory.date_completed == YESTERDAY)
        recent = set(session.execute(finished).scalars())
    judged = _spy(monkeypatch)
    dropped = 0
    for limit in (1, 3, 8):
        for angle in (-0.9, -0.5, 0.3, 0.6, 1.1):
            arguments = {"target_styles": ["Dry", "Fast-Paced"], "limit": limit, **_avoid(catalog, angle)}
            judged.clear()
            _titles(**arguments)
            found = {catalog.ids[title] for title in _titles(["History"], **arguments)}
            # The second pass, where there is one, is over the books that make up the wanted share.
            today, *passes = judged
            assert len(passes) in (1, 2)
            for genres in passes:
                assert not today.dropped & set(genres.kept), (limit, angle)
                shared = today.scores.keys() & genres.scores.keys()
                assert {w: genres.scores[w] for w in shared} == {w: today.scores[w] for w in shared}
            survivors = set(today.kept) - recent
            assert len(found) >= min(limit, len(survivors)), (limit, angle)
            assert not found & (today.dropped | recent), (limit, angle)
            dropped += len(today.dropped)
    assert dropped > 50


class _Judged:
    def __init__(self, scores: dict, kept: list) -> None:
        self.scores, self.kept, self.dropped = scores, kept, set(scores) - set(kept)


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[_Judged]:
    calls: list[_Judged] = []
    real: Callable = server._apply_exclusions

    def recorded(scores: dict, near: dict, *rest: object) -> list:
        kept = real(scores, near, *rest)
        calls.append(_Judged(dict(scores), kept))
        return kept

    monkeypatch.setattr(server, "_apply_exclusions", recorded)
    return calls


# --- at least half of the list from the wanted genres (ADR-114) -------------------------------------------

DRY = {"humor_style": ["Dry"]}
DRY_AND_FAST = {"humor_style": ["Dry"], "pacing": ["Fast-Paced"]}
BOTH_STYLES = {"target_styles": ["Dry", "Fast-Paced"]}


def _as_built(monkeypatch: pytest.MonkeyPatch, genres: list[str], **arguments: object) -> list[str]:
    """The list before the share is seen to: the one ADR-112 describes."""
    with monkeypatch.context() as patch:
        patch.setattr(server, "WANTED_SHARE", 0.0)
        return _titles(genres, **arguments)


def _full_matches(catalog: Catalog, count: int, links: Sequence[tuple[str, float]] = ()) -> set[str]:
    """``count`` books outside the genre that carry both styles: distance 0."""
    titles = {f"Full Match {n}" for n in range(count)}
    for title in titles:
        catalog.work(title, links, genres=["Fantasy"], style=DRY_AND_FAST)
    return titles


def test_wanted_books_behind_a_pool_of_full_style_matches_get_half_of_the_list(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """limit 4 makes the pool 12, and 14 books are at distance 0, which no factor can beat."""
    full = _full_matches(catalog, 14)
    history = {f"History {n}" for n in range(3)}
    for title in history:
        catalog.work(title, genres=["History"], style=DRY)
    arguments = {"target_tropes": [], **BOTH_STYLES, "limit": 4}

    as_built = _as_built(monkeypatch, ["History"], **arguments)
    assert len(as_built) == 4 and set(as_built) <= full
    rows = server.search_catalog(**arguments, target_genres=["History"]).rows

    assert [row["title"] for row in rows[:2]] == as_built[:2]
    assert len({row["title"] for row in rows[2:]} & history) == 2
    assert [row["in_wanted_genres"] for row in rows] == [False, False, True, True]
    # The search without genres is not touched.
    assert _titles(**arguments) == as_built


def test_the_trope_arm_alone_reads_past_its_pool(catalog: Catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    catalog.fill_the_nearest(18)
    catalog.trope("Close", _angle(0.05))
    for n in range(8):
        catalog.work(f"Fits {n}", [("Close", 1.0)], genres=["Fantasy"])
    for title, distance in (("Far", 0.70), ("Nearer", 0.50), ("Near", 0.30)):
        catalog.trope(f"Trope Of {title}", _angle(distance))
        catalog.work(title, [(f"Trope Of {title}", 1.0)], genres=["History"])

    as_built = _as_built(monkeypatch, ["History"], limit=2)
    assert all(title.startswith("Fits") for title in as_built)
    assert _titles(["History"], limit=2) == [as_built[0], "Near"]
    assert _titles(["History"], limit=3)[1:] == ["Near", "Nearer"]
    # Room for all: nobody gives up a place.
    assert len(_titles(["History"], limit=20)) == 11


def test_with_both_arms_each_wanted_book_is_ranked_on_its_better_score(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog.trope("Close", _angle(0.05))
    catalog.trope("Middling", _angle(0.40))
    catalog.trope("Distant", _angle(0.80))
    _full_matches(catalog, 14, [("Close", 1.0)])
    catalog.work("By Both", [("Middling", 1.0)], genres=["History"], style=DRY)  # 0.40 and 0.50
    catalog.work("By Style", [("Distant", 1.0)], genres=["History"], style=DRY)  # 0.80 and 0.50
    catalog.work("By Trope", [("Distant", 1.0)], genres=["History"])  # 0.80
    arguments = {**BOTH_STYLES, "limit": 4}

    as_built = _as_built(monkeypatch, ["History"], **arguments)
    assert all(title.startswith("Full Match") for title in as_built)
    assert _titles(["History"], **arguments) == [*as_built[:2], "By Both", "By Style"]
    assert _titles(["History"], **{**arguments, "limit": 6})[3:] == ["By Both", "By Style", "By Trope"]


def test_an_exclusion_is_measured_on_the_books_brought_in(catalog: Catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three wanted books past the pool, in the order of their scores; the full matches are clear
    of both exclusions below."""
    catalog.trope("Close", -_angle(0.10))
    catalog.trope("Excluded", _angle(0.20))
    catalog.trope("Next To It", _angle(0.21))
    catalog.trope("Opposite", -_angle(0.25))
    full = _full_matches(catalog, 14, [("Close", 1.0)])
    catalog.work("Carries It", [("Excluded", 1.0)], genres=["History"])
    catalog.work("Close To It", [("Next To It", 1.0)], genres=["History"])
    catalog.work("Clear Of It", [("Opposite", 1.0)], genres=["History"])
    arguments = {**BOTH_STYLES, "limit": 4}

    without = _titles(["History"], **arguments)
    assert set(without[:2]) <= full and without[2:] == ["Carries It", "Close To It"]

    # At a distance of nothing and next to nothing, both are nearer to it than to the target.
    found = _titles(["History"], **arguments, **_avoid(catalog, _angle(0.20)))
    assert set(found[:3]) <= full and found[3:] == ["Clear Of It"]

    # 0.30 from the second and 0.31 from the first: kept as near misses, and no book clear of the
    # exclusion gives its place to either.
    judged = _spy(monkeypatch)
    found = _titles(["History"], **arguments, **_avoid(catalog, _angle(0.21) + _angle(0.30)))
    assert set(found[:3]) <= full and found[3:] == ["Clear Of It"]
    assert judged[-1].kept[-2:] == [catalog.ids["Carries It"], catalog.ids["Close To It"]]


def test_a_book_dropped_without_genres_is_not_brought_in_on_its_style_score(catalog: Catalog) -> None:
    """limit 1 makes each cut 3, which three full matches fill. The book is a trope candidate at
    0.80, dropped by an exclusion at 0.75; its style score of 0.50 is seen only past the cut."""
    catalog.trope("Far", _angle(0.80))
    full = _full_matches(catalog, 3)
    catalog.work("Dropped", [("Far", 1.0)], genres=["History"], style=DRY)
    arguments = {**BOTH_STYLES, "limit": 1}
    stated = _avoid(catalog, _angle(0.80) - _angle(0.75))

    assert _titles(["History"], **arguments) == ["Dropped"]
    (kept,) = _titles(["History"], **arguments, **stated)
    assert kept in full


def test_recent_reads_and_books_on_the_list_are_not_brought_in(catalog: Catalog) -> None:
    catalog.trope("Close", _angle(0.05))
    catalog.trope("Shared", _angle(0.30))
    full = _full_matches(catalog, 14, [("Close", 1.0)])
    linked = [("Shared", 1.0)]
    catalog.work("Read Yesterday", linked, genres=["History"], style=DRY, finished=YESTERDAY)
    catalog.work("On The List", linked, genres=["History"], style=DRY, on_list=True)
    catalog.work("Read Long Ago", linked, genres=["History"], style=DRY, finished=LONG_AGO)
    for arguments in ({}, BOTH_STYLES, {"target_tropes": [], **BOTH_STYLES}):
        found = _titles(["History"], **arguments, limit=4)
        assert set(found[:3]) <= full and found[3:] == ["Read Long Ago"], arguments


def test_on_a_generated_catalog_only_a_list_short_of_wanted_books_changes(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(114)
    names = [catalog.trope(f"T{n}", rng.choice([-1, 1]) * _angle(rng.uniform(0.05, 0.9))) for n in range(30)]
    for n in range(45):
        rare = rng.random() < 0.25
        catalog.work(
            f"Book {n}",
            [(t, rng.choice([0.2, 0.6, 1.0])) for t in rng.sample(names, rng.randint(1, 3))],
            genres=["History"] if rare else ["Fantasy"],
            style=rng.choice([None, DRY, DRY] if rare else [DRY, DRY_AND_FAST, DRY_AND_FAST]),
            finished=rng.choice([None, None, None, YESTERDAY]),
        )
    changed = 0
    for limit in (1, 2, 3, 6):
        for stated in ({}, _avoid(catalog, 0.5), _avoid(catalog, -0.9)):
            arguments = {**BOTH_STYLES, "limit": limit, **stated}
            as_built = _marked_titles(monkeypatch, 0.0, arguments)
            rows = _marked_titles(monkeypatch, server.WANTED_SHARE, arguments)
            before, after = [title for title, _ in as_built], [title for title, _ in rows]
            held, now = sum(wanted for _, wanted in as_built), sum(wanted for _, wanted in rows)
            if held >= math.ceil(limit / 2):
                assert after == before, (limit, stated)
                continue
            assert held <= now <= math.ceil(limit / 2), (limit, stated)
            assert len(before) <= len(after) == len(set(after)) <= limit, (limit, stated)
            # What is new is wanted, what left was not, and what stayed kept its order.
            assert all(wanted for title, wanted in rows if title not in before), (limit, stated)
            assert not any(wanted for title, wanted in as_built if title not in after), (limit, stated)
            assert [t for t in after if t in before] == [t for t in before if t in after], (limit, stated)
            changed += after != before
    assert changed >= 3


def _marked_titles(monkeypatch: pytest.MonkeyPatch, share: float, arguments: dict) -> list[tuple[str, bool]]:
    with monkeypatch.context() as patch:
        patch.setattr(server, "WANTED_SHARE", share)
        rows = server.search_catalog([TARGET], **arguments, target_genres=["History"]).rows
    return [(row["title"], row["in_wanted_genres"]) for row in rows]


# --- what is held back, and the tools ------------------------------------------------------------------


def test_held_back_and_recently_read_books_never_appear(catalog: Catalog) -> None:
    catalog.trope("Shared", _angle(0.1))
    dry = {"humor_style": ["Dry"]}
    catalog.work("Fresh", [("Shared", 1.0)], genres=["History"], style=dry)
    catalog.work("Read Long Ago", [("Shared", 1.0)], genres=["History"], style=dry, finished=LONG_AGO)
    catalog.work("Read Yesterday", [("Shared", 1.0)], genres=["History"], style=dry, finished=YESTERDAY)
    catalog.work("On The List", [("Shared", 1.0)], genres=["History"], style=dry, on_list=True)

    allowed = {"Fresh", "Read Long Ago"}
    assert set(_titles(["History"])) == allowed
    assert set(_titles(["History"], target_styles=["Dry"])) == allowed
    assert set(_titles(["History"], target_tropes=[], target_styles=["Dry"])) == allowed
    assert _titles(["History"], target_tropes=[]) == []
    # Without genres the search still leaves recent reads to its caller, as before.
    assert set(_titles()) == allowed | {"Read Yesterday"}


def test_another_readers_recent_read_is_not_held_back(catalog: Catalog) -> None:
    other = UUID("00000000-0000-4000-8000-0000000000f2")
    with catalog.manager.get_session() as session:
        session.add(User(id=other, email="other-reader@example.invalid"))
    catalog.trope("Shared", _angle(0.1))
    catalog.work("Read By Them", [("Shared", 1.0)], genres=["History"], finished=YESTERDAY, reader=other)
    catalog.work("Read By Me", [("Shared", 1.0)], genres=["History"], finished=YESTERDAY)
    assert _titles(["History"]) == ["Read By Them"]
    with as_user(other):
        assert _titles(["History"]) == ["Read By Me"]


def test_a_second_read_of_a_book_counts_from_the_latest(catalog: Catalog) -> None:
    catalog.trope("Shared", _angle(0.1))
    work = catalog.work("Read Twice", [("Shared", 1.0)], genres=["History"], finished=LONG_AGO)
    assert _titles(["History"]) == ["Read Twice"]
    with catalog.manager.get_session() as session:
        edition = Edition(work_id=work, format="audiobook")
        session.add(edition)
        session.flush()
        session.add(ReadingHistory(edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=YESTERDAY))
    assert _titles(["History"]) == []


def test_the_candidates_tool_marks_wanted_books_and_names_unknown_genres(catalog: Catalog) -> None:
    catalog.trope("Shared", _angle(0.1))
    catalog.work("A Novel", [("Shared", 1.0)], genres=["Fantasy"])
    catalog.work("A History", [("Shared", 1.0)], genres=["History"], finished=LONG_AGO)

    found = server.get_recommendation_candidates_with_genres([TARGET], target_genres=["History", "Cryptozoology"])

    assert {c["title"]: (c["in_wanted_genres"], c["read_status"]) for c in found["candidates"]} == {
        "A Novel": (False, "new"),
        "A History": (True, "reread"),
    }
    assert found["unknown_genres"] == ["Cryptozoology"]
    plain = server.get_recommendation_candidates([TARGET])
    assert "unknown_genres" not in plain and all("in_wanted_genres" not in c for c in plain["candidates"])
    assert server.get_recommendation_candidates_with_genres([TARGET]) == plain


def test_a_genre_is_found_under_the_tag_the_cleaner_stored(catalog: Catalog) -> None:
    catalog.trope("Shared", _angle(0.1))
    catalog.work("A Novel", [("Shared", 1.0)], genres=clean_genres(["historical fiction"]))
    catalog.work("For Teenagers", [("Shared", 1.0)], genres=clean_genres(["young adult fiction"]))
    catalog.work("Any Fiction", [("Shared", 1.0)], genres=clean_genres(["fiction"]))

    def wanted(*genres: str) -> set[str]:
        found = server.search_catalog([TARGET], target_genres=list(genres))
        assert found.unknown_genres == []
        return {row["title"] for row in found.rows if row["in_wanted_genres"]}

    assert wanted("Historical Fiction") == {"A Novel"}
    assert wanted("Young Adult Fiction") == {"For Teenagers"}
    assert wanted("Fiction, Historical") == {"A Novel"}
    assert wanted("Fiction", "Historical") == {"A Novel", "Any Fiction"}


def test_the_genre_list_is_read_from_the_catalog(catalog: Catalog) -> None:
    for n in range(5):
        catalog.work(f"Book {n}", genres=["Fantasyromance" if n < 2 else "Fantasy Romance", "Fiction"])
    catalog.work("Rare", genres=["Boston Mass"])
    catalog.work("Bare")
    assert genre_list.load_from_database() == ("Fantasy Romance",)
