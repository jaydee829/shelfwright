"""A catalog search that names genres (GH #334): what moves, what is held back, what is dropped.

The search runs for real against `search_harness`'s made-up catalog; only the rows Postgres
would score are supplied. `test_genre_search_db.py` runs the same rules on Postgres in CI.
"""

from __future__ import annotations

import logging
import random
from datetime import date, timedelta
from uuid import UUID

import pytest

from agentic_librarian.core.user_context import as_user
from agentic_librarian.mcp import server
from test.unit.search_harness import READER, FakeCatalog, LinkedCatalog, install, pin_today, work_id

TODAY = date(2026, 12, 28)
YESTERDAY = TODAY - timedelta(days=1)
LONG_AGO = TODAY - timedelta(days=4000)
A, B, C, D, E, F = (work_id(n) for n in range(1, 7))


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_today(monkeypatch, TODAY)


def _search(**arguments: object) -> server.CatalogSearch:
    arguments.setdefault("target_tropes", ["sworn brotherhood"])
    with as_user(READER):
        return server.search_catalog(**arguments)


def _ids(search: server.CatalogSearch) -> list[UUID]:
    return [UUID(row["id"]) for row in search.rows]


# --- naming genres ------------------------------------------------------------------------------------


def test_a_wanted_book_moves_up_and_no_book_is_left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = LinkedCatalog(
        carries=[(C, "history")],
        links={A: [(1, 1.0)], B: [(2, 1.0)], C: [(3, 1.0)]},
        to_target={1: 0.10, 2: 0.22, 3: 0.25},
    )
    install(monkeypatch, catalog)

    without, with_genres = _search(), _search(target_genres=["History"])

    assert _ids(without) == [A, B, C]
    # 0.25 x 0.8 = 0.20: past the book at 0.22, not past the one at 0.10.
    assert _ids(with_genres) == [A, C, B]
    assert [row["in_wanted_genres"] for row in with_genres.rows] == [False, True, False]
    assert all("in_wanted_genres" not in row for row in without.rows)
    assert with_genres.unknown_genres == without.unknown_genres == []
    # Only the mark is new on a row.
    assert set(with_genres.rows[0]) - set(without.rows[0]) == {"in_wanted_genres"}


