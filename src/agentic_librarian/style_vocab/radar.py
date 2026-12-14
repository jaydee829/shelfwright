"""Radar scores for the style scales.

The design is B: a scale tag's score is its index divided by (steps - 1), evenly spaced,
with no embedding anywhere. The trial measured option C (calibrating each tag by embedding
projection) and it put steps out of order on three of the eight axes, so C was dropped.

A, the method the Analysis radar used for legacy free-text styles until ADR-087 (project the
embedding of the stored text onto the axis's anchor pair), is kept here only so the trial can
show old against new from the stored text in its sample file. Nothing in the application
calls it.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping

from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

Embedder = Callable[[str], list[float]]
AnchorVectors = dict[str, tuple[list[float], list[float]]]

# Option A's bipolar anchor phrases per axis: (low pole, high pole). High = the "more" end.
ANCHORS: dict[str, tuple[str, str]] = {
    "pace": ("slow-burn, languid, meandering pace", "breakneck, fast-paced, propulsive pace"),
    "density": ("spare, minimalist, sparse prose", "dense, ornate, flowery prose"),
    "depth": ("light, breezy entertainment", "heavy, philosophical, weighty themes"),
    "inner_focus": ("external, plot-driven, action-focused", "deeply introspective, interior character thoughts"),
    "humor": ("serious, humorless, grave", "constantly comedic, funny, humorous"),
    "warmth": ("clinical, detached, emotionally cold", "intimate, warm, emotionally close"),
    "lexicon": ("plain, simple, accessible vocabulary", "archaic, academic, specialized vocabulary"),
    "world_building": ("minimal, sparse world-building", "immersive, richly detailed world-building"),
}


def _dot(a: list[float], b: list[float]) -> float:
    return math.fsum(x * y for x, y in zip(a, b, strict=False))


def score_axis(value_vec: list[float], low_vec: list[float], high_vec: list[float]) -> float | None:
    """Project ``value_vec`` onto the low->high direction: low -> 0, high -> 1, clamped.
    None when the anchors are identical (the axis is undefined)."""
    direction = [h - lo for h, lo in zip(high_vec, low_vec, strict=False)]
    denom = _dot(direction, direction)
    if denom == 0.0:
        return None
    offset = [v - lo for v, lo in zip(value_vec, low_vec, strict=False)]
    t = _dot(offset, direction) / denom
    return max(0.0, min(1.0, t))


def radar_fields(vocabulary: Vocabulary = SEED_VOCABULARY) -> tuple[StyleField, ...]:
    """The work scale fields that feed a radar axis."""
    return tuple(f for f in vocabulary.fields_for(Entity.WORK) if f.radar_axis)


def embed_anchors(embed: Embedder) -> AnchorVectors:
    """Embed every axis's (low, high) anchor pair. Sixteen embedding calls."""
    return {axis: (embed(low), embed(high)) for axis, (low, high) in ANCHORS.items()}


def score_position(tags: Mapping[str, list[str]], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, float | None]:
    """Option B for one work: field name to position score."""
    out: dict[str, float | None] = {}
    for style_field in radar_fields(vocabulary):
        value = tags.get(style_field.name) or []
        out[style_field.name] = style_field.position_score(value[0]) if value else None
    return out


def score_projection(
    old_text: Mapping[str, str],
    embed: Embedder,
    anchors: AnchorVectors,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, float | None]:
    """Option A for one work: embed the old stored text per field and project it."""
    out: dict[str, float | None] = {}
    for style_field in radar_fields(vocabulary):
        text = (old_text.get(style_field.name) or "").strip()
        if not text:
            out[style_field.name] = None
            continue
        low, high = anchors[style_field.radar_axis]
        out[style_field.name] = score_axis(embed(text), low, high)
    return out
