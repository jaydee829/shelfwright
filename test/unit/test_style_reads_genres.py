"""The style arm of a genre search: `rank_tagged_works_for_genres` (GH #334).

It reads the same rows as `rank_tagged_works` and works out two lists from them: the cut that
search makes without genres, and the cut with the wanted works lifted.
"""

from __future__ import annotations

import pytest

from agentic_librarian.style_vocab import reads
from test.unit.search_harness import FakeCatalog, install, tag_id, work_id

# "Dry" and "Fast-Paced" asked for: a work with one of them on evidence is at distance 0.5, on
# memory at 0.7, and with both on evidence at 0.
ASKED = [
    reads.TargetMatch("Dry", (reads.MatchedTag(tag_id(1), "tone", "Dry", 1.0),)),
    reads.TargetMatch("Fast-Paced", (reads.MatchedTag(tag_id(2), "pacing", "Fast-Paced", 1.0),)),
]
BOTH, ONE, ALSO_ONE, WEAK = work_id(4), work_id(1), work_id(2), work_id(3)
STYLE = [
    (BOTH, 1, "evidence"),
    (BOTH, 2, "evidence"),
    (ONE, 1, "evidence"),
    (ALSO_ONE, 2, "evidence"),
    (WEAK, 1, "memory"),
]


def _rank(monkeypatch: pytest.MonkeyPatch, *, limit: int = 10, held=(), wanted=(), recent=()) -> reads.GenreStyleRank:
    harness = install(monkeypatch, FakeCatalog(style=STYLE))
    with harness.get_session() as session:
        return reads.rank_tagged_works_for_genres(
            session, ASKED, limit, held, wanted_ids=set(wanted), factor=0.8, recent_ids=set(recent)
        )


def test_a_wanted_work_is_lifted_and_keeps_its_raw_distance(monkeypatch: pytest.MonkeyPatch) -> None:
    rank = _rank(monkeypatch, wanted=[WEAK])
    assert [row[0] for row in rank.lifted] == [BOTH, ONE, ALSO_ONE, WEAK]
    assert {row[0]: row[1:] for row in rank.lifted} == {
        BOTH: (0.0, 0.0),
        ONE: (0.5, 0.5),
        ALSO_ONE: (0.5, 0.5),
        WEAK: (pytest.approx(0.7), pytest.approx(0.56)),
    }

    ahead = _rank(monkeypatch, wanted=[ALSO_ONE])
    assert [row[0] for row in ahead.lifted] == [BOTH, ALSO_ONE, ONE, WEAK]


def test_a_wanted_work_ties_a_full_match_first_and_never_passes_a_better_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A work that meets every style is at distance 0, and 0 times the factor is 0."""
    style = [*STYLE, (work_id(9), 1, "evidence"), (work_id(9), 2, "evidence")]
    harness = install(monkeypatch, FakeCatalog(style=style))
    with harness.get_session() as session:
        rank = reads.rank_tagged_works_for_genres(
            session, ASKED, 10, (), wanted_ids={work_id(9), ONE}, factor=0.8, recent_ids=set()
        )
    assert [row[0] for row in rank.lifted[:3]] == [work_id(9), BOTH, ONE]


def test_the_cut_is_made_after_the_lift(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [row[0] for row in _rank(monkeypatch, limit=2, wanted=[ALSO_ONE]).lifted] == [BOTH, ALSO_ONE]


def test_the_wanted_works_the_cut_leaves_out_are_kept_apart_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    rank = _rank(monkeypatch, limit=1, wanted=[ALSO_ONE, WEAK])
    assert [row[0] for row in rank.lifted] == [BOTH]
    # ONE is cut too and is not wanted; the two wanted ones keep their raw distance and score.
    assert rank.cut_wanted == [
        (ALSO_ONE, 0.5, pytest.approx(0.4)),
        (WEAK, pytest.approx(0.7), pytest.approx(0.56)),
    ]
    assert _rank(monkeypatch, wanted=[ALSO_ONE, WEAK]).cut_wanted == []
    assert _rank(monkeypatch, limit=1, wanted=[ALSO_ONE, WEAK], recent=[WEAK]).cut_wanted == rank.cut_wanted[:1]
    assert _rank(monkeypatch, limit=1, wanted=[ALSO_ONE, WEAK], held=[ALSO_ONE]).cut_wanted == rank.cut_wanted[1:]


def test_todays_cut_is_the_unlifted_ranking_and_keeps_the_recent_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the recent reads in it, their places would go to books today's search never
    ranks here, and a stated exclusion could be judged on a score today's search does not have."""
    rank = _rank(monkeypatch, limit=2, wanted=[WEAK], recent=[BOTH])
    assert [row[0] for row in rank.today] == [BOTH, ONE]
    assert [row[0] for row in rank.lifted] == [ONE, ALSO_ONE]

    harness = install(monkeypatch, FakeCatalog(style=STYLE))
    with harness.get_session() as session:
        assert rank.today == reads.rank_tagged_works(session, ASKED, 2, ())


def test_a_held_back_work_is_in_neither_list(monkeypatch: pytest.MonkeyPatch) -> None:
    rank = _rank(monkeypatch, held=[BOTH], wanted=[BOTH])
    assert BOTH not in {row[0] for row in rank.today} | {row[0] for row in rank.lifted}


def test_the_rows_are_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    counts = []
    for genres in (False, True):
        harness = install(monkeypatch, FakeCatalog(style=STYLE))
        with harness.get_session() as session:
            if genres:
                reads.rank_tagged_works_for_genres(
                    session, ASKED, 10, (), wanted_ids={ONE}, factor=0.8, recent_ids=set()
                )
            else:
                reads.rank_tagged_works(session, ASKED, 10, ())
        counts.append(harness.statements)
    assert counts[0] == counts[1]
