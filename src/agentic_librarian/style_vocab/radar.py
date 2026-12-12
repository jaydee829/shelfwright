"""Radar scores for the style scales.

The design is B: a scale tag's score is its index divided by (steps - 1), evenly spaced,
with no embedding anywhere. The trial measured option C (calibrating each tag by embedding
projection) and it put steps out of order on three of the eight axes, so C was dropped.

A, today's method (project the embedding of the stored free text onto the axis's anchor
pair in ``api/analysis_style.py``), is kept here only so the trial can show old against new.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from agentic_librarian.api.analysis_style import ANCHORS, score_axis
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

Embedder = Callable[[str], list[float]]
AnchorVectors = dict[str, tuple[list[float], list[float]]]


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
