"""Whether a NEW series' order matters, decided by itself (GH #300; ADR-119).

A series row is first stored by the fast pass, with the first book of it that anyone adds. It
starts with no decision, which counts as "order matters". After that pass has committed,
`request_for_work` queues a task for each of the book's series that has no answer yet, and
the task (POST /internal/series-order/{series_id}) runs `decide`: the data rule, the scout's
one question, and the write. Nothing is decided here in another way: the rule, the table and
the writes are series/order.py's, the question is scouts/series_order_scout.py's, and the
request to Hardcover, the plan and what counts as "needs asking" are the order report's
(etl/series_order.py).

- Never in a chat turn: the fast pass runs inside them, and only queues. With no queue
  configured (local dev, the eval) nothing is asked at all, unlike the style scout, which then
  runs in-process.
- One task a series a day, one to two hours after the book (`_ask_after`), so not while the import
  that brought it is running, which needs Hardcover's 60 requests a minute for itself. The queue
  drops the later books' tasks by name (`tasks.enqueue_series_order`).
- Never with a session open: `decide` reads and claims in one short transaction, asks with
  none, and writes in another.
- ONE TASK PAYS FOR ONE QUESTION. A task comes back only from a failure before the question
  (Hardcover, a locked table). From the question on every outcome is final, also when the answer
  cannot be written. The series is claimed before it is asked about (series/order.py, THE CLAIM),
  so a second task, or this one delivered again after its request was cut off, asks nothing.
- The write plans against the row as it is by then, as the order report's apply does, so an
  owner's ruling or clear made meanwhile wins.

ONE BOOK IS ENOUGH. The data rule reads Hardcover's own list of the series, not our books, so
it has the same facts with our first book as with our tenth. Where it cannot speak (a row known
only from a title's label, with no Hardcover id; fewer than four main volumes at Hardcover; no
main-book count) the scout decides alone from the name, the author and the titles known, with a
web search at hand: the design's table, as the order report applies it. Waiting for more books
would leave "order matters" in force on nothing better, and might wait for ever. An undecided
row asked while it had no Hardcover id is asked again when it has one and another book arrives.

HOW A LOST QUESTION IS FOUND. Every failure leaves the row as it was: "order matters", and no
answer. Two things find such a series again:
- a new book of it on a later day: `request_for_work` asks for EVERY series of the book with no
  answer, not only for rows this book created;
- the next dry run of the order report, which asks about every series nobody has decided
  (docs/runbooks/series-order.md).
A series the owner CLEARED waits for that report and is not asked about here: he undid a decision
on purpose, and a report is where he sees the next one before it is written.

WHO RULES. A disagreement or an unsure scout is kept on the row with both answers, and the same
report lists it (`waiting_from_earlier_runs`). What was decided here is listed there too
(`decided_by_new_series_tasks`), for the owner to read and strike.

COST. One Hardcover request and one question a new series. The recorded full run of 2026-12-26
paid about 7 cents for 395 questions: about 0.02 cents each, 0.04 when the reply is empty or
invalid and the call asks once more. Web searches were about 1.7 a question in the trial before it,
free inside the month's allowance (docs/project_notes/key_facts.md). A usage row per answered call
goes to the reader whose book brought the series, and counts against that reader's and the global
daily grounded budget. At worst: a model that fails is tried ten times in one question, and what
Google bills for a call it never answered to us is not known. A series that stays without an answer
costs one question on each day a new book of it arrives. When Hardcover does not answer, a task
makes six runs of up to four HTTP tries, and no model call.

Residuals:
- A run that is killed while it asks loses its question, as does one whose answer cannot be
  written: both are found again as above.
- The answer is as of the first book. A series that later grows into a universe list, or that
  gains a Hardcover id after the scout decided it, keeps its decision until the owner clears it.
- "A day" is the UTC day the task is due: books added across a boundary can give a series two
  tasks. The second finds the answer, or asks once more if there is none.
- Series rows made by an operator's links backfill or ruling queue nothing: the order report is
  run after those, as before.
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment.tasks import enqueue_series_order, enrichment_queue_configured
from agentic_librarian.etl import series_order as tool
from agentic_librarian.etl.merge_repair import RepairRefusedError
from agentic_librarian.series import order, service
from agentic_librarian.series.service import WORK_SERIES

logger = logging.getLogger(__name__)

# What a task did.
DECIDED = "decided"
FOR_OWNER = "for_owner"  # both answers kept; "order matters" stays in force until the owner rules
# Nothing to ask.
GONE = "gone"
NOT_A_SERIES = "not_a_series"
CLEARED = "cleared"
ALREADY_DECIDED = "already_decided"
ANSWERS_KEPT = "answers_kept"
NO_WORKS = "no_works"
# Nothing stored.
BEING_ASKED = "being_asked"
NO_VALID_ANSWER = "no_valid_answer"
NOT_CONFIGURED = "not_configured"
HARDCOVER_UNAVAILABLE = "hardcover_unavailable"
SCOUT_FAILED = "scout_failed"
CHANGED_MEANWHILE = "changed_meanwhile"
SERIES_LOCKED = "series_locked"
NOT_STORED = "not_stored"

# When a new series is asked about: at least this long after its book, so that an import has
# ended, and up to as long again, so that its series are not all asked about at once.
ASK_AFTER_SECONDS = 3600


@dataclass(frozen=True)
class Outcome:
    """What one task did.

    Attributes:
        status: One of the names above.
        reason: For `FOR_OWNER`, why the owner must rule (`order.DISAGREE`, `order.SCOUT_UNSURE`);
            for `NOT_STORED`, the kind of error.
        retry: Whether the queue should deliver the task again. Only for a failure before the
            question was asked: a redelivery must cost no model call.
    """

    status: str
    reason: str | None = None
    retry: bool = False


# --- after the pass that stored the series ------------------------------------------------------------


def _series_of(session: Session, work_id: UUID) -> list[UUID]:
    return list(session.execute(select(WORK_SERIES.c.series_id).where(WORK_SERIES.c.work_id == work_id)).scalars())


def _ask_after() -> datetime:
    """When a question queued now is asked (`ASK_AFTER_SECONDS`)."""
    return datetime.now(UTC) + timedelta(seconds=ASK_AFTER_SECONDS + random.randint(0, ASK_AFTER_SECONDS))


def request_for_work(work_id: UUID, *, db_manager: DatabaseManager, user_id: UUID | None = None) -> int:
    """Queue the question for each series of a book that has no answer yet. Never raises.

    Call it after the transaction that stored the book has committed, with no session open. It
    runs in a reader's request, so it stops at the first enqueue that fails (each can cost its
    5 s deadline).

    Args:
        work_id: The book just stored.
        db_manager: Where its series are read.
        user_id: Whose action stored it; the model's usage is theirs.

    Returns:
        How many of its series have a task for the day, this call's or an earlier book's.
    """
    queued = 0
    try:
        if not enrichment_queue_configured():
            return 0
        with db_manager.get_session() as session:
            named = _series_of(session, work_id)
            rows = tool.load_catalog(session, named).series if named else {}
        for series_id in sorted(key for key, state in rows.items() if _nothing_to_ask(state) is None):
            queued += enqueue_series_order(
                series_id, _ask_after(), user_id=str(user_id) if user_id is not None else None
            )
    except Exception:  # noqa: BLE001 - best-effort: the book is saved, and see HOW A LOST QUESTION IS FOUND
        logger.exception("the order question was not queued for every new series of work %s", work_id)
    return queued


# --- the task -------------------------------------------------------------------------------------------


def _nothing_to_ask(state: tool.SeriesState | None) -> str | None:
    if state is None:
        return GONE
    if state.not_a_series:
        return NOT_A_SERIES
    if state.decided_by is not None:
        return ALREADY_DECIDED
    if not state.needs_asking():
        return ANSWERS_KEPT
    if state.cleared_at is not None:
        return CLEARED
    return None if state.works else NO_WORKS


def _read(session: Session, series_id: UUID) -> tool.SeriesState | None:
    return tool.load_catalog(session, [series_id]).series.get(str(series_id))


def settled(series_id: UUID, *, db_manager: DatabaseManager) -> str | None:
    """Why there is nothing to ask about a series, or None when there is. One short read."""
    with db_manager.get_session() as session:
        return _nothing_to_ask(_read(session, series_id))


def _claim(series_id: UUID, token: str, db_manager: DatabaseManager) -> tuple[tool.SeriesState | None, str | None]:
    """The row to ask about, claimed; or why not."""
    with db_manager.get_session() as session:
        with service.bounded_lock_wait(session):
            claimed = order.claim(session, series_id, token)
        # Read after the claim, in its transaction: the row asked about is the row claimed.
        state = _read(session, series_id)
        why = _nothing_to_ask(state)
        if why is not None:
            session.rollback()  # the statement cannot see kept answers, a clear or a row with no works
            return state, why
        return state, None if claimed else BEING_ASKED


def _ask(state: tool.SeriesState) -> tool.SeriesAnswers | Outcome:
    """Both deciders' answers about a row, or why there are none. Call with no session open."""
    try:
        order_scout = tool._order_scout()
        hardcover_scout = tool._hardcover_scout() if state.hardcover_series_id is not None else None
    except RepairRefusedError as refusal:
        logger.warning("series %s is left without an order decision: %s", state.id, refusal)
        return Outcome(NOT_CONFIGURED)
    hardcover = None
    if hardcover_scout is not None:
        watch = tool.series_watch(hardcover_scout, interval=0, sleep=time.sleep, clock=time.monotonic)
        hardcover = tool.ask_hardcover_series(state.hardcover_series_id, hardcover_scout, watch)
        if hardcover.status == tool.FAILED:
            # Nothing is decided without the data rule's answer: the scout is not paid for.
            logger.warning("order of series %s: %s", state.id, hardcover.detail)
            return Outcome(HARDCOVER_UNAVAILABLE, retry=True)
    volumes = tool.scout_volumes(state, hardcover)
    question = order_scout.question_key(state.name, state.authors, volumes)
    record = tool.ask_scout(order_scout, state, volumes, question=question, asked_by=tool.NEW_SERIES_TASK)
    if record.status == tool.FAILED:
        # Final: the call itself tried five times, and one that timed out may be billed.
        # The kind of error only: a provider's text can carry what must not be logged.
        logger.warning("order of series %s: the scout failed (%s)", state.id, record.detail.split(":", 1)[0])
        return Outcome(SCOUT_FAILED)
    if record.status != tool.VALID:
        return Outcome(NO_VALID_ANSWER)
    return tool.SeriesAnswers(str(state.id), state.hardcover_series_id, state.name, hardcover, record, state.cleared_at)


