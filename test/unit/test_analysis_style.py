from dataclasses import dataclass

import pytest

from agentic_librarian.api import analysis_style as m


@pytest.fixture(autouse=True)
def clear_anchor_cache():
    m._anchor_cache.clear()
    yield
    m._anchor_cache.clear()


def test_score_axis_low_anchor_is_zero():
    low = [0.0, 0.0]
    high = [1.0, 0.0]
    assert m.score_axis(low, low, high) == 0.0


def test_score_axis_high_anchor_is_one():
    low = [0.0, 0.0]
    high = [1.0, 0.0]
    assert m.score_axis(high, low, high) == 1.0


def test_score_axis_midpoint_is_half():
    low = [0.0, 0.0]
    high = [2.0, 0.0]
    assert m.score_axis([1.0, 0.0], low, high) == 0.5


def test_score_axis_clamps_below_zero_and_above_one():
    low = [0.0, 0.0]
    high = [1.0, 0.0]
    assert m.score_axis([-3.0, 0.0], low, high) == 0.0
    assert m.score_axis([5.0, 0.0], low, high) == 1.0


def test_score_axis_degenerate_anchor_returns_none():
    assert m.score_axis([1.0, 1.0], [0.5, 0.5], [0.5, 0.5]) is None


@dataclass
class _Style:
    name: str
    embedding: list[float] | None


def _fake_embed_factory():
    """Embed anchors so 'high'/'more' phrases map near [1,0] and 'low' near [0,0]."""

    def embed(text: str) -> list[float]:
        hot = any(
            w in text
            for w in (
                "fast",
                "dense",
                "heavy",
                "interior",
                "comedic",
                "intimate",
                "archaic",
                "immersive",
            )
        )
        return [1.0, 0.0] if hot else [0.0, 0.0]

    return embed


def test_aggregate_radar_averages_scored_axes():
    embed = _fake_embed_factory()
    fast = _Style("fast-paced", [1.0, 0.0])  # near high anchor -> ~1
    slow = _Style("slow-burn", [0.0, 0.0])  # near low anchor  -> ~0
    maps = [{"pacing": fast}, {"pacing": slow}]
    radar = m.aggregate_radar(maps, embed)
    assert radar["pace"] == 0.5  # mean of 1 and 0
    assert radar["humor"] is None  # no data on this axis


def test_aggregate_radar_no_embedder_is_all_none():
    fast = _Style("fast-paced", [1.0, 0.0])
    radar = m.aggregate_radar([{"pacing": fast}], None)
    assert set(radar) == set(m.AXES)
    assert all(v is None for v in radar.values())


def test_aggregate_radar_skips_styles_without_embedding():
    embed = _fake_embed_factory()
    radar = m.aggregate_radar([{"pacing": _Style("fast-paced", None)}], embed)
    assert radar["pace"] is None


def test_aggregate_radar_degrades_to_null_when_embedder_raises():
    # A bad/invalid API key (or quota/network failure) makes anchor embedding raise;
    # the radar must degrade to all-null instead of propagating a 500 (spec degrade path).
    def boom(_text):
        raise RuntimeError("API key not valid")

    radar = m.aggregate_radar([{"pacing": _Style("fast-paced", [1.0, 0.0])}], boom)
    assert set(radar) == set(m.AXES)
    assert all(v is None for v in radar.values())


def test_aggregate_cloud_counts_titlecased_nominal_styles():
    maps = [
        {"tone": _Style("atmospheric", None), "perspective": _Style("first person", None)},
        {"tone": _Style("ATMOSPHERIC", None)},  # merges case-insensitively after titlecase
        {"pacing": _Style("fast-paced", None)},  # radar attr -> NOT in cloud
    ]
    cloud = m.aggregate_cloud(maps)
    counts = {row["name"]: row["count"] for row in cloud}
    assert counts == {"Atmospheric": 2, "First Person": 1}


# --- tagged works (GH #72): scale position for the radar, every tag for the cloud --------------


@pytest.mark.parametrize(
    ("tagged_scores", "expected_pace", "expected_humor"),
    [
        pytest.param([{"pace": 1.0}], 1.0, None, id="one-tagged-work"),
        pytest.param([{"pace": 1.0}, {"pace": 0.0, "humor": 1 / 3}], 0.5, 1 / 3, id="mean-over-tagged-works"),
        pytest.param([{"pace": 1.0}, {}], 1.0, None, id="a-work-with-no-scale-tag-does-not-count"),
        pytest.param([{"not_an_axis": 1.0}], None, None, id="unknown-axis-ignored"),
    ],
)
def test_aggregate_radar_scores_tagged_works_without_an_embedder(tagged_scores, expected_pace, expected_humor):
    radar = m.aggregate_radar([], None, tagged_scores)
    assert set(radar) == set(m.AXES)
    assert radar["pace"] == expected_pace
    assert radar["humor"] == expected_humor


def test_aggregate_radar_averages_tagged_and_untagged_works_one_vote_each():
    embed = _fake_embed_factory()
    untagged = [{"pacing": _Style("slow-burn", [0.0, 0.0])}, {"pacing": _Style("slow", [0.0, 0.0])}]
    radar = m.aggregate_radar(untagged, embed, [{"pace": 1.0}])
    assert radar["pace"] == pytest.approx(1 / 3)  # two untagged at 0, one tagged at 1


def test_aggregate_radar_keeps_the_tagged_share_when_the_embedder_fails():
    def boom(_text):
        raise RuntimeError("API key not valid")

    radar = m.aggregate_radar([{"pacing": _Style("slow-burn", [0.0, 0.0])}], boom, [{"pace": 1.0, "warmth": 0.25}])
    assert radar["pace"] == 1.0 and radar["warmth"] == 0.25
    assert radar["humor"] is None


def test_aggregate_radar_with_no_tagged_work_is_the_legacy_result():
    embed = _fake_embed_factory()
    maps = [{"pacing": _Style("fast-paced", [1.0, 0.0])}, {"pacing": _Style("slow-burn", [0.0, 0.0])}]
    assert m.aggregate_radar(maps, embed, []) == m.aggregate_radar(maps, embed)


def test_aggregate_cloud_counts_every_tag_of_a_tagged_work_as_spelled():
    maps = [{"tone": _Style("atmospheric", None), "perspective": _Style("single pov", None)}]
    tagged = [["Atmospheric", "Dark", "Single POV", "Third-Person Limited"], ["Dark"]]
    counts = {row["name"]: row["count"] for row in m.aggregate_cloud(maps, tagged_names=tagged)}
    assert counts == {
        "Atmospheric": 2,  # a legacy value and a tag with one spelling are one word
        "Dark": 2,
        "Single POV": 1,  # a tag is not title-cased
        "Single Pov": 1,  # the legacy value is, as before
        "Third-Person Limited": 1,
    }


def test_aggregate_cloud_with_no_tagged_work_is_the_legacy_result():
    maps = [{"tone": _Style("atmospheric", None)}, {"tone": _Style("ATMOSPHERIC", None)}]
    assert m.aggregate_cloud(maps, tagged_names=[]) == m.aggregate_cloud(maps) == [{"name": "Atmospheric", "count": 2}]
