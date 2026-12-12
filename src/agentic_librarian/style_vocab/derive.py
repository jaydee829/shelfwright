"""Author style profiles: a scouted career-wide view blended with the author's tagged works.

The rule (``blend_author_profile``). Every author has one directly scouted profile
(research + classify, same vocabulary). The effective profile treats that scouted profile
as a prior worth ``PRIOR_WORKS`` virtual works and blends it with the real ones:

* scale fields: the median over the works' positions plus the scouted position counted
  ``PRIOR_WORKS`` times;
* tags fields: a tag's share is (works carrying it + ``PRIOR_WORKS`` if the scouted profile
  has it) / (works + ``PRIOR_WORKS``), kept at ``DEFAULT_SHARE`` or more.

A one-book author is therefore mostly the scouted view, and by five or six books the
catalog dominates, with no cliff. The scouted profile and the works' tags are stored
separately, so the blend can be recomputed when a work's tags change and the two compared.

Median tie rule: with an even count the median falls between two positions, and the LOWER
of the two middle positions is used, so the result is always a real scale step.

The alternative (``author_profile``): no blend; use the works-only profile, and swap in the
scouted one while the author has fewer than ``THIN_BELOW`` tagged works. Kept for
comparison; it has a cliff at the third work.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

DEFAULT_SHARE = 0.5
DEFAULT_MIN_WORKS = 2
THIN_BELOW = 3
# The scouted profile counts as this many works in the blend.
PRIOR_WORKS = 2
# Scouted and works-only disagree "a lot" at this many scale steps apart.
DIVERGENT_STEPS = 2


@dataclass(frozen=True)
class AuthorProfile:
    """An author's effective style profile.

    Attributes:
        tags: Field name to tags.
        source: ``derived`` (from the works) or ``scouted`` (the stand-in for a thin author).
        thin: True when the author has fewer than ``THIN_BELOW`` tagged works. A thin
            profile with source ``derived`` means no usable scouted profile existed.
        tagged_works: How many of the author's works carry at least one approved tag.
    """

    tags: dict[str, list[str]]
    source: str
    thin: bool
    tagged_works: int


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


def author_profile(
    work_tags: Sequence[Mapping[str, Sequence[str]]],
    scouted: Mapping[str, Sequence[str]] | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    share: float = DEFAULT_SHARE,
    min_works: int = DEFAULT_MIN_WORKS,
    thin_below: int = THIN_BELOW,
) -> AuthorProfile:
    """The profile to use for an author, and where it came from.

    Args:
        work_tags: Approved tags per work, one mapping per work by the author.
        scouted: A directly scouted profile for the author, if one exists.
        vocabulary: Fields and scales.
        share: See ``derive_author_profile``.
        min_works: See ``derive_author_profile``.
        thin_below: Fewer tagged works than this makes the derived profile thin.

    Returns:
        The derived profile when the author has enough tagged works; otherwise the scouted
        profile when it has any tag; otherwise the thin derived profile.
    """
    tagged = _tagged(work_tags, vocabulary)
    derived = derive_author_profile(tagged, vocabulary, share, min_works)
    thin = len(tagged) < thin_below
    if thin and scouted and any(scouted.values()):
        fields = vocabulary.fields_for(Entity.AUTHOR)
        return AuthorProfile({f.name: list(scouted.get(f.name, [])) for f in fields}, "scouted", True, len(tagged))
    return AuthorProfile(derived, "derived", thin, len(tagged))


def _tagged(
    work_tags: Sequence[Mapping[str, Sequence[str]]], vocabulary: Vocabulary
) -> list[Mapping[str, Sequence[str]]]:
    names = [f.name for f in vocabulary.fields_for(Entity.AUTHOR)]
    return [tags for tags in work_tags if any(tags.get(name) for name in names)]


def blend_author_profile(
    work_tags: Sequence[Mapping[str, Sequence[str]]],
    scouted: Mapping[str, Sequence[str]] | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    prior_works: int = PRIOR_WORKS,
    share: float = DEFAULT_SHARE,
) -> dict[str, list[str]]:
    """Blend an author's scouted profile with the tags on their works.

    Args:
        work_tags: Approved tags per work, one mapping per work by the author. Works with
            no tag at all are ignored.
        scouted: The author's directly scouted profile; None gives the works-only profile.
        vocabulary: Fields and scales.
        prior_works: How many works the scouted profile counts as.
        share: Minimum blended share for a tags-field tag.

    Returns:
        Field name to tags, for every author field.
    """
    works = _tagged(work_tags, vocabulary)
    weight = prior_works if scouted else 0
    scouted = scouted or {}
    profile: dict[str, list[str]] = {}
    for style_field in vocabulary.fields_for(Entity.AUTHOR):
        approved = style_field.approved_names
        prior = [t for t in scouted.get(style_field.name, []) if t in approved]
        if style_field.is_scale:
            positions = [
                pos
                for tags in works
                for pos in [style_field.position(next(iter(tags.get(style_field.name, [])), ""))]
                if pos is not None
            ]
            if prior:
                positions.extend([style_field.position(prior[0])] * weight)
            profile[style_field.name] = [approved[lower_median(positions)]] if positions else []
            continue
        total = len(works) + weight
        counts: Counter[str] = Counter()
        for tags in works:
            counts.update(set(tags.get(style_field.name, [])) & set(approved))
        for tag in prior:
            counts[tag] += weight
        kept = [name for name in approved if total and counts[name] / total >= share]
        kept.sort(key=lambda name, counts=counts, approved=approved: (-counts[name], approved.index(name)))
        profile[style_field.name] = kept[: style_field.max_tags]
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
            row["divergent"] = row["step_distance"] is not None and row["step_distance"] >= DIVERGENT_STEPS
        else:
            row["jaccard"] = jaccard(d, s)
            row["divergent"] = bool(d) and bool(s) and not set(d) & set(s)
        out[style_field.name] = row
    return out
