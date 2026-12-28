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

Of the paths here (Start reading, a logged read), only the one that created the edition
queues its fill; an edition they find already there is left alone, even when it is empty.
The history format edit (api/main.py) is the other caller of the pass and decides
differently: it queues when the edition it moves an entry ONTO lacks an ISBN, or is an
audiobook with no narrators, whoever created it.

HOW A FILL IS LOST. Nothing here queues a fill a second time, and nothing automatic
sweeps editions; an operator can (etl/edition_fill_sweep.py, below). The fill is lost when:
- no queue is configured (`request` answers False);
- the enqueue fails: one attempt with a 5 s deadline, and one more only when Cloud Tasks
  answers UNAVAILABLE (`tasks.enqueue_edition_completion`); any other error, or the second
  UNAVAILABLE, is logged here and dropped;
- the process dies between the commit and `request`;
- the pass answers "empty". That is what it answers when no source knows the edition, and
  ALSO when Hardcover has no such book and every other scout failed transiently
  (`ScoutManager.enrich` swallows each scout's error and returns nothing); the endpoint
  answers 200 and the task is done. NOT when Hardcover itself did not answer (rate-limited,
  timed out, its key refused): the pass then stores nothing and answers
  "source_unavailable", the endpoint answers 503, and the queue delivers the task again
  (`two_phase.EDITION_FILL_MUST_ANSWER`, the sweep of 2026-12-25). If Hardcover still does
  not answer on the sixth run, the fill is given up (next point), with the reason in its
  completion line;
- the task arrives over budget (the reader's daily one, or the global one) and the
  endpoint's re-enqueue for the next day fails: it logs "dropping to the requeue sweep"
  (api/internal.py), which for an edition is the operator's sweep, when someone runs it;
- the task is given up: the endpoint does not run a task redelivered more than five times
  (`EDITION_FILL_GIVE_UP_AFTER_RETRIES`, api/internal.py); it answers 200 and writes the
  completion line with status `gave_up`. A task is redelivered when the pass raised (a
  database or persist error), answered "missing" or "source_unavailable", or outran the
  request. With the queue's 10 s minimum backoff six deliveries take about five minutes
  (infra/08-cloud-tasks.sh; set on the live queue on 2026-12-25 according to GH #304, not
  read from the queue here). At Cloud Tasks' own 0.1 s they could pass in about three
  seconds (a database restart, a deploy).
  As far as is known, the count includes deliveries that failed before reaching the
  handler; not verified here;
- the work has several Author credits and the choosing among them left one unasked with no
  catalog source behind any credit asked (`two_phase._choose_author_credit`): the pass
  answers "empty".
After any of these the edition stays as it is. A later read or Start in that format finds
it and queues nothing. A history format edit onto it queues the pass again, and so does
the operator sweep (etl/edition_fill_sweep.py, docs/runbooks/edition-fill-sweep-304.md):
run by hand, it queues the pass for every edition a reader chose that has no ISBN, page
count or length.

ALSO.
- `request` runs in the reader's request, before the response: a slow Cloud Tasks delays
  the answer by up to two enqueue deadlines, as it does for the history format edit.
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
