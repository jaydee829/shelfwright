"""The Analysis radar and style cloud aggregate tagged works only (GH #13, #72; ADR-087)."""

import pytest

from agentic_librarian.api import analysis_style as m
from agentic_librarian.style_vocab import radar


@pytest.mark.parametrize(
    ("tagged_scores", "expected_pace", "expected_humor"),
    [
        pytest.param([{"pace": 1.0}], 1.0, None, id="one-tagged-work"),
        pytest.param([{"pace": 1.0}, {"pace": 0.0, "humor": 1 / 3}], 0.5, 1 / 3, id="mean-over-tagged-works"),
        pytest.param([{"pace": 1.0}, {}], 1.0, None, id="a-work-with-no-scale-tag-does-not-count"),
        pytest.param([{"not_an_axis": 1.0}], None, None, id="unknown-axis-ignored"),
    ],
)
def test_aggregate_radar_averages_tagged_works_one_vote_each(tagged_scores, expected_pace, expected_humor):
    result = m.aggregate_radar(tagged_scores)
    assert list(result) == list(m.AXES)
    assert result["pace"] == expected_pace
    assert result["humor"] == expected_humor
    assert all(result[axis] is None for axis in m.AXES if axis not in ("pace", "humor"))


def test_aggregate_radar_with_nothing_tagged_is_all_null():
    assert m.aggregate_radar([]) == dict.fromkeys(m.AXES)


def test_aggregate_cloud_counts_every_tag_as_spelled_most_common_first():
    tagged = [["Atmospheric", "Dark", "Single POV", "Third-Person Limited"], ["Dark"]]
    assert m.aggregate_cloud(tagged) == [
        {"name": "Dark", "count": 2},
        {"name": "Atmospheric", "count": 1},
        {"name": "Single POV", "count": 1},  # a tag is never title-cased
        {"name": "Third-Person Limited", "count": 1},
    ]


def test_aggregate_cloud_keeps_the_top_n():
    tagged = [[f"Tag{i}" for i in range(25)]]
    assert [row["name"] for row in m.aggregate_cloud(tagged, top_n=3)] == ["Tag0", "Tag1", "Tag2"]


def test_the_radar_axes_are_the_trial_anchor_axes():
    """The trial's option A projects onto one anchor pair per axis the chart draws."""
    assert list(radar.ANCHORS) == list(m.AXES)


def test_nothing_in_analysis_embeds_any_more():
    """The legacy projection needed an embedding call per page load; tags need none."""
    assert not hasattr(m, "default_embedder")
    assert not hasattr(m, "get_anchor_vectors")


# --- option A, kept for the trial only (style_vocab/radar.py) ---------------------------------------


@pytest.mark.parametrize(
    ("value", "low", "high", "expected"),
    [
        pytest.param([0.0, 0.0], [0.0, 0.0], [1.0, 0.0], 0.0, id="low-anchor"),
        pytest.param([1.0, 0.0], [0.0, 0.0], [1.0, 0.0], 1.0, id="high-anchor"),
        pytest.param([1.0, 0.0], [0.0, 0.0], [2.0, 0.0], 0.5, id="midpoint"),
        pytest.param([-3.0, 0.0], [0.0, 0.0], [1.0, 0.0], 0.0, id="clamped-below"),
        pytest.param([5.0, 0.0], [0.0, 0.0], [1.0, 0.0], 1.0, id="clamped-above"),
        pytest.param([1.0, 1.0], [0.5, 0.5], [0.5, 0.5], None, id="degenerate-anchors"),
    ],
)
def test_score_axis_projects_onto_the_anchor_direction(value, low, high, expected):
    assert radar.score_axis(value, low, high) == expected


# --- per-author radars (GH #71) ---------------------------------------------------------------------


def _read(author: str, work: str, scores: dict[str, float] | None, *, author_id: str | None = None) -> m.AuthorRead:
    return m.AuthorRead(author_id=author_id or f"id-{author}", author=author, work_id=work, scores=scores)


_FULL = {"pace": 1.0, "density": 0.5, "humor": 0.0}
_READER = m.aggregate_radar([_FULL])


def _by_name(result: dict) -> dict[str, dict]:
    return {row["author"]: row for row in result["authors"]}


def test_a_single_author_reader_gets_the_aggregate_numbers_for_that_author():
    scores = [
        {"pace": 1.0, "density": 0.25, "humor": 0.0},
        {"pace": 0.0, "density": 0.75, "humor": 1 / 3},
        {"pace": 2 / 3, "density": 0.5, "humor": 1.0},
    ]
    reads = [_read("Le Guin", f"w{i}", s) for i, s in enumerate(scores)]
    reader = m.aggregate_radar(scores)

    row = m.author_radars(reads, reader)["authors"][0]

    assert row["scores"] == reader
    assert row["enough_data"] is True
    assert (row["work_count"], row["tagged_work_count"]) == (3, 3)
    assert row["axis_work_counts"] == {**dict.fromkeys(m.AXES, 0), "pace": 3, "density": 3, "humor": 3}


