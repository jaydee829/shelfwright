"""At least half of a genre search's list comes from the wanted genres, if there are enough such
books (GH #334, ADR-114).

As in `test_genre_search.py`, the search runs for real against `search_harness`'s made-up catalog.
"As built" below is the same search with the share set to nothing: the list ADR-112 describes.
`test_genre_search_db.py` runs the rule on Postgres in CI.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from collections.abc import Collection, Sequence
from datetime import date, timedelta
from uuid import UUID

import pytest

from agentic_librarian.core.user_context import as_user
from agentic_librarian.mcp import server
from test.unit.search_harness import READER, LinkedCatalog, SearchHarness, Statement, install, pin_today, work_id

TODAY = date(2026, 12, 28)
YESTERDAY = TODAY - timedelta(days=1)
LONG_AGO = TODAY - timedelta(days=4000)


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_today(monkeypatch, TODAY)


BOTH_STYLES = ["Dry", "Fast-Paced"]


def _works(first: int, count: int) -> list[UUID]:
    return [work_id(n) for n in range(first, first + count)]


def _dry(works: Collection[UUID]) -> list[tuple[UUID, int, str]]:
    """The works carry the first of the two styles: distance 0.5 from both, 0 from "Dry" alone."""
    return [(w, 1, "evidence") for w in works]


def _dry_and_fast(works: Collection[UUID]) -> list[tuple[UUID, int, str]]:
    """The works carry both styles: distance 0."""
    return [(w, n, "evidence") for w in works for n in (1, 2)]


def _search(**arguments: object) -> server.CatalogSearch:
    arguments.setdefault("target_tropes", ["sworn brotherhood"])
    arguments.setdefault("target_genres", ["History"])
    with as_user(READER):
        return server.search_catalog(**arguments)


def _ids(search: server.CatalogSearch) -> list[UUID]:
    return [UUID(row["id"]) for row in search.rows]


def _as_built(monkeypatch: pytest.MonkeyPatch, **arguments: object) -> list[UUID]:
    with monkeypatch.context() as patch:
        patch.setattr(server, "WANTED_SHARE", 0.0)
        return _ids(_search(**arguments))


# --- the places ---------------------------------------------------------------------------------------

# More than a pool of books that carry every style asked for. The pool is limit x 3 at limit 10.
FULL_MATCHES = _works(101, 40)


def _behind_full_matches(wanted: Sequence[UUID], **changes: object) -> LinkedCatalog:
    """``wanted`` books that carry one of the two styles, behind 40 others that carry both."""
    given = {"style": [*_dry_and_fast(FULL_MATCHES), *_dry(wanted)]} | changes
    return LinkedCatalog(carries=[(w, "history") for w in wanted], **given)


def test_books_behind_more_than_a_pool_of_full_style_matches_get_half_of_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The case the factor cannot reach: 0 times it is 0, and the 40 fill the pool of 30."""
    wanted = _works(1, 7)
    harness = install(monkeypatch, _behind_full_matches(wanted))
    arguments = {"target_tropes": [], "target_styles": BOTH_STYLES}

    assert _as_built(monkeypatch, **arguments) == FULL_MATCHES[:10]
    harness.statements.clear()
    found = _search(**arguments)

    # The five that lose their places are the lowest ranked; the five that take them the best.
    assert _ids(found) == [*FULL_MATCHES[:5], *wanted[:5]]
    assert [row["in_wanted_genres"] for row in found.rows] == [False] * 5 + [True] * 5
    assert found.unknown_genres == []
    # The style arm has read every tagged work already, and there is no trope to search by.
    assert not [s for s in harness.statements if "work_tropes" in s.sql and "WHERE works.id" not in s.sql]


def test_the_trope_arm_alone_reaches_past_its_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    others, wanted = _works(101, 40), _works(1, 7)
    catalog = LinkedCatalog(
        carries=[(w, "history") for w in wanted],
        links={w: [(1, 1.0)] for w in others} | {w: [(4 + n, 1.0)] for n, w in enumerate(wanted)},
        # The first of them is the farthest. Even times 0.8 none comes before the 40 at 0.10.
        to_target={1: 0.10, 2: 0.2, 3: 0.2} | {4 + n: 0.90 - 0.05 * n for n in range(7)},
    )
    install(monkeypatch, catalog)

    assert _as_built(monkeypatch) == others[:10]
    assert _ids(_search()) == [*others[:5], *reversed(wanted[2:])]


