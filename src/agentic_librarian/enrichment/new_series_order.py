"""Whether a NEW series' order matters, decided by itself (GH #300; ADR-119).

A series row is first stored by the fast pass, with the first book of it that anyone adds. It
starts with no decision, which counts as "order matters". After that pass has committed,
`request_for_work` queues one task for each of the book's series that has no answer yet, and
the task (POST /internal/series-order/{series_id}) runs `decide`: the data rule, the scout's
one question, and the write. Nothing is decided here in another way: the rule, the table and
the writes are series/order.py's, the question is scouts/series_order_scout.py's, and the
request to Hardcover, the plan and what counts as "needs asking" are the order report's
(etl/series_order.py).

- Never in a chat turn: the fast pass runs inside them, and only queues. With no queue
  configured (local dev, the eval) nothing is asked at all, unlike the style scout, which then
  runs in-process.
- Never with a session open: `decide` reads and claims in one short transaction, asks with
  none, and writes in another.
- Once: a series is claimed before it is asked about (series/order.py, THE CLAIM), so of two
  tasks one asks. The write needs the claim that asked to be still standing, so an owner's
  ruling or clear made meanwhile wins, whatever it said.

ONE BOOK IS ENOUGH. The data rule reads Hardcover's own list of the series, not our books, so
it has the same facts with our first book as with our tenth. Where it cannot speak (a row known
only from a title's label, with no Hardcover id; fewer than four main volumes at Hardcover; no
main-book count) the scout decides alone from the name, the author and the titles known, with a
web search at hand: the design's table, as the order report applies it. Waiting for more books
would leave "order matters" in force on nothing better, and might wait for ever. An undecided
row asked while it had no Hardcover id is asked again when it has one and another book arrives.

HOW A LOST QUESTION IS FOUND. Every failure leaves the row as it was: "order matters", and no
answer. The queue brings a task back after an outage, up to the endpoint's limit
(api/internal.py). When it gave up, was never queued (no queue, a failed enqueue, a process that
died after the commit), or got no valid answer, two things find the series again:
- the next new book of the series: `request_for_work` asks for EVERY series of the book with no
  answer, not only for rows this book created;
- the next dry run of the order report, which asks about every series nobody has decided
  (docs/runbooks/series-order.md).

WHO RULES. A disagreement or an unsure scout is kept on the row with both answers, and the same
report lists it (`waiting_from_earlier_runs`). What was decided here is listed there too
(`decided_by_new_series_tasks`), for the owner to read and strike.

COST. One Hardcover request and one question a new series, up to two billed calls (the grounded
call asks once more after an empty or invalid reply). The recorded full run of 2026-12-26 paid
about 7 cents for 395 questions: about 0.02 cents each. Web searches were about 1.7 a question
in the trial before it, free inside the month's allowance (docs/project_notes/key_facts.md). A
usage row per call goes to the reader whose book brought the series, and counts against that
reader's and the global daily grounded budget.

Residuals:
- A write that fails after the model answered loses the answer: the redelivery asks, and pays,
  again. So does a run cut off at the request's 300 s.
- The answer is as of the first book. A series that later grows into a universe list, or that
  gains a Hardcover id after the scout decided it, keeps its decision until the owner clears it.
- Series rows made by an operator's links backfill or ruling queue nothing: the order report is
  run after those, as before.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Outcome:
    """What one task did.

    Attributes:
        status: One of the names above.
        reason: For `FOR_OWNER`, why the owner must rule (`order.DISAGREE`, `order.SCOUT_UNSURE`).
        retry: Whether delivering the task again could end better.
    """

    status: str
    reason: str | None = None
    retry: bool = False


# --- after the pass that stored the series ------------------------------------------------------------


def _series_of(session: Session, work_id: UUID) -> list[UUID]:
    return list(session.execute(select(WORK_SERIES.c.series_id).where(WORK_SERIES.c.work_id == work_id)).scalars())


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
        How many tasks were queued.
    """
    queued = 0
    try:
        if not enrichment_queue_configured():
            return 0
        with db_manager.get_session() as session:
            named = _series_of(session, work_id)
            rows = tool.load_catalog(session, named).series if named else {}
        unanswered = [str(rows[key].id) for key in sorted(rows) if rows[key].needs_asking()]
        for series_id in unanswered:
            queued += enqueue_series_order(series_id, user_id=str(user_id) if user_id is not None else None)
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
            session.rollback()  # the statement cannot see kept answers or a series with no works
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
        # The kind of error only: a provider's text can carry what must not be logged.
        logger.warning("order of series %s: the scout failed (%s)", state.id, record.detail.split(":", 1)[0])
        return Outcome(SCOUT_FAILED, retry=True)
    if record.status != tool.VALID:
        return Outcome(NO_VALID_ANSWER)
    return tool.SeriesAnswers(str(state.id), state.hardcover_series_id, state.name, hardcover, record, state.cleared_at)