def _store(series_id: UUID, answers: tool.SeriesAnswers, db_manager: DatabaseManager) -> Outcome:
    """Write what the answers decide, if the row is still as they were asked about."""
    with db_manager.get_session() as session:
        with service.bounded_lock_wait(session):
            # The table, then the row: the order tool's LOCK_SERIES says why.
            session.execute(tool.LOCK_SERIES)
            session.execute(order.lock_rows_statement([series_id])).all()
        plan = tool.plan_order(tool.load_catalog(session, [series_id]), tool.PlanInputs((answers,)))
        if plan.sections["gone"]:
            return Outcome(GONE)
        if not plan.steps:
            # Decided, cleared or ruled not a series, or its Hardcover id changed.
            return Outcome(CHANGED_MEANWHILE)
        tool.execute_plan(session, plan)
    waiting = plan.sections["for_owner_ruling"]
    return Outcome(FOR_OWNER, waiting[0]["why"]) if waiting else Outcome(DECIDED)


def _release(series_id: UUID, token: str, db_manager: DatabaseManager) -> None:
    try:
        with db_manager.get_session() as session, service.bounded_lock_wait(session):
            order.release_claim(session, series_id, token)
    except Exception:  # noqa: BLE001 - the claim's lease ends it
        logger.exception("the claim on series %s was not released", series_id)


