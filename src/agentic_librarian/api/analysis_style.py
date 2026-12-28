"""Style aggregation for the Analysis radar and style cloud (GH #13, #72; ADR-077, ADR-087).

A read work's radar scores come from its scale tags (step / (steps - 1), no embedding;
`style_vocab/reads.radar_axis_scores`) and its cloud entries are the tags of the cloud
fields as spelled (`style_vocab/reads.cloud_tag_names`). An untagged work contributes
nothing. The per-author comparison (GH #71) is the same mean, taken over one author's reads. Until ADR-087 an untagged work was scored by projecting the embedding of its legacy
free-text style onto an anchor pair per axis; that method and its embedding call are gone
(the anchors survive in `style_vocab/radar.py`, for the trial's old-against-new column).
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass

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


TOP_AUTHORS = 8
"""How many of the reader's most-read authors the comparison offers: enough for a choice of
two or three with usable data, few enough to scan on a phone."""

MIN_TAGGED_WORKS = 3
"""Distinct books with a scale tag an author needs before their shape is drawn. A radar
point is a mean of scale steps, so with one book the "author's" shape is that book's tags,
and with two a single outlier moves every point halfway. From three on, no one book sets
more than a third of any point (rereads aside), which is the least that reads as how an
author tends to write rather than how one book is tagged."""

MIN_AXIS_WORKS = MIN_TAGGED_WORKS
"""Distinct books with a tag on ONE scale an author needs before that spoke is drawn: the
three-book rule above, applied to each spoke by itself (GH #267). Three books with some scale
tag do not mean three books on every scale: a work can lack a tag in a scale field, and then
one book would set that spoke alone. The two minimums are one number on purpose; the reason
for three is the same."""


@dataclass(frozen=True)
class AuthorRead:
    """One reading-history row as seen from one of its work's authors.

    Attributes:
        author_id: The author's id, so two authors sharing a name stay apart.
        author: The author's name, as the chart shows it.
        work_id: The work read.
        scores: The work's radar scores (`radar_axis_scores`); None when the work is untagged.
    """

    author_id: str
    author: str
    work_id: Hashable
    scores: Mapping[str, float] | None


def author_radars(
    reads: Iterable[AuthorRead],
    reader_radar: Mapping[str, float | None],
    top_n: int = TOP_AUTHORS,
    min_tagged_works: int = MIN_TAGGED_WORKS,
    min_axis_works: int = MIN_AXIS_WORKS,
) -> dict:
    """Radar scores per author for the reader's most-read authors (GH #71).

    Each author's scores are `aggregate_radar` over that author's reads only, so they are on
    the same axes and scale as the reader's own shape, and a reader of one author whose
    every drawn spoke has enough books sees the same numbers twice.

    Support is counted in distinct books, per spoke (GH #267): a reread adds a vote to the
    mean, as it does in the reader's own shape, but no evidence about the author. A shape is
    drawn whole or not at all, so a thin spoke is never shown beside well-supported ones as
    if it were one of them, and a spoke with no books is never drawn at zero.

    Args:
        reads: One entry per (reading-history row, author of its work).
        reader_radar: The reader's aggregate radar; the axes the chart draws.
        top_n: How many authors to return.
        min_tagged_works: Fewest distinct books with radar scores for a drawable shape.
        min_axis_works: Fewest distinct books with a score on an axis, for every axis the
            chart draws.

    Returns:
        ``{"min_tagged_works": n, "min_axis_works": m, "authors": [...]}``, authors by
        distinct works read (most first), then name. An author's ``axis_work_counts`` is the
        number of distinct books behind each axis, drawn or not. Their ``scores`` is None,
        and ``enough_data`` False, when fewer than ``min_tagged_works`` of their books carry
        a scale tag or when fewer than ``min_axis_works`` of them have a score on an axis
        the reader's shape has.
    """
    by_author: dict[str, list[AuthorRead]] = {}
    for read in reads:
        by_author.setdefault(read.author_id, []).append(read)
    drawn_axes = [axis for axis, value in reader_radar.items() if value is not None]

    rows = []
    for author_id, author_reads in by_author.items():
        styled = [(r.work_id, r.scores) for r in author_reads if r.scores]
        radar = aggregate_radar([scores for _, scores in styled])
        tagged_work_count = len({work_id for work_id, _ in styled})
        works_by_axis: dict[str, set[Hashable]] = {axis: set() for axis in AXES}
        for work_id, scores in styled:
            for axis in scores:
                if axis in works_by_axis:
                    works_by_axis[axis].add(work_id)
        axis_work_counts = {axis: len(works) for axis, works in works_by_axis.items()}
        enough = tagged_work_count >= min_tagged_works and all(
            axis_work_counts[axis] >= min_axis_works for axis in drawn_axes
        )
        rows.append(
            {
                "author_id": author_id,
                "author": author_reads[0].author,
                "work_count": len({r.work_id for r in author_reads}),
                "tagged_work_count": tagged_work_count,
                "axis_work_counts": axis_work_counts,
                "enough_data": enough,
                "scores": radar if enough else None,
            }
        )
    rows.sort(key=lambda row: (-row["work_count"], row["author"].casefold(), row["author_id"]))
    return {"min_tagged_works": min_tagged_works, "min_axis_works": min_axis_works, "authors": rows[:top_n]}


def aggregate_cloud(tagged_names: Sequence[Sequence[str]], top_n: int = 20) -> list[dict]:
    """How often each cloud tag occurs across the reader's tagged works, most common first.
    A tag is already canonical, so it is counted as spelled (title-casing would turn
    "Single POV" into "Single Pov")."""
    counter: Counter[str] = Counter()
    for names in tagged_names:
        counter.update(names)
    return [{"name": name, "count": count} for name, count in counter.most_common(top_n)]