def _store(series_id: UUID, token: str, answers: tool.SeriesAnswers, db_manager: DatabaseManager) -> Outcome:
    """Write what the answers decide, if the row is still the one they were asked about."""
    with db_manager.get_session() as session:
        with service.bounded_lock_wait(session):
            # The table, then the row: the order tool's LOCK_SERIES says why.
            session.execute(tool.LOCK_SERIES)
            row = session.execute(order.lock_rows_statement([series_id])).one_or_none()
        if row is None:
            return Outcome(GONE)
        if order.claim_of(row.order_evidence) != token:
            # Ruled on, cleared, or taken over since. A redelivery reads which.
            return Outcome(CHANGED_MEANWHILE, retry=True)
        plan = tool.plan_order(tool.load_catalog(session, [series_id]), tool.PlanInputs((answers,)))
        if not plan.steps:
            # Its Hardcover id changed, or it was ruled not a series.
            return Outcome(CHANGED_MEANWHILE, retry=True)
        tool.execute_plan(session, plan)
    waiting = plan.sections["for_owner_ruling"]
    return Outcome(FOR_OWNER, waiting[0]["why"]) if waiting else Outcome(DECIDED)


def _release(series_id: UUID, token: str, db_manager: DatabaseManager) -> None:
    try:
        with db_manager.get_session() as session, service.bounded_lock_wait(session):
            order.release_claim(session, series_id, token)
    except Exception:  # noqa: BLE001 - the claim's lease ends it
        logger.exception("the claim on series %s was not released", series_id)


def decide(series_id: UUID, *, db_manager: DatabaseManager, redelivered: bool = False) -> Outcome:
    """Ask both deciders about a series nobody has decided, once, and store what they say.

    Call it with no session open, in the context of the reader whose book brought the series
    (the usage rows are written for them).

    Args:
        series_id: The series row.
        db_manager: Where it is read and written.
        redelivered: Whether the queue has delivered this task before. A claim found then may be
            this task's own, left by a run that was killed, so it is waited out. On a first
            delivery it is another task's, which the queue brings back if that one dies.

    Returns:
        What was done. Whatever is not `DECIDED` or `FOR_OWNER` left the row as it was, with
        one exception: a release that failed leaves the claim until its lease ends.

    Raises:
        Exception: An error no rule here explains; the claim is released first.
    """
    token = uuid4().hex
    try:
        state, why = _claim(series_id, token, db_manager)
        if why is not None:
            return Outcome(why, retry=why == BEING_ASKED and redelivered)
        stored = False
        try:
            answers = _ask(state)
            outcome = answers if isinstance(answers, Outcome) else _store(series_id, token, answers, db_manager)
            stored = outcome.status in (DECIDED, FOR_OWNER)
            return outcome
        finally:
            if not stored:
                _release(series_id, token, db_manager)
    except OperationalError as error:
        if getattr(error.orig, "pgcode", None) != service.LOCK_NOT_AVAILABLE:
            raise
        # An operator's links or order apply holds the rows (`service.SERIES_LOCK_WAIT`).
        return Outcome(SERIES_LOCKED, retry=True)