def decide(series_id: UUID, *, db_manager: DatabaseManager) -> Outcome:
    """Ask both deciders about a series nobody has decided, once, and store what they say.

    Call it with no session open, in the context of the reader whose book brought the series
    (the usage rows are written for them).

    Args:
        series_id: The series row.
        db_manager: Where it is read and written.

    Returns:
        What was done. Whatever is not `DECIDED` or `FOR_OWNER` left the row as it was, with
        one exception: a release that failed leaves the claim until its lease ends.

    Raises:
        Exception: A failure before the question that no rule here explains; the claim is
            released first.
    """
    token = uuid4().hex
    try:
        state, why = _claim(series_id, token, db_manager)
    except OperationalError as error:
        if getattr(error.orig, "pgcode", None) != service.LOCK_NOT_AVAILABLE:
            raise
        # An operator's links or order apply holds the rows (`service.SERIES_LOCK_WAIT`).
        return Outcome(SERIES_LOCKED, retry=True)
    if why is not None:
        return Outcome(why)
    stored = False
    try:
        answers = _ask(state)
        if isinstance(answers, Outcome):
            return answers
        try:
            outcome = _store(series_id, answers, db_manager)
        except Exception as error:  # noqa: BLE001 - paid for: brought back, the task would pay again
            logger.exception("the answer about the order of series %s was not stored", series_id)
            return Outcome(NOT_STORED, type(error).__name__)
        stored = outcome.status in (DECIDED, FOR_OWNER)
        return outcome
    finally:
        if not stored:
            _release(series_id, token, db_manager)
