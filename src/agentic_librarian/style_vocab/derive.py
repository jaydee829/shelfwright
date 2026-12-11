"""Derive an author's style profile from the tags on their works (no author scout).

Scale fields take the median position across the author's works. Tie rule: with an even
number of works the median falls between two positions, and the LOWER of the two middle
positions is used, so the result is always a real scale step and never an average of two.

Tags fields keep the tags that appear on a clear share of the author's works.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence

from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

DEFAULT_SHARE = 0.5
DEFAULT_MIN_WORKS = 2


def lower_median(values: Sequence[int]) -> int:
    """Median of ``values``; for an even count, the lower of the two middle values."""
    if not values:
        raise ValueError("median of no values")
    ordered = sorted(values)
    return ordered[(len(ordered) - 1) // 2]


def _derive_scale(style_field: StyleField, work_tags: Sequence[Mapping[str, Sequence[str]]]) -> list[str]:
    positions = [
        pos
        for tags in work_tags
        for pos in [style_field.position(next(iter(tags.get(style_field.name, [])), ""))]
        if pos is not None
    ]
    if not positions:
        return []
    return [style_field.approved_names[lower_median(positions)]]


def _derive_tags(
    style_field: StyleField,
    work_tags: Sequence[Mapping[str, Sequence[str]]],
    share: float,
    min_works: int,
) -> list[str]:
    approved = style_field.approved_names
    counts: Counter[str] = Counter()
    for tags in work_tags:
        counts.update(set(tags.get(style_field.name, [])) & set(approved))
    # The denominator is every work, not only works that answered this field: a tag on two
    # of an author's ten books is not typical of the author just because eight left it empty.
    needed = max(min_works, math.ceil(share * len(work_tags)))
    kept = [name for name in approved if counts[name] >= needed]
    kept.sort(key=lambda name: (-counts[name], approved.index(name)))
    return kept[: style_field.max_tags]


def derive_author_profile(
    work_tags: Sequence[Mapping[str, Sequence[str]]],
    vocabulary: Vocabulary = SEED_VOCABULARY,
    share: float = DEFAULT_SHARE,
    min_works: int = DEFAULT_MIN_WORKS,
) -> dict[str, list[str]]:
    """Derive an author profile from their works' approved tags.

    Args:
        work_tags: One mapping of field name to approved tags per work by the author.
        vocabulary: Fields and scales.
        share: A tag is kept when at least this share of the author's works carry it.
        min_works: And at least this many works carry it.

    Returns:
        Field name to tags, for every author field. A scale field holds zero or one tag.
    """
    profile: dict[str, list[str]] = {}
    for style_field in vocabulary.fields_for(Entity.AUTHOR):
        if style_field.is_scale:
            profile[style_field.name] = _derive_scale(style_field, work_tags)
        else:
            profile[style_field.name] = _derive_tags(style_field, work_tags, share, min_works)
    return profile


def jaccard(a: Sequence[str], b: Sequence[str]) -> float | None:
    """Overlap of two tag sets in [0, 1]; None when both are empty."""
    sa, sb = set(a), set(b)
    if not sa and not sb:
        return None
    return len(sa & sb) / len(sa | sb)


def compare_profiles(
    derived: Mapping[str, Sequence[str]],
    scouted: Mapping[str, Sequence[str]],
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, dict]:
    """Field-by-field comparison of a derived and a directly scouted author profile.

    Returns:
        Per field: both values, ``match`` (identical sets), and either ``step_distance``
        (scale fields, None unless both sides have a value) or ``jaccard`` (tags fields).
    """
    out: dict[str, dict] = {}
    for style_field in vocabulary.fields_for(Entity.AUTHOR):
        d = list(derived.get(style_field.name, []))
        s = list(scouted.get(style_field.name, []))
        row: dict = {"derived": d, "scouted": s, "match": set(d) == set(s)}
        if style_field.is_scale:
            dp = style_field.position(d[0]) if d else None
            sp = style_field.position(s[0]) if s else None
            row["step_distance"] = abs(dp - sp) if dp is not None and sp is not None else None
        else:
            row["jaccard"] = jaccard(d, s)
        out[style_field.name] = row
    return out
