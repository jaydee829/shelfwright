"""A format a reader chooses gets its edition, and that edition gets its details (GH #304).

An edition made for a reader's format is created empty: no ISBN, pages, length, date or
narrators. The format-completion pass fills it (`two_phase.complete_edition`, the Cloud
Tasks target POST /internal/complete-edition). Before #304 only the history format edit
queued that pass, so an edition made by Start reading or by a logged read stayed empty.

The two halves, used by every path that can make such an edition:

- `ensure`, inside the caller's transaction: the (work, format) edition exists afterwards,
  and the caller learns whether this call created it. (`two_phase.add_read_event` needs the
  edition row itself and calls `get_or_create` directly; the rule is the same.)
- `request`, after that transaction has committed and its session is closed: queue the pass.

ORDER. The pass answers "missing" when it cannot see the edition, and no code queues it a
second time (a redelivery by Cloud Tasks is not counted on). Every caller therefore calls
`request` only below its `with db_manager.get_session()` block (or after the function that
owns the block has returned): `get_session` commits on a clean exit and raises when the
commit fails, so `request` runs only once the edition is committed, and with the session
closed (the enqueue is a network call; no pooled connection is held for it).

Only the action that created the edition queues its fill. An edition that already existed
is left alone, even when it is empty.

RESIDUALS.
- `request` is best-effort. With no queue configured, or when Cloud Tasks refuses the task,
  the edition stays empty and nothing here tries again: a later read in that format finds
  the edition and queues nothing. A history format edit onto it does queue the pass (it
  checks the edition's details, not who created it).
- The pass itself ends "empty" when no source knows the edition, and is not retried.
- A crash between the commit and `request` loses the task the same way.
- `request` runs in the reader's request, before the response: a slow Cloud Tasks delays
  the answer by up to the client's own deadline, as it does for the history format edit.
"""

from __future__ import annotations

import logging
from uuid import UUID

from sqlalchemy.orm import Session

from agentic_librarian.db.get_or_create import get_or_create
from agentic_librarian.db.models import Edition
from agentic_librarian.enrichment.tasks import enqueue_edition_completion

logger = logging.getLogger(__name__)


def ensure(session: Session, *, work_id: UUID, fmt: str) -> bool:
    """Make sure the work has an edition in `fmt`, creating an empty one if it has none.

    Two transactions creating the same edition at once are settled by
    `uq_editions_work_format` (`get_or_create`): the second insert waits for the first
    transaction, is refused when that one commits, and finds its row. Only the winner is
    told it created the edition.

    Args:
        session: The caller's open session; not committed here.
        work_id: An existing catalog work.
        fmt: One of the four canonical formats (`ck_editions_format_canonical` refuses
            anything else).

    Returns:
        True when this call created the edition: the caller queues its fill with `request`
        once the transaction has committed. False when the edition already existed.
    """
    _edition, created = get_or_create(session, Edition, work_id=work_id, format=fmt)
    return created


def request(work_id: UUID, fmt: str, *, user_id: UUID | None) -> bool:
    """Queue the format-completion pass for the (work, format) edition. Never raises.

    Call it only after the transaction that created the edition has committed, with no
    session open (see ORDER above).

    Args:
        work_id: The work the edition belongs to.
        fmt: The edition's stored format.
        user_id: The reader whose action created the edition; the pass's metering is
            attributed to them (#100). None queues an unattributed task.

    Returns:
        True when the task was queued. False when no queue is configured or the enqueue
        failed (logged); the reader's action is already saved either way.
    """
    try:
        return enqueue_edition_completion(str(work_id), fmt, user_id=str(user_id) if user_id is not None else None)
    except Exception:  # noqa: BLE001 - best-effort: the reader's action must not fail on the queue
        logger.exception("edition-completion enqueue failed for work %s", work_id)
        return False
