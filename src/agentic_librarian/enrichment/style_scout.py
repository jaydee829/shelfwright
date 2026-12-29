"""Style tags for a newly enriched book (GH #72, #82; ADR-078).

When ``STYLE_SCOUT_MODE`` is ``tags`` (the default; ``off`` stops it), a completed deep pass asks for the
evidence scout to run for the work, its audiobook edition, each of its authors and each of
its narrators, but ONLY for those that have no scout record yet. An author is therefore
scouted once, not once per book, and a redelivered task re-scouts nothing that an earlier
delivery finished. Re-scouting an entity that has a record (thin, or a failed search) is
the re-scout tool's job (``etl/style_rescout.py``), under an operator's budget.

It runs as its OWN Cloud Tasks request (``POST /internal/style-scout/{work_id}``), not
inside the deep-enrichment request, for two reasons:

* Time. One subject is up to eight model calls, a book with an audiobook is four or more
  subjects, and the deep pass has already spent its scouts' time. Inside one request that
  would pass the request timeout, the queue would see a failure, and it would redeliver
  the whole paid deep pass.
* Failure isolation. Nothing here can fail or retry the enrichment task: the deep pass has
  committed and answered before this starts.

Rules this module keeps:

* No database session is open during a model call. Names are read in one short session,
  the scout runs with none, and each result is stored in its own short transaction (the
  service's rule: one ``store_scout`` per transaction).
* It never raises. A failed subject gets its failure noted on its scout record
  (``service.record_scout_failure``) and is not retried here.
* A provider outage stops the rest of the request: the remaining subjects keep no record,
  so the re-scout tool's "never scouted" selection finds them later.
* No subject STARTS after the time budget (``STYLE_SCOUT_TIME_BUDGET_SECONDS``, 150), and
  a started subject may start calls for ``SUBJECT_GRACE_SECONDS`` (60) more, so one that
  began just before the budget can finish instead of being abandoned after its paid
  research call. Against Cloud Run's 300 s request timeout: 210 s plus one call in flight,
  which can run for the client timeout (120 s), and longer if the SDK is retrying a 429 or
  5xx inside it. That residual is why the endpoint gives up after two redeliveries.

Residual: two tasks for two new books by the same new author can both find the author
unscouted and both scout them. The second store replaces the first; the cost is one
duplicate scout.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import select

from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    StyleScoutRecord,
    Work,
    WorkContributor,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.series.stored_title import series_names
from agentic_librarian.style_vocab import pipeline, service, settings
from agentic_librarian.style_vocab.pipeline import (
    Deadline,
    ProviderOutageError,
    ScoutFailedError,
    Subject,
    TimeBudgetExceededError,
    VocabScout,
)
from agentic_librarian.style_vocab.vocabulary import Entity

logger = logging.getLogger(__name__)

AUTHOR_ROLE = "Author"
AUDIOBOOK = "audiobook"
# How many times a request may re-enqueue itself to finish subjects the time budget cut off.
MAX_ROUNDS = 3
# How long past the time budget a subject that has started may go on starting calls.
SUBJECT_GRACE_SECONDS = 60

_RECORD_COLUMN = {
    Entity.WORK: StyleScoutRecord.work_id,
    Entity.AUTHOR: StyleScoutRecord.author_id,
    Entity.NARRATOR: StyleScoutRecord.narrator_id,
    Entity.EDITION: StyleScoutRecord.edition_id,
}


@dataclass
class StyleScoutSummary:
    """What one request did.

    Attributes:
        scouted: ``kind:id`` of every subject whose result was stored, with its outcome.
        failed: ``kind:id`` of every subject whose failure was noted on its record.
        remaining: Subjects not started (time budget, or a provider outage).
        outage: The request stopped because the provider failed.
    """

    scouted: dict[str, str] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    remaining: int = 0
    outage: bool = False

    def to_dict(self) -> dict:
        return {"scouted": self.scouted, "failed": self.failed, "remaining": self.remaining, "outage": self.outage}


def _key(subject: Subject) -> str:
    return f"{subject.entity.value}:{subject.entity_id}"


def _scouted_ids(session, entity: Entity, ids: list[UUID]) -> set[UUID]:
    if not ids:
        return set()
    column = _RECORD_COLUMN[entity]
    return set(session.execute(select(column).where(column.in_(ids))).scalars())


def unscouted_subjects(session, work_id: UUID) -> list[Subject]:
    """The work, its audiobook editions, its authors and its narrators that have no scout
    record, in that order. Read-only; every statement names its columns.

    Args:
        session: An open session.
        work_id: The work.

    Returns:
        The subjects to scout. Empty when the work is gone or has no author.
    """
    title = session.execute(select(Work.title).where(Work.id == work_id)).scalar_one_or_none()
    if title is None:
        return []
    authors = session.execute(
        select(Author.id, Author.name)
        .join(WorkContributor, WorkContributor.author_id == Author.id)
        .where(WorkContributor.work_id == work_id, WorkContributor.role == AUTHOR_ROLE)
        .order_by(Author.name, Author.id)
    ).all()
    if not authors:
        return []
    author_names = tuple(row.name for row in authors)
    editions = session.execute(
        select(Edition.id).where(Edition.work_id == work_id, Edition.format == AUDIOBOOK).order_by(Edition.id)
    ).scalars()
    narrators_by_edition: dict[UUID, list[tuple[UUID, str]]] = {edition_id: [] for edition_id in editions}
    if narrators_by_edition:
        for edition_id, narrator_id, name in session.execute(
            select(edition_narrators.c.edition_id, Narrator.id, Narrator.name)
            .join(Narrator, Narrator.id == edition_narrators.c.narrator_id)
            .where(edition_narrators.c.edition_id.in_(list(narrators_by_edition)))
            .order_by(Narrator.name, Narrator.id)
        ):
            narrators_by_edition[edition_id].append((narrator_id, name))

    series = tuple(series_names(session, work_id))
    subjects = [Subject(Entity.WORK, work_id, title=title, authors=author_names, series=series)]
    for edition_id, narrators in narrators_by_edition.items():
        names = tuple(name for _id, name in narrators)
        subjects.append(
            Subject(Entity.EDITION, edition_id, title=title, authors=author_names, narrators=names, series=series)
        )
    subjects.extend(Subject(Entity.AUTHOR, row.id, name=row.name) for row in authors)
    seen: set[UUID] = set()
    for narrators in narrators_by_edition.values():
        for narrator_id, name in narrators:
            if narrator_id not in seen:
                seen.add(narrator_id)
                subjects.append(Subject(Entity.NARRATOR, narrator_id, name=name))

    done: set[UUID] = set()
    for entity in Entity:
        done |= _scouted_ids(session, entity, [s.entity_id for s in subjects if s.entity is entity])
    return [subject for subject in subjects if subject.entity_id not in done]


def _note_failure(db_manager: DatabaseManager, subject: Subject, reason: str) -> None:
    try:
        with db_manager.get_session() as session:
            service.record_scout_failure(session, subject.entity, subject.entity_id, reason)
    except Exception:  # noqa: BLE001 - noting a failure must not become a failure of the request
        logger.exception("could not note the failed style scout of %s", _key(subject))


def run_for_work(
    work_id: UUID,
    *,
    db_manager: DatabaseManager,
    scout: VocabScout | None = None,
    deadline: Deadline | None = None,
    call_deadline: Deadline | None = None,
) -> StyleScoutSummary:
    """Scout and store style tags for a work's unscouted subjects. Never raises.

    Args:
        work_id: The work the deep pass just enriched.
        db_manager: Where to read names and store results.
        scout: The scout; built from settings when omitted.
        deadline: No subject starts after it; defaults to the configured time budget.
        call_deadline: No model call of a started subject starts after it; defaults to
            ``deadline`` plus ``SUBJECT_GRACE_SECONDS`` (or to ``deadline`` itself when a
            deadline is given without one).

    Returns:
        What was scouted, what failed and how many subjects were not started.
    """
    summary = StyleScoutSummary()
    try:
        if deadline is None:
            budget = settings.time_budget_seconds()
            deadline = Deadline(budget)
            call_deadline = call_deadline or Deadline(budget + SUBJECT_GRACE_SECONDS)
        call_deadline = call_deadline or deadline
        with db_manager.get_session() as session:
            subjects = unscouted_subjects(session, work_id)
        if not subjects:
            return summary
        scout = scout or _build_scout()
    except Exception:  # noqa: BLE001 - see the module docstring: this never fails its caller
        logger.exception("style scout could not start for work %s", work_id)
        return summary

    for index, subject in enumerate(subjects):
        if summary.outage or deadline.expired():
            summary.remaining = len(subjects) - index
            break
        try:
            with db_manager.get_session() as session:
                # Another task (a second book by the same author) may have finished it.
                if _scouted_ids(session, subject.entity, [subject.entity_id]):
                    continue
                # Read per subject, so a tag accepted or removed meanwhile applies (ADR-085).
                vocabulary = service.load_vocabulary(session)
            result = pipeline.scout_subject(scout, subject, vocabulary=vocabulary, deadline=call_deadline)
            with db_manager.get_session() as session:
                stored = service.store_scout(
                    session, subject.entity, subject.entity_id, result.merged, result.evidence, vocabulary=vocabulary
                )
            summary.scouted[_key(subject)] = stored.outcome
        except TimeBudgetExceededError:
            # Half a scout is not a failed scout: no record, so the next round redoes it.
            summary.remaining = len(subjects) - index
            break
        except ProviderOutageError as error:
            logger.warning("style scout stopped for work %s: provider outage at %s: %s", work_id, _key(subject), error)
            _note_failure(db_manager, subject, f"provider outage: {error}")
            summary.failed[_key(subject)] = "provider outage"
            summary.outage = True
        except ScoutFailedError as error:
            _note_failure(db_manager, subject, str(error))
            summary.failed[_key(subject)] = "research failed"
        except service.StyleStoreError as error:
            # The entity was deleted or is no longer an audiobook: nothing to note it on.
            logger.info("style scout result for %s not stored: %s", _key(subject), error)
        except Exception as error:  # noqa: BLE001 - one subject's failure must not stop the others
            logger.exception("style scout failed for %s", _key(subject))
            _note_failure(db_manager, subject, f"{type(error).__name__}: {error}")
            summary.failed[_key(subject)] = type(error).__name__
    return summary


def _build_scout() -> VocabScout:
    """Seam for tests: the production scout."""
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    return EvidenceStyleScout.from_settings()


def request(work_id: UUID, *, db_manager: DatabaseManager, user_id: UUID | None = None) -> str:
    """Ask for the style scout of a work after its deep pass. Never raises.

    Enqueues the Cloud Tasks request. Where Cloud Tasks is not configured (local
    development) the scout runs here, inline, under the same time budget.

    Args:
        work_id: The work.
        db_manager: Used only for the inline run.
        user_id: Who the model usage is attributed to.

    Returns:
        ``off`` (the mode writes no tags), ``enqueued``, ``inline`` or ``failed``.
    """
    if not settings.writes_tags():
        return "off"
    try:
        from agentic_librarian.enrichment.tasks import enqueue_style_scout

        if enqueue_style_scout(str(work_id), user_id=str(user_id) if user_id is not None else None):
            return "enqueued"
        run_for_work(work_id, db_manager=db_manager)
        return "inline"
    except Exception:  # noqa: BLE001 - the deep pass has already succeeded; this must not undo that
        logger.exception("could not request the style scout for work %s", work_id)
        return "failed"
