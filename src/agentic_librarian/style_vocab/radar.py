"""Three ways to turn a radar-axis style value into a 0-1 score, for comparison.

* A, today: project the embedding of the stored free text onto the axis's anchor pair.
* B, position: scale index divided by (steps - 1). No embedding anywhere.
* C, calibrated: project each scale tag's embedding ("field: Tag — definition") onto the
  same anchor pair ONCE, store the result with the tag, and read it at page load with no
  embedding call.

A and C reuse the anchors and the projection in ``api/analysis_style.py`` so the comparison
is against what the Analysis page really does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from agentic_librarian.api.analysis_style import ANCHORS, score_axis
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Tag, Vocabulary

Embedder = Callable[[str], list[float]]
AnchorVectors = dict[str, tuple[list[float], list[float]]]


def radar_fields(vocabulary: Vocabulary = SEED_VOCABULARY) -> tuple[StyleField, ...]:
    """The work scale fields that feed a radar axis."""
    return tuple(f for f in vocabulary.fields_for(Entity.WORK) if f.radar_axis)


def calibration_text(style_field: StyleField, tag: Tag) -> str:
    """The text embedded to calibrate a scale tag. Changing it invalidates stored positions."""
    return f"{style_field.name}: {tag.name} — {tag.definition}"


def embed_anchors(embed: Embedder) -> AnchorVectors:
    """Embed every axis's (low, high) anchor pair. Sixteen embedding calls."""
    return {axis: (embed(low), embed(high)) for axis, (low, high) in ANCHORS.items()}


def calibrate_scale_positions(
    embed: Embedder,
    anchors: AnchorVectors,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, dict[str, float | None]]:
    """Option C: one calibrated 0-1 position per scale tag, per radar field."""
    out: dict[str, dict[str, float | None]] = {}
    for style_field in radar_fields(vocabulary):
        low, high = anchors[style_field.radar_axis]
        out[style_field.name] = {
            tag.name: score_axis(embed(calibration_text(style_field, tag)), low, high)
            for tag in style_field.approved_tags
        }
    return out


def is_monotonic(positions: Mapping[str, float | None], style_field: StyleField) -> bool:
    """True when the calibrated positions rise strictly along the scale's own order.

    A calibration that puts "Brisk" below "Measured" contradicts the scale it calibrates.
    """
    values = [positions.get(name) for name in style_field.approved_names]
    if any(v is None for v in values):
        return False
    return all(a < b for a, b in zip(values, values[1:], strict=False))


def score_position(tags: Mapping[str, list[str]], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, float | None]:
    """Option B for one work: field name to position score."""
    out: dict[str, float | None] = {}
    for style_field in radar_fields(vocabulary):
        value = tags.get(style_field.name) or []
        out[style_field.name] = style_field.position_score(value[0]) if value else None
    return out


def score_calibrated(
    tags: Mapping[str, list[str]],
    calibration: Mapping[str, Mapping[str, float | None]],
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, float | None]:
    """Option C for one work: field name to the tag's stored calibrated position."""
    out: dict[str, float | None] = {}
    for style_field in radar_fields(vocabulary):
        value = tags.get(style_field.name) or []
        out[style_field.name] = calibration.get(style_field.name, {}).get(value[0]) if value else None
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