def test_scores_are_averaged_per_read_like_the_aggregate_so_a_reread_counts_twice():
    """The aggregate radar takes one vote per reading-history row; the per-author radar must
    use the same scoring or a single-author reader would see two different shapes."""
    reads = [_read("A", "w1", {"pace": 1.0}), _read("A", "w1", {"pace": 1.0}), _read("A", "w2", {"pace": 0.0})]
    reads += [_read("A", "w3", {"pace": 0.0})]
    reader = m.aggregate_radar([r.scores for r in reads])

    row = m.author_radars(reads, reader, min_tagged_works=1)["authors"][0]

    assert row["scores"]["pace"] == reader["pace"] == 0.5
    assert row["work_count"] == 3  # distinct works, not reads


def test_an_author_with_too_few_tagged_books_is_flagged_and_gets_no_shape():
    reads = [_read("Few", "w1", _FULL), _read("Few", "w2", _FULL), _read("Few", "w3", None)]

    row = m.author_radars(reads, _READER)["authors"][0]

    assert m.MIN_TAGGED_WORKS == 3
    assert row["enough_data"] is False
    assert row["scores"] is None  # never a misleading shape
    assert (row["work_count"], row["tagged_work_count"]) == (3, 2)


def test_a_tagged_book_with_no_scale_tag_is_not_style_data():
    reads = [_read("A", f"w{i}", _FULL) for i in range(2)] + [_read("A", "w2", {})]

    row = m.author_radars(reads, _READER)["authors"][0]

    assert (row["tagged_work_count"], row["enough_data"]) == (2, False)


def test_an_author_missing_an_axis_the_reader_shape_has_is_flagged():
    """The chart draws the reader's axes; an author with no value on one cannot be drawn
    without inventing a point."""
    reads = [_read("A", f"w{i}", {"pace": 1.0, "density": 0.5}) for i in range(3)]

    row = m.author_radars(reads, _READER)["authors"][0]

    assert row["enough_data"] is False
    assert row["scores"] is None
    assert row["tagged_work_count"] == 3


def test_top_n_by_distinct_works_then_name():
    reads = [_read("Two", f"t{i}", _FULL) for i in range(2)]
    reads += [_read("Three", f"h{i}", _FULL) for i in range(3)]
    reads += [_read("Alpha", f"a{i}", None) for i in range(2)]
    reads += [_read("Three", "h0", _FULL)] * 4  # rereads do not move an author up
    reads += [_read("One", "o", _FULL)]

    result = m.author_radars(reads, _READER, top_n=3)

    assert [row["author"] for row in result["authors"]] == ["Three", "Alpha", "Two"]
    assert result["min_tagged_works"] == m.MIN_TAGGED_WORKS
    assert m.TOP_AUTHORS == 8


def test_two_authors_with_the_same_name_stay_apart():
    reads = [_read("Smith", f"a{i}", _FULL, author_id="a") for i in range(3)]
    reads += [_read("Smith", "b0", _FULL, author_id="b")]

    rows = m.author_radars(reads, _READER)["authors"]

    assert [(r["author_id"], r["work_count"]) for r in rows] == [("a", 3), ("b", 1)]


def test_a_co_written_book_counts_for_each_author():
    reads = [_read("A", f"w{i}", _FULL) for i in range(3)] + [_read("B", f"w{i}", _FULL) for i in range(3)]

    rows = _by_name(m.author_radars(reads, _READER))

    assert rows["A"]["scores"] == rows["B"]["scores"] == _READER


def test_no_reads_means_no_authors():
    assert m.author_radars([], m.aggregate_radar([])) == {
        "min_tagged_works": m.MIN_TAGGED_WORKS,
        "min_axis_works": m.MIN_AXIS_WORKS,
        "authors": [],
    }


# --- every drawn spoke needs its own three books (GH #267) ------------------------------------------
#
# Three books with any scale tag did not stop one book from setting a whole spoke: with
# Pace and Density on all three and Warmth on one, the author's Warmth point WAS that book's
# tag. Support is counted per spoke, in distinct books.

_WARM = {"pace": 0.5, "density": 0.5, "warmth": 1.0}
_PLAIN = {"pace": 0.5, "density": 0.5}


def _counts(**axes: int) -> dict[str, int]:
    return {**dict.fromkeys(m.AXES, 0), **axes}


def test_the_per_spoke_minimum_is_the_three_book_minimum():
    assert m.MIN_AXIS_WORKS == m.MIN_TAGGED_WORKS == 3


@pytest.mark.parametrize("warmth", [1.0, 0.0], ids=["the-one-book-is-intimate", "the-one-book-is-clinical"])
def test_a_spoke_one_book_would_set_is_never_drawn(warmth):
    """The issue's case. Support is 3 / 3 / 1: before, the overlay drew Warmth at that one
    book's value, and changing only that book's tag moved the spoke from rim to centre."""
    reads = [_read("Ada Writer", "w1", {**_PLAIN, "warmth": warmth})]
    reads += [_read("Ada Writer", "w2", _PLAIN), _read("Ada Writer", "w3", _PLAIN)]
    reader = m.aggregate_radar([r.scores for r in reads])
    assert [axis for axis, value in reader.items() if value is not None] == ["pace", "density", "warmth"]

    result = m.author_radars(reads, reader)

    assert (result["min_tagged_works"], result["min_axis_works"]) == (3, 3)
    assert result["authors"] == [
        {
            "author_id": "id-Ada Writer",
            "author": "Ada Writer",
            "work_count": 3,
            "tagged_work_count": 3,
            "axis_work_counts": _counts(pace=3, density=3, warmth=1),
            "enough_data": False,
            "scores": None,  # withheld whole: no spoke is drawn at zero, or at one book's value
        }
    ]


