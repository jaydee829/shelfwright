"""Deterministic fake embeddings for the style reader tests (GH #72).

This module also held a legacy-only catalog and the recording of what every reader returned
for it before the readers learned about tags. ADR-087 retired the legacy fallback, so that
baseline no longer describes the code and was removed with it; the embedders stay.

No model is called: `fake_embed` is built from SHA-256 so every platform gets the same vectors.
"""

from __future__ import annotations

import hashlib
import math

DIMENSIONS = 1536


def _normalised(values: list[float]) -> list[float]:
    norm = math.sqrt(math.fsum(v * v for v in values))
    return [v / norm for v in values]


def fake_embed(text: str) -> list[float]:
    """A deterministic unit vector for a text; two different texts are close to orthogonal."""
    raw: list[float] = []
    block = 0
    while len(raw) < DIMENSIONS:
        digest = hashlib.sha256(f"{text}|{block}".encode()).digest()
        raw.extend((byte - 127.5) / 127.5 for byte in digest)
        block += 1
    return _normalised(raw[:DIMENSIONS])


def near(text: str, cosine: float, salt: str) -> list[float]:
    """A unit vector whose cosine similarity to `fake_embed(text)` is `cosine`."""
    base = fake_embed(text)
    other = fake_embed(salt)
    along = math.fsum(o * b for o, b in zip(other, base, strict=True))
    perpendicular = _normalised([o - along * b for o, b in zip(other, base, strict=True)])
    side = math.sqrt(1.0 - cosine * cosine)
    return [cosine * b + side * p for b, p in zip(base, perpendicular, strict=True)]
