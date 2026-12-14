"""Style aggregation for the Analysis radar and style cloud (GH #13, #72; ADR-077, ADR-086).

A read work's radar scores come from its scale tags (step / (steps - 1), no embedding;
`style_vocab/reads.radar_axis_scores`) and its cloud entries are the tags of the cloud
fields as spelled (`style_vocab/reads.cloud_tag_names`). An untagged work contributes
nothing. Until ADR-086 an untagged work was scored by projecting the embedding of its legacy
free-text style onto an anchor pair per axis; that method and its embedding call are gone
(the anchors survive in `style_vocab/radar.py`, for the trial's old-against-new column).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence

# Fixed display order of the radar axes: the keys of `style_radar`, which the frontend draws.
AXES: tuple[str, ...] = (
    "pace",
    "density",
    "depth",
    "inner_focus",
    "humor",
    "warmth",
    "lexicon",
    "world_building",
)


def aggregate_radar(tagged_scores: Sequence[Mapping[str, float]]) -> dict[str, float | None]:
    """Mean 0-1 score per axis across the reader's tagged works, one vote per work per axis.
    None for an axis no read work has a tag on (the chart hides an all-null radar)."""
    scores: dict[str, list[float]] = {axis: [] for axis in AXES}
    for work_scores in tagged_scores:
        for axis, value in work_scores.items():
            if axis in scores:
                scores[axis].append(value)
    return {axis: (math.fsum(v) / len(v) if v else None) for axis, v in scores.items()}


def aggregate_cloud(tagged_names: Sequence[Sequence[str]], top_n: int = 20) -> list[dict]:
    """How often each cloud tag occurs across the reader's tagged works, most common first.
    A tag is already canonical, so it is counted as spelled (title-casing would turn
    "Single POV" into "Single Pov")."""
    counter: Counter[str] = Counter()
    for names in tagged_names:
        counter.update(names)
    return [{"name": name, "count": count} for name, count in counter.most_common(top_n)]