@pytest.mark.parametrize(
    ("rereads_of_the_warm_book", "warm_books", "expected_support"),
    [
        pytest.param(3, 1, 1, id="one-warm-book-read-three-times-more"),
        pytest.param(5, 2, 2, id="two-warm-books-one-read-five-times-more"),
    ],
)
def test_rereads_do_not_add_support_to_a_spoke(rereads_of_the_warm_book, warm_books, expected_support):
    """Four reads of the one Warmth-tagged book are still one book's evidence."""
    reads = [_read("Ada Writer", f"w{i}", _WARM if i < warm_books else _PLAIN) for i in range(4)]
    reads += [_read("Ada Writer", "w0", _WARM)] * rereads_of_the_warm_book
    reader = m.aggregate_radar([r.scores for r in reads])

    row = m.author_radars(reads, reader)["authors"][0]

    assert row["axis_work_counts"] == _counts(pace=4, density=4, warmth=expected_support)
    assert (row["work_count"], row["tagged_work_count"]) == (4, 4)
    assert (row["enough_data"], row["scores"]) == (False, None)


def test_with_three_books_on_every_drawn_spoke_the_shape_is_drawn_from_read_weighted_means():
    """The control. Support is counted in books; the point itself stays a mean over reads,
    like the reader's own shape, so the reread still counts twice in the mean."""
    reads = [_read("Ada Writer", "w1", {"pace": 1.0, "density": 0.5, "warmth": 1.0})] * 2  # read twice
    reads += [_read("Ada Writer", "w2", {"pace": 0.0, "density": 0.5, "warmth": 0.0})]
    reads += [_read("Ada Writer", "w3", {"pace": 0.0, "density": 0.5, "warmth": 0.25})]
    reads += [_read("Ada Writer", "w4", {"pace": 0.0, "density": 0.5})]  # a fourth book, no Warmth tag
    reader = m.aggregate_radar([r.scores for r in reads])

    row = m.author_radars(reads, reader)["authors"][0]

    assert row["axis_work_counts"] == _counts(pace=4, density=4, warmth=3)
    assert row["enough_data"] is True
    assert row["scores"] == reader
    assert row["scores"]["pace"] == pytest.approx(2 / 5)  # five reads, the reread twice
    assert row["scores"]["warmth"] == pytest.approx((1.0 + 1.0 + 0.0 + 0.25) / 4)
    assert row["scores"]["density"] == 0.5
    assert all(row["scores"][axis] is None for axis in m.AXES if axis not in ("pace", "density", "warmth"))


@pytest.mark.parametrize(("books_on_the_spoke", "drawn"), [(0, False), (1, False), (2, False), (3, True), (5, True)])
def test_the_shape_is_drawn_only_from_the_minimum_on_every_drawn_spoke(books_on_the_spoke, drawn):
    reads = [_read("A", f"w{i}", _WARM if i < books_on_the_spoke else _PLAIN) for i in range(5)]
    reader = m.aggregate_radar([_WARM])  # the reader's shape draws Pace, Density and Warmth

    row = m.author_radars(reads, reader)["authors"][0]

    assert row["axis_work_counts"]["warmth"] == books_on_the_spoke
    assert row["enough_data"] is drawn
    assert (row["scores"] is not None) is drawn


def test_a_thin_spoke_the_chart_does_not_draw_does_not_withhold_the_shape():
    """Only the reader's axes are drawn, so a spoke outside them cannot mislead."""
    reads = [_read("A", "w0", _WARM)] + [_read("A", f"w{i}", _PLAIN) for i in range(1, 4)]
    reader = m.aggregate_radar([_PLAIN])  # no Warmth on the reader's shape

    row = m.author_radars(reads, reader)["authors"][0]

    assert row["axis_work_counts"] == _counts(pace=4, density=4, warmth=1)
    assert row["enough_data"] is True
    assert row["scores"]["pace"] == 0.5


def test_the_per_spoke_minimum_can_be_set_apart_from_the_book_minimum():
    reads = [_read("A", "w0", _WARM)] + [_read("A", f"w{i}", _PLAIN) for i in range(1, 3)]
    reader = m.aggregate_radar([_WARM])

    strict = m.author_radars(reads, reader)
    loose = m.author_radars(reads, reader, min_axis_works=1)

    assert strict["authors"][0]["enough_data"] is False
    assert (loose["min_tagged_works"], loose["min_axis_works"]) == (3, 1)
    assert loose["authors"][0]["enough_data"] is True
    assert loose["authors"][0]["scores"]["warmth"] == 1.0
