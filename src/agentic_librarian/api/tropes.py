"""Display order for a work's tropes, shared by every route that lists them."""

from __future__ import annotations

from agentic_librarian.db.models import TROPE_APPROVED


def ranked_tropes(work_tropes) -> list:
    """The work's APPROVED tropes in display order (GH #204: a proposed trope is invisible
    until the trope discriminator decides it, a rejected one for good).

    Real scout tropes (justified) outrank genre/mood slug fallbacks (justification is
    NULL, default relevance 1.0) — otherwise slugs crowd every display list (#70).
    The sort touches wt.trope.name for EVERY link: callers must eager-load
    WorkTrope.trope (every current call site does) or this becomes an N+1."""
    visible = [wt for wt in work_tropes if wt.trope.status == TROPE_APPROVED]
    return sorted(visible, key=lambda wt: (wt.justification is None, -wt.relevance_score, wt.trope.name.lower()))
