"""Pitch routes (GH #163): Not for me and its Undo on a book row under a chat reply.

Thin handlers over pitches/service.py, which owns the rules. Identity comes from the auth
context and every lookup is scoped to user.id (ADR-048): another reader's pitch id is a 404.

Neither route calls a model, writes a `messages` row or writes reading history, so a tap
never costs a chat turn. (Save is POST /to-read with a pitch id, in api/to_read.py.)

Error bodies carry a plain-string `detail` the frontend shows as-is."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.pitches import service

router = APIRouter()
db_manager = DatabaseManager()

PITCH_NOT_FOUND_DETAIL = "That recommendation could not be found."
ON_LIST_DETAIL = "That book is on your To Read list."


def set_db_manager(new_manager: DatabaseManager) -> None:
    """Override the module db_manager (tests / the shared-pool lifespan) — mcp/server.py pattern."""
    global db_manager
    db_manager = new_manager


def _verdict(user_id: UUID, pitch_id: UUID, change) -> dict:
    """Run one verdict change and return the row's live state afterwards. A refusal raises
    inside the session context, so nothing is committed."""
    with db_manager.get_session() as session:
        try:
            pitch = change(session)
        except service.PitchNotFound as e:
            raise HTTPException(status_code=404, detail=PITCH_NOT_FOUND_DETAIL) from e
        except service.PitchOnList as e:
            raise HTTPException(status_code=409, detail=ON_LIST_DETAIL) from e
        # Only the state is answered, so the row's history lookup is skipped (history={}).
        return {"pitch_id": str(pitch_id), "state": service.rec_item(session, pitch, history={})["state"]}


@router.post("/pitches/{pitch_id}/dismiss")
def dismiss(pitch_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """Not for me. 409 when the book is on the reader's list (the row should show that
    instead); a second tap is a 200."""
    return _verdict(user.id, pitch_id, lambda s: service.dismiss(s, user_id=user.id, pitch_id=pitch_id))


@router.post("/pitches/{pitch_id}/undismiss")
def undismiss(pitch_id: UUID, user: AuthenticatedUser = Depends(get_current_user)):  # noqa: B008
    """Undo a Not for me. `state` is whatever is true of the book now."""
    return _verdict(user.id, pitch_id, lambda s: service.undismiss(s, user_id=user.id, pitch_id=pitch_id))