def test_with_both_arms_a_wanted_book_is_ranked_on_the_better_of_its_two_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    near_by_trope, by_style, by_trope, far = _works(1, 4)
    catalog = _behind_full_matches(
        [near_by_trope, by_style, by_trope, far],
        style=[*_dry_and_fast(FULL_MATCHES), *_dry([near_by_trope, by_style])],
        links={near_by_trope: [(4, 1.0)], by_trope: [(5, 1.0)], far: [(6, 1.0)]}
        | {w: [(1, 1.0)] for w in FULL_MATCHES},
        to_target={1: 0.05, 2: 0.06, 3: 0.07, 4: 0.20, 5: 0.60, 6: 0.70},
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES}

    assert _as_built(monkeypatch, **arguments, limit=6) == FULL_MATCHES[:6]
    # 0.20 (style 0.50), 0.50, 0.60 and 0.70; three of six places.
    assert _ids(_search(**arguments, limit=6)) == [*FULL_MATCHES[:3], near_by_trope, by_style, by_trope]


@pytest.mark.parametrize(("limit", "places"), [(1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (15, 8)])
def test_the_share_is_half_of_the_limit_rounded_up(monkeypatch: pytest.MonkeyPatch, limit: int, places: int) -> None:
    others, wanted = _works(101, 60), _works(1, 20)
    install(monkeypatch, _behind_full_matches(wanted, style=[*_dry_and_fast(others), *_dry(wanted)]))
    arguments = {"target_tropes": [], "target_styles": BOTH_STYLES, "limit": limit}

    assert _as_built(monkeypatch, **arguments) == others[:limit]
    assert _ids(_search(**arguments)) == [*others[: limit - places], *wanted[:places]]


def test_too_few_wanted_books_take_only_as_many_places(monkeypatch: pytest.MonkeyPatch) -> None:
    wanted = _works(1, 2)
    install(monkeypatch, _behind_full_matches(wanted))
    found = _ids(_search(target_tropes=[], target_styles=BOTH_STYLES))
    assert found == [*FULL_MATCHES[:8], *wanted]


def test_wanted_books_the_list_holds_count_toward_the_share_and_keep_their_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two of the genre carry both styles and lead; three more are brought in, not five."""
    leading, wanted = _works(51, 2), _works(1, 7)
    catalog = _behind_full_matches(wanted, style=[*_dry_and_fast([*leading, *FULL_MATCHES]), *_dry(wanted)])
    catalog.carries = [(w, "history") for w in [*leading, *wanted]]
    install(monkeypatch, catalog)
    arguments = {"target_tropes": [], "target_styles": BOTH_STYLES}

    assert _as_built(monkeypatch, **arguments) == [*leading, *FULL_MATCHES[:8]]
    assert _ids(_search(**arguments)) == [*leading, *FULL_MATCHES[:5], *wanted[:3]]


def test_no_book_that_meets_nothing_is_brought_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Genres do not form a search: a book of the genre with no trope and no style asked for has no
    score, whatever places are left."""
    scored, bare = work_id(1), work_id(2)
    catalog = _behind_full_matches([scored, bare], style=[*_dry_and_fast(FULL_MATCHES), *_dry([scored])])
    install(monkeypatch, catalog)
    found = _ids(_search(target_styles=BOTH_STYLES))
    assert found == [*FULL_MATCHES[:9], scored]


def test_a_listed_book_keeps_its_place_though_its_other_score_is_better(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wanted book is listed second on its trope, at 0.90 x 0.8 = 0.72. Its style score, 0.40, lies
    past the style cut, which nine books fill that an exclusion then drops. The list is one short of
    the share, so what the cuts left out is read; that score must not carry the book past the first."""
    listed, ahead = _works(1, 2)
    dropped = _works(101, 9)
    catalog = LinkedCatalog(
        carries=[(listed, "history")],
        links={listed: [(1, 1.0)], ahead: [(2, 1.0)]},
        to_target={1: 0.90, 2: 0.50},
        style=[*_dry_and_fast(dropped), *((w, 3, "evidence") for w in dropped), *_dry([listed])],
    )
    harness = install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "exclude_styles": ["Wry"], "limit": 3}

    assert _as_built(monkeypatch, **arguments) == [ahead, listed]
    harness.statements.clear()
    assert _ids(_search(**arguments)) == [ahead, listed]
    # It was read again: the genre statement went out twice, the second time without a limit.
    assert ["LIMIT" in s.sql for s in harness.statements if "raw_score" in s.sql] == [True, False]


# --- a list that holds the share already ----------------------------------------------------------------


def test_a_list_that_holds_the_share_is_the_list_as_built_from_the_same_statements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    leading, wanted = _works(51, 5), _works(1, 7)
    catalog = _behind_full_matches(wanted, style=[*_dry_and_fast([*leading, *FULL_MATCHES]), *_dry(wanted)])
    catalog.carries = [(w, "history") for w in [*leading, *wanted]]
    catalog.links = {w: [(1, 1.0)] for w in FULL_MATCHES}
    catalog.to_target = {1: 0.1}
    harness = install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "exclude_tropes": ["gore"]}

    as_built = _as_built(monkeypatch, **arguments)
    before = _taken(harness)
    found = _ids(_search(**arguments))

    assert found == as_built == [*leading, *FULL_MATCHES[:5]]
    assert _taken(harness) == before


def _taken(harness: SearchHarness) -> list[Statement]:
    statements = list(harness.statements)
    harness.statements.clear()
    return statements


# --- what stays out ---------------------------------------------------------------------------------------


def test_recent_reads_and_held_back_books_are_not_brought_in(monkeypatch: pytest.MonkeyPatch) -> None:
    recent, saved, long_ago, fresh = _works(1, 4)
    catalog = _behind_full_matches(
        [recent, saved, long_ago, fresh],
        links={w: [(4, 1.0)] for w in (recent, saved, long_ago, fresh)} | {w: [(1, 1.0)] for w in FULL_MATCHES},
        to_target={1: 0.05, 2: 0.06, 3: 0.07, 4: 0.40},
        last_read=[(recent, YESTERDAY), (long_ago, LONG_AGO)],
        on_list=[saved],
    )
    install(monkeypatch, catalog)
    allowed = [*FULL_MATCHES[:8], long_ago, fresh]

    assert _ids(_search()) == allowed
    assert _ids(_search(target_tropes=[], target_styles=BOTH_STYLES)) == allowed
    assert _ids(_search(target_styles=BOTH_STYLES)) == allowed


def _excluding(gore: dict[int, float], wanted: dict[UUID, int], others: dict[UUID, int]) -> LinkedCatalog:
    """Books by the trope that says how close each comes to the exclusion "gore". All of them are
    farther from it than from the target, so none is dropped but at a distance of 0. The 40 full
    style matches of the other tests are here too, on trope 1, but for those ``others`` names."""
    links = {w: [(n, 1.0)] for w, n in (dict.fromkeys(FULL_MATCHES, 1) | others | wanted).items()}
    return _behind_full_matches(
        list(wanted),
        links=links,
        to_target={1: 0.05, 2: 0.05, 3: 0.05, 4: 0.25, 5: 0.26, 6: 0.27},
        to_exclusion={"gore": {1: 0.9, 2: 0.9, 3: 0.9} | gore},
    )


NEAR, CLEAR, CARRIES_IT = 0.30, 0.90, 0.0


def test_an_exclusion_drops_brought_in_books_and_the_next_best_take_their_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    carriers, clear = _works(1, 6), _works(11, 6)
    catalog = _excluding(
        {4: CARRIES_IT, 5: CLEAR}, wanted=dict.fromkeys(carriers, 4) | dict.fromkeys(clear, 5), others={}
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES}

    assert _ids(_search(**arguments)) == [*FULL_MATCHES[:5], *carriers[:5]]
    assert _ids(_search(**arguments, exclude_tropes=["gore"])) == [*FULL_MATCHES[:5], *clear[:5]]


@pytest.mark.parametrize("avoided", [["gore", "war"], ["war", "gore"]], ids=" then ".join)
def test_every_stated_exclusion_is_measured_on_the_brought_in_books(
    monkeypatch: pytest.MonkeyPatch, avoided: list[str]
) -> None:
    """The three best wanted books each fall to one of two exclusions, and only the pass over the
    books past the pool can see it: the 40 full matches fill both cuts."""
    by_gore, by_war, near_war, clear = _works(1, 4)
    catalog = _excluding(
        {4: CARRIES_IT, 5: CLEAR, 6: CLEAR, 7: CLEAR},
        wanted={by_gore: 4, by_war: 5, near_war: 6, clear: 7},
        others={},
    )
    catalog.to_target = {**catalog.to_target, 7: 0.28}
    catalog.to_exclusion = {**catalog.to_exclusion, "war": {1: 0.9, 4: CLEAR, 5: CARRIES_IT, 6: NEAR, 7: CLEAR}}
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "limit": 4}

    assert _ids(_search(**arguments)) == [*FULL_MATCHES[:2], by_gore, by_war]
    assert _ids(_search(**arguments, exclude_tropes=avoided)) == [*FULL_MATCHES[:3], clear]


# The second is the farthest a near miss can be (`_EXCLUDE_DEMOTE_DISTANCE`).
@pytest.mark.parametrize("nearness", [NEAR, 0.35])
def test_a_near_miss_of_an_exclusion_takes_no_place_of_a_book_clear_of_it(
    monkeypatch: pytest.MonkeyPatch, nearness: float
) -> None:
    near, clear = _works(1, 6), _works(11, 2)
    catalog = _excluding({4: nearness, 6: CLEAR}, wanted=dict.fromkeys(near, 4) | dict.fromkeys(clear, 6), others={})
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES}

    # Without the exclusion the six are the better books.
    assert _ids(_search(**arguments)) == [*FULL_MATCHES[:5], *near[:5]]
    # With it they are near misses, and all ten in the list are clear of it: only the two that are
    # clear too may take a place, although that leaves the genre three short.
    assert _ids(_search(**arguments, exclude_tropes=["gore"])) == [*FULL_MATCHES[:8], *clear]


def test_a_near_miss_takes_the_place_of_a_near_miss_and_a_clear_book_goes_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The list as built is one book clear of the exclusion and three near misses, best first."""
    clear_other, near_others = FULL_MATCHES[7], [w for w in FULL_MATCHES if w != FULL_MATCHES[7]]
    near, clear = _works(1, 3), work_id(11)
    catalog = _excluding(
        {2: NEAR, 4: NEAR, 6: CLEAR},
        wanted=dict.fromkeys(near, 4) | {clear: 6},
        others=dict.fromkeys(near_others, 2),
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "exclude_tropes": ["gore"], "limit": 4}

    assert _as_built(monkeypatch, **arguments) == [clear_other, *near_others[:3]]
    # Two places: the wanted book that is clear, though it scores worse, then the best near miss.
    assert _ids(_search(**arguments)) == [clear_other, clear, near_others[0], near[0]]


def test_a_near_miss_takes_an_empty_place(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every book of the pool of 12 is dropped but one, so the list as built is short."""
    dropped, left = FULL_MATCHES[1:], FULL_MATCHES[0]
    near = _works(1, 3)
    catalog = _excluding({2: CARRIES_IT, 4: NEAR}, wanted=dict.fromkeys(near, 4), others=dict.fromkeys(dropped, 2))
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "exclude_tropes": ["gore"], "limit": 4}

    assert _as_built(monkeypatch, **arguments) == [left]
    assert _ids(_search(**arguments)) == [left, *near[:2]]


def test_wanted_books_are_brought_in_when_the_exclusion_leaves_nothing_of_the_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear = _works(1, 3)
    catalog = _excluding(
        {2: CARRIES_IT, 4: CLEAR}, wanted=dict.fromkeys(clear, 4), others=dict.fromkeys(FULL_MATCHES, 2)
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "exclude_tropes": ["gore"], "limit": 4}

    assert _as_built(monkeypatch, **arguments) == []
    assert _ids(_search(**arguments)) == clear[:2]


def test_a_style_exclusion_drops_a_brought_in_book_too(monkeypatch: pytest.MonkeyPatch) -> None:
    wry, clear = _works(1, 2)
    catalog = _behind_full_matches([wry, clear])
    catalog.style = [*catalog.style, (wry, 3, "evidence")]
    install(monkeypatch, catalog)
    arguments = {"target_tropes": [], "target_styles": BOTH_STYLES, "limit": 1}

    assert _ids(_search(**arguments)) == [wry]
    assert _ids(_search(**arguments, exclude_styles=["Wry"])) == [clear]


def test_a_book_the_search_without_genres_drops_is_not_brought_in_on_a_better_score(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """limit 1 makes each cut 3, and three full matches fill the style arm's. The wanted book is
    a trope candidate at 0.80, which the exclusion at 0.75 drops. Its style score, 0.50, is only
    seen past the cut and must not save it."""
    book, full = work_id(9), _works(1, 3)
    catalog = LinkedCatalog(
        carries=[(book, "history")],
        links={book: [(1, 1.0)]},
        to_target={1: 0.80},
        style=[*_dry_and_fast(full), *_dry([book])],
        to_exclusion={"gore": {1: 0.75}},
    )
    install(monkeypatch, catalog)
    arguments = {"target_styles": BOTH_STYLES, "limit": 1}

    assert _ids(_search(**arguments)) == [book]
    assert _ids(_search(**arguments, exclude_tropes=["gore"])) == [full[0]]


def test_a_brought_in_book_is_judged_on_its_link_among_the_nearest_not_on_a_better_one_outside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ADR-112's hard case past the pool: 0.10 at relevance 0.2 is 0.18; a trope outside the
    nearest is at 0.15; the exclusion is at 0.16. The other wanted book has only the 0.15."""
    judged_near, judged_best, others = work_id(1), work_id(2), _works(11, 4)
    catalog = LinkedCatalog(
        carries=[(judged_near, "history"), (judged_best, "history")],
        links={w: [(2, 1.0)] for w in others} | {judged_near: [(1, 0.2), (4, 1.0)], judged_best: [(4, 1.0)]},
        to_target={1: 0.10, 2: 0.01, 3: 0.13, 4: 0.15},
        to_exclusion={"gore": {1: 0.9, 2: 0.9, 3: 0.9, 4: 0.16}},
    )
    install(monkeypatch, catalog)

    assert _ids(_search(limit=1)) == [judged_near]
    # The one judged on 0.18 is dropped. The one judged on 0.15 is a near miss, and stays out too.
    assert _ids(_search(limit=1, exclude_tropes=["gore"])) == [others[0]]
    # Nothing else in the way: only the book judged on 0.15 is left to take a place.
    catalog.on_list = others
    assert _ids(_search(limit=1, exclude_tropes=["gore"])) == [judged_best]


# --- the house rule on sessions ------------------------------------------------------------------------


def test_nothing_is_embedded_a_second_time_for_the_books_brought_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every text is embedded before the session opens; what runs inside is a cache hit, once each."""
    wanted = _works(1, 6)
    catalog = _excluding({4: CLEAR}, wanted=dict.fromkeys(wanted, 4), others={})
    harness = install(monkeypatch, catalog)
    warmed: list[str] = []
    inside: list[str] = []
    monkeypatch.setattr(server, "get_cached_embedding", lambda _m, text: warmed.append(text) or harness.embed("", text))
    monkeypatch.setattr(
        server.TropeManager, "_get_embedding", lambda _s, text: inside.append(text) or harness.embed("", text)
    )

    found = _ids(_search(target_styles=BOTH_STYLES, exclude_tropes=["gore"]))

    assert found == [*FULL_MATCHES[:5], *wanted[:5]]
    assert harness.embedded_with_sessions_open[: len(warmed)] == [0] * len(warmed)
    assert set(inside) <= set(warmed) and max(Counter(inside).values()) == 1
    assert harness.open_sessions == 0


# --- the rule, written a second time ---------------------------------------------------------------------


def _generated(seed: int) -> LinkedCatalog:
    """A small catalog in which the wanted kind is rare and full style matches are common. In every
    second one most books are near the exclusion, so that near misses have places to take."""
    rng = random.Random(seed)
    works, tropes = _works(1, 40), range(1, 11)
    step = [0.05 * n for n in range(1, 17)]
    to_target, to_exclusion = (
        (step[:6], [0.0, 0.2, *step[4:7], *step[4:7]]) if seed % 2 else (step, [0.0, *step, *step])
    )
    kind = {w for w in works if rng.random() < rng.choice([0.1, 0.2, 0.35])}
    style = []
    for w in works:
        chance = 0.3 if w in kind else 0.6
        style += [(w, n, rng.choice(["evidence", "evidence", "memory"])) for n in (1, 2, 3) if rng.random() < chance]
    return LinkedCatalog(
        carries=[(w, "history") for w in kind],
        links={
            w: [(n, rng.choice([0.2, 0.6, 1.0])) for n in rng.sample(tropes, rng.randint(1, 3))]
            for w in works
            if rng.random() < 0.8
        },
        to_target={n: rng.choice(to_target) for n in tropes},
        to_exclusion={"gore": {n: rng.choice(to_exclusion) for n in tropes}},
        style=style,
        last_read=[(w, rng.choice([YESTERDAY, LONG_AGO])) for w in works if rng.random() < 0.2],
        on_list=rng.sample(works, 2),
    )


class _Model:
    """ADR-114 worked out from the catalog alone, with none of the search's code."""

    WEIGHT = {"evidence": 1.0, "memory": 0.6}
    TAG = {"Dry": 1, "Fast-Paced": 2, "Wry": 3}

    def __init__(self, catalog: LinkedCatalog, limit: int, styles: Sequence[str], tropes: bool, stated: dict) -> None:
        self.catalog, self.limit, self.styles, self.tropes = catalog, limit, styles, tropes
        self.wanted = {w for w, _ in catalog.carries}
        self.recent = {w for w, finished in catalog.last_read if finished == YESTERDAY}
        self.nearest = sorted(catalog.to_target, key=lambda n: (catalog.to_target[n], n))[:3]
        self.distance = {w: d for w in self._offered() if (d := self._to_exclusions(w, stated)) is not None}
        offered = set(self._offered())
        self.judged = {w: raw for w in offered if (raw := self._unlifted(w)) is not None}
        # What the search has judged by the time it cuts its list keeps the score it was judged on.
        self.judged |= self._pool(lifted=True, over=offered - self.recent)
        if stated:
            self.judged |= self._pool(lifted=False, over=offered)

    def _offered(self) -> list[UUID]:
        works = {*self.catalog.links, *(w for w, _, _ in self.catalog.style)}
        return sorted(works - set(self.catalog.on_list), key=str)

    def _trope_scores(self, work: UUID, anywhere: bool) -> list[float]:
        if not self.tropes:
            return []
        links = self.catalog.links.get(work, ())
        return [self.catalog.to_target[n] * (2.0 - r) for n, r in links if anywhere or n in self.nearest]

    def _style_score(self, work: UUID) -> list[float]:
        has = {n: self.WEIGHT[p] for w, n, p in self.catalog.style if w == work}
        met = [has.get(self.TAG[s], 0.0) for s in self.styles]
        return [sum(1.0 - m for m in met) / len(met)] if any(met) else []

    def _unlifted(self, work: UUID) -> float | None:
        """Its best link among the nearest tropes, or anywhere when it has none there; or its style."""
        tropes = self._trope_scores(work, anywhere=False) or self._trope_scores(work, anywhere=True)
        return min([*tropes, *self._style_score(work)], default=None)

    def lifted(self, work: UUID) -> float:
        """What orders a wanted book: the best of all its scores, times the factor."""
        return 0.8 * min([*self._trope_scores(work, anywhere=True), *self._style_score(work)])

    def _pool(self, *, lifted: bool, over: Collection[UUID]) -> dict[UUID, float]:
        """The score each work of a pool is judged on; the pool is cut in each arm by itself."""
        found: dict[UUID, float] = {}
        for arm in (self._trope_arm, self._style_arm):
            rows = []
            for work in over:
                is_lifted = lifted and work in self.wanted
                scores = arm(work, is_lifted)
                if scores is None:
                    continue
                order, raw = scores
                # The style arm breaks ties for the wanted book, the trope arm by id alone.
                first = arm == self._style_arm and lifted and work not in self.wanted
                rows.append((order, first, str(work), work, raw))
            for _order, _first, _key, work, raw in sorted(rows)[: self.limit * 3]:
                found[work] = min(raw, found.get(work, math.inf))
        return found

    def _trope_arm(self, work: UUID, is_lifted: bool) -> tuple[float, float] | None:
        near = self._trope_scores(work, anywhere=False)
        every = self._trope_scores(work, anywhere=True)
        if is_lifted and every:
            return min(every) * 0.8, min(near or every)
        return (min(near), min(near)) if near else None

    def _style_arm(self, work: UUID, is_lifted: bool) -> tuple[float, float] | None:
        score = self._style_score(work)
        return (score[0] * (0.8 if is_lifted else 1.0), score[0]) if score else None

    def _to_exclusions(self, work: UUID, stated: dict) -> float | None:
        found = []
        if stated.get("exclude_tropes"):
            found += [self.catalog.to_exclusion["gore"][n] for n, _ in self.catalog.links.get(work, ())]
        if stated.get("exclude_styles") and any(w == work and n == 3 for w, n, _ in self.catalog.style):
            found.append(0.0)
        return min(found, default=None)

    def near_miss(self, work: UUID) -> bool:
        return self.distance.get(work, 1.0) <= 0.35

    def eligible(self) -> list[UUID]:
        """The wanted books that may be brought in, best first: clear of the exclusions, then by score."""
        books = [
            w
            for w, judged_on in self.judged.items()
            if w in self.wanted and w not in self.recent and self.distance.get(w, math.inf) > judged_on
        ]
        return sorted(books, key=lambda w: (self.near_miss(w), self.lifted(w), str(w)))

    def expected(self, as_built: list[UUID]) -> set[UUID]:
        """Which books the list holds, by counting places rather than by handing them out."""
        short = -(-self.limit // 2) - sum(w in self.wanted for w in as_built)
        spare = [w for w in self.eligible() if w not in as_built]
        if short <= 0 or not spare:
            return set(as_built)
        clear = [w for w in spare if not self.near_miss(w)][:short]
        free = self.limit - len(as_built)
        # What near misses may have: the places nobody has, and those other near misses hold.
        yielding = [w for w in as_built if w not in self.wanted and self.near_miss(w)]
        room = max(free + len(yielding) - len(clear), 0)
        near = [w for w in spare if self.near_miss(w)][: min(short - len(clear), room)]
        leaving = max(len(clear) + len(near) - free, 0)
        others = [w for w in as_built if w not in self.wanted]
        return (set(as_built) - set(others[len(others) - leaving :])) | {*clear, *near}


REQUESTS = [
    {"target_styles": BOTH_STYLES},
    {"target_styles": ["Dry"]},
    {},
    {"target_tropes": [], "target_styles": BOTH_STYLES},
]
STATED = [{}, {"exclude_tropes": ["gore"]}, {"exclude_tropes": ["gore"], "exclude_styles": ["Wry"]}]


def test_on_generated_catalogs_the_list_is_the_one_a_second_writing_of_the_rule_gives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: Counter[str] = Counter()
    for seed in range(12):
        catalog = _generated(seed)
        install(monkeypatch, catalog)
        for request in REQUESTS:
            for stated in STATED:
                for limit in (1, 2, 3, 6):
                    where = (seed, request, stated, limit)
                    arguments = {"limit": limit, **request, **stated}
                    as_built = _as_built(monkeypatch, **arguments)
                    search = _search(**arguments)
                    found = _ids(search)
                    model = _Model(
                        catalog, limit, request.get("target_styles", []), request.get("target_tropes") != [], stated
                    )

                    assert set(found) == model.expected(as_built), where
                    # What the model does not say: the order, the size and the mark on each row.
                    held = [w for w in found if w in as_built]
                    assert held == [w for w in as_built if w in held], where
                    assert len(as_built) <= len(found) == len(set(found)) <= limit, where
                    assert [r["in_wanted_genres"] for r in search.rows] == [w in model.wanted for w in found], where
                    assert not set(found) & (model.recent | set(catalog.on_list)), where
                    brought_in = [w for w in found if w not in as_built]
                    assert brought_in == [w for w in model.eligible() if w in brought_in], where
                    order = [model.near_miss(w) for w in found]
                    assert order == sorted(order), where
                    assert order.count(False) >= sum(not model.near_miss(w) for w in as_built), where

                    share = sum(w in model.wanted for w in as_built) >= math.ceil(limit / 2)
                    if share:
                        assert found == as_built, where
                    seen["held already" if share else "short"] += 1
                    seen["brought in"] += found != as_built
                    seen["near miss brought in"] += any(model.near_miss(w) for w in set(found) - set(as_built))
                    dropped = [w for w in model.wanted - model.recent if w in model.judged and w in model.distance]
                    seen["dropped"] += any(model.distance[w] <= model.judged[w] for w in dropped)
    # Not a vacuous pass: every kind of case is there in numbers.
    assert all(seen[name] > 50 for name in ("held already", "short", "brought in", "near miss brought in", "dropped"))
