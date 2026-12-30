"""Pitch routes (GH #163): Not for me, its Undo and its optional reason (GH #372) on a book row under a chat reply.

Thin handlers over pitches/service.py, which owns the rules. Identity comes from the auth
context and every lookup is scoped to user.id (ADR-048): another reader's pitch id is a 404.

No route calls a model, writes a `messages` row or writes reading history, so a tap
never costs a chat turn. (Save is POST /to-read with a pitch id, in api/to_read.py.)

Error bodies carry a plain-string `detail` the frontend shows as-is."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service

router = APIRouter()
db_manager = DatabaseManager()

PITCH_NOT_FOUND_DETAIL = "That recommendation could not be found."
ON_LIST_DETAIL = "That book is on your To Read list."
NOT_DISMISSED_DETAIL = "That book is no longer marked Not for me."


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (tests / the shared-pool lifespan) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


class DismissReasonRequest(BaseModel):
    """Loosely typed on purpose (the FinishRequest pattern): `service.parse_reason` checks every field and answers
    with a sentence, where a typed model would answer with Pydantic's list.

    Attributes:
        reason: 'kind', 'one_thing' or 'read_elsewhere'.
        about: For 'one_thing' only: {"what": "trope" | "author" | "narrator" | "length", "name": ...}, one of the
            row's `reason_choices` or any story element, author or narrator of the book.
    """

    reason: Any = None
    about: Any = None


def _verdict(user_id: UUID, pitch_id: UUID, change) -> dict:
    """Run one change and return the row's live state afterwards: `state`, and for a row shown as Not for me its
    `reason` and the card's `reason_choices`. A refusal raises inside the session context, so nothing is committed."""
    with db_manager.get_session() as session:
        try:
            pitch = change(session)
        except service.PitchNotFound as e:
            raise HTTPException(status_code=404, detail=PITCH_NOT_FOUND_DETAIL) from e
        except service.PitchOnList as e:
            raise HTTPException(status_code=409, detail=ON_LIST_DETAIL) from e
        except service.PitchNotDismissed as e:
            raise HTTPException(status_code=409, detail=NOT_DISMISSED_DETAIL) from e
        except service.ReasonRefused as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        # The re-read mark is not answered, so the row's history lookup is skipped (history={}).
        item = service.rec_item(session, pitch, history={})
        return {
            "pitch_id": str(pitch_id),
            "state": item["state"],
            "reason": item["reason"],
            "reason_choices": item["reason_choices"],
        }


@router.post("/pitches/{pitch_id}/dismiss")
def dismiss(pitch_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """Not for me. 409 when the book is on the reader's list (the row should show that
    instead); a second tap is a 200 and keeps a reason already given."""
    return _verdict(user.id, pitch_id, lambda s: service.dismiss(s, user_id=user.id, pitch_id=pitch_id))


@router.post("/pitches/{pitch_id}/undismiss")
def undismiss(pitch_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """Undo a Not for me, and its reason with it. `state` is whatever is true of the book now."""
    return _verdict(user.id, pitch_id, lambda s: service.undismiss(s, user_id=user.id, pitch_id=pitch_id))


@router.post("/pitches/{pitch_id}/dismiss-reason")
def dismiss_reason(
    pitch_id: UUID,
    body: DismissReasonRequest,
    user: AuthenticatedUser = Depends(get_current_user),  # noqa: B008
):
    """Give or change the reason of a Not for me; a new one replaces the old. 409 when the row is no longer Not for
    me (an Undo, a Save or the Librarian came first); 422 for a reason the card does not offer or a thing that is not
    on the book. Nothing is stored on a refusal."""
    return _verdict(
        user.id,
        pitch_id,
        lambda s: service.set_dismiss_reason(
            s, user_id=user.id, pitch_id=pitch_id, reason=body.reason, about=body.about
        ),
    )
