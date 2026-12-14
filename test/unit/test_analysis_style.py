"""The Analysis radar and style cloud aggregate tagged works only (GH #13, #72; ADR-086)."""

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
