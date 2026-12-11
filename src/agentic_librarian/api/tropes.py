"""Display order for a work's tropes, shared by every route that lists them."""

from __future__ import annotations


def ranked_tropes(work_tropes) -> list:
    """Real scout tropes (justified) outrank genre/mood slug fallbacks (justification is
    NULL, default relevance 1.0) — otherwise slugs crowd every display list (#70).
    The sort touches wt.trope.name for EVERY link: callers must eager-load
    WorkTrope.trope (every current call site does) or this becomes an N+1."""
    return sorted(work_tropes, key=lambda wt: (wt.justification is None, -wt.relevance_score, wt.trope.name.lower()))