def test_a_wanted_book_outside_the_nearest_tropes_is_pulled_in(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = LinkedCatalog(
        carries=[(D, "history")],
        links={A: [(1, 1.0)], D: [(4, 1.0)], E: [(4, 1.0)]},
        to_target={1: 0.10, 2: 0.2, 3: 0.2, 4: 0.30},
    )
    install(monkeypatch, catalog)

    assert _ids(_search()) == [A]
    # E sits on the same trope and is not wanted: still not a candidate.
    assert _ids(_search(target_genres=["History"])) == [A, D]


@pytest.mark.parametrize("genres", [["Cryptozoology"], ["歴史"], ["", None], "", None])
def test_with_no_genre_known_the_search_is_the_one_without_genres(
    monkeypatch: pytest.MonkeyPatch, genres: object
) -> None:
    catalog = FakeCatalog(
        trope_scores=[(A, 0.2), (B, 0.3)],
        carries=[(B, "history")],
        last_read=[(A, YESTERDAY)],
        style=[(C, 1, "evidence")],
        distances={"gore": [(B, 0.1)]},
    )
    harness = install(monkeypatch, catalog)
    arguments = {"target_styles": ["Dry"], "exclude_tropes": ["gore"]}

    plain = _search(**arguments)
    before = list(harness.statements)
    harness.statements.clear()
    asked = _search(target_genres=genres, **arguments)

    # At most the pre-query is added; every other statement is the same to the byte.
    assert [s for s in harness.statements if "unnest" not in s.sql] == before
    assert len(harness.statements) - len(before) == (1 if genres == ["Cryptozoology"] else 0)
    assert asked.rows == plain.rows


def test_unknown_genres_are_named_as_they_were_asked_for_and_logged_as_a_count(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    install(monkeypatch, FakeCatalog(trope_scores=[(A, 0.2)], genre_scores=[(A, 0.2, 0.2)], carries=[(B, "history")]))
    caplog.set_level(logging.INFO, logger=server.__name__)

    found = _search(target_genres=["history", "Cryptozoology", "歴史"])

    assert found.unknown_genres == ["Cryptozoology", "歴史"]
    (line,) = [r.getMessage() for r in caplog.records if "genre" in r.getMessage()]
    assert "2 of 3" in line and "Cryptozoology" not in line


def _one_book_each(monkeypatch: pytest.MonkeyPatch, **carried: str) -> None:
    """Books A, B, C, ... on one trope, each carrying the genre key given for its letter."""
    books = {"a": A, "b": B, "c": C, "d": D}
    catalog = LinkedCatalog(
        carries=[(books[letter], key) for letter, key in carried.items()],
        links={book: [(1, 1.0)] for book in books.values()},
        to_target={1: 0.2},
    )
    install(monkeypatch, catalog)


def _wanted(found: server.CatalogSearch) -> set[UUID]:
    return {UUID(row["id"]) for row in found.rows if row.get("in_wanted_genres")}


@pytest.mark.parametrize(
    ("genres", "wanted", "unknown"),
    [
        (["Historical Fiction"], {A}, []),
        (["Young Adult Fiction"], {B}, []),
        (["Young Adult"], {B}, []),
        (["Fiction"], {C}, []),
        (["Sci-Fi/Fantasy"], {D}, ["Fantasy"]),
        # The Fiction in it is not looked for, and not called a genre no book carries.
        (["Fiction, Historical"], {A}, []),
        (["Fiction, Cryptids"], set(), ["Cryptids"]),
        (["Fiction without romance"], set(), ["Fiction without romance"]),
        ([["Historical"], "Cryptids"], {A}, ["Cryptids"]),
    ],
)
def test_a_genre_is_found_under_what_the_maps_store_for_it(
    monkeypatch: pytest.MonkeyPatch, genres: list, wanted: set, unknown: list[str]
) -> None:
    _one_book_each(monkeypatch, a="historical", b="youngadult", c="fiction", d="sciencefiction")
    found = _search(target_genres=genres)
    assert (_wanted(found), found.unknown_genres) == (wanted, unknown)


def test_genres_are_read_before_the_session_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    """However long the argument, no connection waits for it."""
    harness = install(monkeypatch, FakeCatalog(carries=[(A, "history")]))
    open_while_reading: list[int] = []
    real = server.asked_genres
    monkeypatch.setattr(
        server, "asked_genres", lambda value: open_while_reading.append(harness.open_sessions) or real(value)
    )
    _search(target_genres=["History"])
    assert open_while_reading == [0]


def test_genres_alone_do_not_search_and_unknown_ones_are_still_named(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch, FakeCatalog(genre_scores=[(A, 0.2, 0.2)], carries=[(A, "history")]))
    found = _search(target_tropes=[], target_genres=["History", "Cryptozoology"])
    assert found.rows == [] and found.unknown_genres == ["Cryptozoology"]


def test_a_limit_of_zero_asks_the_database_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    harness = install(monkeypatch, FakeCatalog(carries=[(A, "history")]))
    assert _search(target_genres=["History"], limit=0) == server.CatalogSearch(rows=[], unknown_genres=[])
    assert harness.statements == []


def test_no_text_is_embedded_while_a_session_is_open_beyond_what_was_warmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The house rule: no session is open during a model call. Every text is embedded before the
    session opens, and a genre is never embedded, so what runs inside is a cache hit."""
    harness = install(monkeypatch, FakeCatalog(genre_scores=[(A, 0.2, 0.2)], carries=[(A, "history")]))
    warmed: list[str] = []
    asked_inside: list[str] = []
    monkeypatch.setattr(server, "get_cached_embedding", lambda _m, text: warmed.append(text) or harness.embed("", text))
    monkeypatch.setattr(
        server.TropeManager, "_get_embedding", lambda _s, text: asked_inside.append(text) or harness.embed("", text)
    )

    _search(target_styles=["Dry"], exclude_tropes=["gore"], target_genres=["History"])

    assert harness.embedded_with_sessions_open[: len(warmed)] == [0] * len(warmed)
    assert set(asked_inside) <= set(warmed)
    assert "History" not in warmed


# --- what is held back --------------------------------------------------------------------------------


def _finished(days: int) -> date:
    return TODAY - timedelta(days=days)


def test_books_read_too_recently_are_held_back_from_both_arms_by_the_one_reread_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2.0 years of 365.25 days: 730 days is not yet more than 2, 731 is.
    recent, eligible = _finished(730), _finished(731)
    assert [server.reread_eligibility(day)[0] for day in (recent, eligible)] == [False, True]
    catalog = LinkedCatalog(
        carries=[(A, "history")],
        links={A: [(1, 1.0)], B: [(1, 1.0)], C: [(1, 1.0)]},
        to_target={1: 0.10},
        style=[(D, 1, "evidence"), (E, 1, "evidence")],
        last_read=[(A, recent), (B, eligible), (D, recent), (E, eligible)],
        on_list=[C],
    )
    install(monkeypatch, catalog)

    assert _ids(_search(target_styles=["Dry"], target_genres=["History"])) == [E, B]
    # Styles and genres with no tropes: the style arm alone holds them back too.
    assert _ids(_search(target_tropes=[], target_styles=["Dry"], target_genres=["History"])) == [E]
    # Without genres nothing new is held back.
    assert _ids(_search(target_styles=["Dry"])) == [D, E, A, B]


def test_a_recent_read_takes_no_place_in_the_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pool is limit x 3. Three recent reads ahead of the others would fill it."""
    links = {work_id(n): [(1, 1.0)] for n in range(1, 4)} | {D: [(2, 1.0)]}
    install(
        monkeypatch,
        LinkedCatalog(
            carries=[(D, "history")],
            links=links,
            to_target={1: 0.10, 2: 0.30},
            last_read=[(work_id(n), YESTERDAY) for n in range(1, 4)],
        ),
    )
    assert _ids(_search(limit=1, target_genres=["History"])) == [D]


# --- order ------------------------------------------------------------------------------------------


def test_a_tie_goes_to_the_wanted_book_after_the_final_sort_too(monkeypatch: pytest.MonkeyPatch) -> None:
    # Two books at distance 0 in different arms: 0 times the factor is still 0.
    catalog = LinkedCatalog(
        carries=[(E, "history")],
        links={A: [(1, 1.0)]},
        to_target={1: 0.0},
        style=[(E, 1, "evidence")],
    )
    install(monkeypatch, catalog)
    assert _ids(_search(target_styles=["Dry"])) == [A, E]
    assert _ids(_search(target_styles=["Dry"], target_genres=["History"])) == [E, A]


def test_exclusions_are_judged_on_one_score_and_the_order_on_another() -> None:
    judged = {"a": 0.30, "b": 0.20, "c": 0.40, "d": 0.32}
    order = {"a": 0.24, "b": 0.20, "c": 0.24, "d": 0.10}
    near = {"b": 0.20, "d": 0.33}
    # b is dropped on its judged score; d is near an exclusion and goes last, although first by
    # order; a and c tie by order and the wanted one is first.
    assert server._apply_exclusions(judged, near, order, wanted={"c"}) == ["c", "a", "d"]
    assert server._apply_exclusions(judged, near, order) == ["a", "c", "d"]


@pytest.mark.parametrize("genres", [None, ["History"]], ids=["no genres", "genres"])
@pytest.mark.parametrize("avoided", [["gore", "war"], ["war", "gore"]], ids=" then ".join)
def test_every_stated_exclusion_counts_whichever_is_named_first(
    monkeypatch: pytest.MonkeyPatch, avoided: list[str], genres: list[str] | None
) -> None:
    """A carries what one exclusion names, B what the other does, C is near one, D clear of both."""
    catalog = LinkedCatalog(
        carries=[(D, "history")],
        links={A: [(1, 1.0)], B: [(2, 1.0)], C: [(3, 1.0)], D: [(4, 1.0)]},
        to_target={1: 0.10, 2: 0.11, 3: 0.12, 4: 0.20},
        to_exclusion={"gore": {1: 0.0, 2: 0.9, 3: 0.9, 4: 0.9}, "war": {1: 0.9, 2: 0.0, 3: 0.3, 4: 0.9}},
        near_count=4,
    )
    install(monkeypatch, catalog)

    assert _ids(_search(target_genres=genres)) == [A, B, C, D]
    assert _ids(_search(target_genres=genres, exclude_tropes=avoided)) == [D, C]


# --- a book today's search drops for a stated exclusion stays dropped ------------------------------------


def test_a_book_judged_on_its_link_among_the_nearest_not_on_a_better_one_outside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The design's hard case: 0.10 at relevance 0.2 is 0.18 today; another trope outside the
    nearest is at 0.15; the exclusion is at 0.16."""
    catalog = LinkedCatalog(
        carries=[(A, "history"), (B, "history")],
        links={A: [(1, 0.2), (4, 1.0)], B: [(2, 1.0)]},
        to_target={1: 0.10, 2: 0.12, 3: 0.13, 4: 0.15},
        to_exclusion={"gore": {1: 0.9, 2: 0.9, 3: 0.9, 4: 0.16}},
    )
    install(monkeypatch, catalog)
    assert _ids(_search()) == [B, A]
    assert _ids(_search(exclude_tropes=["gore"])) == [B]
    assert _ids(_search(exclude_tropes=["gore"], target_genres=["History"])) == [B]


# Two of five styles met is a distance of 0.60.
FIVE_STYLES = ["Dry", "Fast-Paced", "Wry", "Wry", "Wry"]


def test_a_style_candidate_of_today_is_not_saved_by_the_trope_arm_the_genre_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Style only today, at 0.60, and dropped by an exclusion at 0.33. The genre pulls it into
    the trope arm at 0.30, which alone would have kept it."""
    links = {A: [(1, 1.0)], D: [(4, 1.0)], E: [(4, 1.0)]}
    catalog = LinkedCatalog(
        carries=[(D, "history"), (E, "history")],
        links=links,
        to_target={1: 0.10, 2: 0.2, 3: 0.2, 4: 0.30},
        style=[(D, 1, "evidence"), (D, 2, "evidence")],
        to_exclusion={"gore": {1: 0.9, 2: 0.9, 3: 0.9, 4: 0.33}},
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": FIVE_STYLES, "exclude_tropes": ["gore"]}

    assert _ids(_search(target_styles=FIVE_STYLES)) == [A, D]
    assert _ids(_search(**arguments)) == [A]
    # E is the accepted oddity: the same trope, no style, so no score today. It is judged on its
    # best link, 0.30, and kept last as a near miss.
    assert _ids(_search(**arguments, target_genres=["History"])) == [A, E]


def test_a_trope_candidate_of_today_is_not_saved_by_the_style_cut_the_factor_opened(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """limit 1 makes each cut 3. F is fourth in the style arm today (0.70, tied with C), so it is
    judged on its trope score, 0.80. The factor lifts it over C, which would bring in the 0.70."""
    catalog = LinkedCatalog(
        carries=[(F, "history")],
        links={F: [(1, 1.0)]},
        to_target={1: 0.80},
        style=[(A, 1, "evidence"), (B, 1, "evidence"), (C, 1, "memory"), (F, 1, "memory")],
        to_exclusion={"gore": {1: 0.75}},
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": ["Dry", "Fast-Paced"], "limit": 1, "exclude_tropes": ["gore"]}

    judged = _spy(monkeypatch)
    _search(**arguments)
    assert judged[-1].scores[F] == pytest.approx(0.80) and F not in judged[-1].kept
    _search(**arguments, target_genres=["History"])
    # It did make the style cut (its order is the lifted style score) and is still dropped.
    assert judged[-1].order[F] == pytest.approx(0.56)
    assert judged[-1].scores[F] == pytest.approx(0.80) and F not in judged[-1].kept


def test_a_trope_candidate_of_today_is_not_saved_by_the_places_recent_reads_leave(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three recent reads fill today's style cut (limit 1, so 3). Held back, they let F in with a
    style score of 0.5, better than the trope score it is judged on today."""
    recent = [A, B, C]
    catalog = LinkedCatalog(
        carries=[(E, "history")],
        links={F: [(1, 1.0)]},
        to_target={1: 0.80},
        style=[(w, n, "evidence") for w in recent for n in (1, 2)] + [(F, 1, "evidence")],
        last_read=[(w, YESTERDAY) for w in recent],
        to_exclusion={"gore": {1: 0.75}},
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": ["Dry", "Fast-Paced"], "limit": 1, "exclude_tropes": ["gore"]}

    judged = _spy(monkeypatch)
    _search(**arguments)
    assert judged[-1].scores[F] == pytest.approx(0.80) and F not in judged[-1].kept
    judged.clear()
    found = _ids(_search(**arguments, target_genres=["History"]))
    assert judged[0].order[F] == pytest.approx(0.5)
    assert judged[0].scores[F] == pytest.approx(0.80) and F not in judged[0].kept
    assert F not in found


# --- an exclusion that falls on the wanted books: the others fill the places left ---------------------------------


def _reviewers_shape() -> LinkedCatalog:
    """35 books of the genre that all carry the excluded trope, and 25 others that do not."""
    wanted, others = [work_id(n) for n in range(1, 36)], [work_id(n) for n in range(101, 126)]
    return LinkedCatalog(
        carries=[(w, "history") for w in wanted],
        links={w: [(1, 1.0)] for w in wanted} | {w: [(2, 1.0)] for w in others},
        to_target={1: 0.22, 2: 0.20},
        to_exclusion={"gore": {1: 0.0, 2: 0.9}},
    )


def test_wanted_books_that_are_all_dropped_leave_the_others_their_places(monkeypatch: pytest.MonkeyPatch) -> None:
    """Lifted, the 35 fill the pool of 30 and the exclusion drops them all; the search without
    genres still returns ten books."""
    install(monkeypatch, _reviewers_shape())
    others = {work_id(n) for n in range(101, 126)}

    without = _ids(_search(exclude_tropes=["gore"]))
    with_genres = _ids(_search(exclude_tropes=["gore"], target_genres=["History"]))

    assert len(without) == len(with_genres) == 10
    assert set(with_genres) <= others and with_genres == without


def _near_misses(count: int) -> LinkedCatalog:
    """`count` books of the genre, each a near miss of the exclusion (0.30), and 25 others clear of it."""
    catalog = _reviewers_shape()
    wanted = [work_id(n) for n in range(1, count + 1)]
    catalog.carries = [(w, "history") for w in wanted]
    catalog.links = {w: links for w, links in catalog.links.items() if w in wanted or w >= work_id(101)}
    catalog.to_exclusion = {"gore": {1: 0.30, 2: 0.9}}
    return catalog


def test_wanted_books_that_survive_keep_their_places_though_others_are_clear_of_the_exclusion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(monkeypatch, _near_misses(35))
    assert _ids(_search(exclude_tropes=["gore"], target_genres=["History"])) == [work_id(n) for n in range(1, 11)]


def test_others_fill_only_the_places_left_and_near_misses_stay_last(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lifted pool of 30 holds 26 books that are dropped and four near misses. Six of the 25
    others join the four."""
    near_misses, dropped = [work_id(n) for n in range(1, 5)], [work_id(n) for n in range(5, 31)]
    others = [work_id(n) for n in range(101, 126)]
    catalog = LinkedCatalog(
        carries=[(w, "history") for w in [*near_misses, *dropped]],
        links={w: [(1, 1.0)] for w in near_misses} | {w: [(4, 1.0)] for w in dropped} | {w: [(2, 1.0)] for w in others},
        to_target={1: 0.22, 2: 0.20, 4: 0.21},
        to_exclusion={"gore": {1: 0.30, 2: 0.9, 4: 0.0}},
    )
    install(monkeypatch, catalog)

    found = _ids(_search(exclude_tropes=["gore"], target_genres=["History"]))

    # Clean before near misses, as the tool tells the model.
    assert found == others[:6] + near_misses


def test_a_book_brought_back_by_an_exclusion_takes_its_place_by_its_lifted_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """limit 1 makes each cut 3. Three wanted books on a trope outside the nearest, the excluded
    one, fill the lifted pool. D, wanted, and E, not wanted, are candidates only of the search
    without genres."""
    catalog = LinkedCatalog(
        carries=[(w, "history") for w in (A, B, C, D)],
        links={A: [(4, 1.0)], B: [(4, 1.0)], C: [(4, 1.0)], D: [(1, 0.9)], E: [(2, 1.0)]},
        to_target={1: 0.22, 2: 0.20, 4: 0.23},
        to_exclusion={"gore": {1: 0.9, 2: 0.9, 4: 0.0}},
        near_count=2,
    )
    install(monkeypatch, catalog)
    judged = _spy(monkeypatch)

    found = _search(limit=1, exclude_tropes=["gore"], target_genres=["History"])

    # 0.22 x 1.1 x 0.8 = 0.1936, ahead of 0.20; without genres E is first.
    assert _ids(found) == [D] and found.rows[0]["in_wanted_genres"] is True
    assert (judged[-1].order[D], judged[-1].order[E]) == (pytest.approx(0.1936), 0.20)
    assert _ids(_search(limit=1, exclude_tropes=["gore"])) == [E]


def test_a_recent_read_is_not_brought_back_by_an_exclusion(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = _reviewers_shape()
    catalog.last_read = [(work_id(n), YESTERDAY) for n in range(101, 106)]
    install(monkeypatch, catalog)
    found = _ids(_search(exclude_tropes=["gore"], target_genres=["History"]))
    assert found == [work_id(n) for n in range(106, 116)]


class _Judged:
    """One call of `_apply_exclusions`: what it was given and what it kept."""

    def __init__(self, scores: dict, order: dict, kept: list) -> None:
        self.scores, self.order, self.kept = scores, order, kept
        self.dropped = set(scores) - set(kept)


def _spy(monkeypatch: pytest.MonkeyPatch) -> list[_Judged]:
    calls: list[_Judged] = []
    real = server._apply_exclusions

    def recorded(scores: dict, near: dict, order: dict | None = None, wanted: object = frozenset()) -> list:
        kept = real(scores, near, order, wanted)
        calls.append(_Judged(dict(scores), dict(scores if order is None else order), kept))
        return kept

    monkeypatch.setattr(server, "_apply_exclusions", recorded)
    return calls


def _generated(seed: int) -> LinkedCatalog:
    """A small catalog with many ties, few places and every way into a search."""
    rng = random.Random(seed)
    tropes = range(1, 11)
    works = [work_id(n) for n in range(1, 31)]
    step = [0.05 * n for n in range(1, 15)]
    links = {
        w: [(n, rng.choice([0.2, 0.6, 1.0])) for n in rng.sample(tropes, rng.randint(1, 4))]
        for w in works
        if rng.random() < 0.8
    }
    return LinkedCatalog(
        carries=[(w, "history") for w in works if rng.random() < 0.4],
        links=links,
        to_target={n: rng.choice(step) for n in tropes},
        to_exclusion={"gore": {n: rng.choice(step) for n in tropes}},
        style=[(w, n, rng.choice(["evidence", "memory"])) for w in works for n in (1, 2, 3) if rng.random() < 0.35],
        last_read=[(w, rng.choice([YESTERDAY, LONG_AGO])) for w in works if rng.random() < 0.3],
        on_list=rng.sample(works, 2),
    )


def _give_the_genre_the_excluded_trope(catalog: LinkedCatalog) -> None:
    """Every wanted book then carries trope 1, which the exclusion names and the target is near."""
    wanted = {w for w, _ in catalog.carries}
    catalog.links = {**catalog.links, **{w: [*catalog.links.get(w, ()), (1, 1.0)] for w in wanted}}
    catalog.to_target = {**catalog.to_target, 1: 0.10}
    catalog.to_exclusion = {"gore": {**catalog.to_exclusion["gore"], 1: 0.0}}


STATED = {"exclude_tropes": ["gore"], "exclude_styles": ["Wry"]}
TARGETS = ({}, {"target_styles": ["Dry", "Fast-Paced"]}, {"target_tropes": [], "target_styles": ["Dry"]})


def test_on_generated_catalogs_everything_today_drops_for_an_exclusion_is_absent_with_genres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    judged = _spy(monkeypatch)
    dropped_in_all = wanted_dropped = 0
    for seed in range(100):
        catalog = _generated(seed)
        install(monkeypatch, catalog)
        recent = {w for w, finished in catalog.last_read if finished == YESTERDAY}
        wanted = {w for w, _ in catalog.carries}
        for targets in TARGETS:
            judged.clear()
            _search(limit=2, **STATED, **targets)
            found = _ids(_search(limit=2, **STATED, **targets, target_genres=["History"]))
            if len(judged) < 2:
                continue
            # The second pass, where there is one, is over the books that make up the wanted share.
            today, genres, *_share = judged
            assert not today.dropped & set(found), (seed, targets)
            for searched in judged[1:]:
                assert not today.dropped & set(searched.kept), (seed, targets)
                # A candidate of today keeps today's score whatever the genres opened.
                shared = today.scores.keys() & searched.scores.keys()
                assert {w: searched.scores[w] for w in shared} == {w: today.scores[w] for w in shared}, (seed, targets)
            dropped_in_all += len(today.dropped - recent)
            wanted_dropped += len(today.dropped & wanted & genres.scores.keys())
    # Not a vacuous pass: the sample is full of the books the rule is about.
    assert dropped_in_all > 300 and wanted_dropped > 100


@pytest.mark.parametrize("stated", [STATED, {"exclude_tropes": ["gore"]}, {}], ids=["both", "trope", "none"])
def test_on_generated_catalogs_genres_leave_no_fewer_books_than_the_search_without_them(
    monkeypatch: pytest.MonkeyPatch, stated: dict
) -> None:
    """At least the books that search returns, up to the limit and not counting recent reads. No
    book it drops comes back, and no recent read does."""
    judged = _spy(monkeypatch)
    compared = 0
    for seed in range(60):
        catalog = _generated(seed)
        if seed % 2:
            _give_the_genre_the_excluded_trope(catalog)
        install(monkeypatch, catalog)
        recent = {w for w, finished in catalog.last_read if finished == YESTERDAY}
        for targets in TARGETS:
            for limit in (1, 2, 4):
                judged.clear()
                _search(limit=limit, **stated, **targets)
                if not judged:
                    continue
                survivors, dropped = set(judged[0].kept) - recent, judged[0].dropped
                found = _ids(_search(limit=limit, **stated, **targets, target_genres=["History"]))
                assert len(found) >= min(limit, len(survivors)), (seed, targets, limit)
                assert not set(found) & (dropped | recent), (seed, targets, limit)
                compared += 1
    assert compared > 400


def test_on_generated_catalogs_the_others_join_only_when_the_lifted_pool_falls_short(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    filled = untouched = 0
    for seed in range(60):
        catalog = _generated(seed)
        if seed % 2:
            _give_the_genre_the_excluded_trope(catalog)
        install(monkeypatch, catalog)
        for targets in TARGETS:
            for limit in (1, 2, 4):
                arguments = {"limit": limit, **STATED, **targets, "target_genres": ["History"]}
                found = _ids(_search(**arguments))
                with monkeypatch.context() as patch:
                    patch.setattr(server, "_fill_up", lambda ranked, lifted, _limit: [w for w in ranked if w in lifted])
                    survivors = _ids(_search(**arguments))
                if len(survivors) == limit:
                    assert found == survivors, (seed, targets, limit)
                    untouched += 1
                else:
                    assert set(survivors) <= set(found) and len(found) <= limit, (seed, targets, limit)
                    filled += len(found) > len(survivors)
    assert untouched > 100 and filled > 10


def test_on_generated_catalogs_no_book_is_removed_and_the_others_keep_their_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ "Move only": given room for every candidate, each book the search returns without genres is
    there with them (but for recent reads), and the books outside the genre keep their order."""
    for seed in range(25):
        catalog = _generated(seed)
        install(monkeypatch, catalog)
        recent = {w for w, finished in catalog.last_read if finished == YESTERDAY}
        wanted = {w for w, _ in catalog.carries}
        for stated in ({}, STATED):
            arguments = {"limit": 100, "target_styles": ["Dry", "Fast-Paced"], **stated}
            without = [w for w in _ids(_search(**arguments)) if w not in recent]
            with_genres = _ids(_search(**arguments, target_genres=["History"]))
            assert set(without) <= set(with_genres), seed
            assert [w for w in without if w not in wanted] == [w for w in with_genres if w not in wanted], seed
            assert not recent & set(with_genres)


# --- the tools --------------------------------------------------------------------------------------


def test_the_search_tool_with_genres_returns_a_list_and_names_no_unknown_genre(monkeypatch: pytest.MonkeyPatch) -> None:
    install(
        monkeypatch,
        LinkedCatalog(carries=[(B, "history")], links={A: [(1, 1.0)], B: [(1, 1.0)]}, to_target={1: 0.2}),
    )
    with as_user(READER):
        rows = server.search_internal_database_with_genres(["x"], target_genres=["History", "Cryptozoology"])
        plain = server.search_internal_database(["x"])
        unasked = server.search_internal_database_with_genres(["x"])
    assert [(row["id"], row["in_wanted_genres"]) for row in rows] == [(str(B), True), (str(A), False)]
    assert unasked == plain and all("in_wanted_genres" not in row for row in plain)
