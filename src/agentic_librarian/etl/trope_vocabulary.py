"""The trope review stage's operator tool and scheduled job (GH #204, ADR-088).

Subcommands (``python -m agentic_librarian.etl.trope_vocabulary <command>``, or
``scripts/trope_vocabulary.py``):

    list       the proposed tropes, with how many works link each and the last attempt
    run        decide the proposed tropes, under a cap on grounded calls
               (``--dry-run`` lists what it would screen and try; no model or embedding call)
    trial      decide names from a file, existing tropes, or the proposed queue as if they
               were proposed; READ-ONLY (it writes nothing to the database)
    decide     the owner accepts, aliases or rejects a trope by hand (or re-approves one)
    remove     the owner removes an approved trope, optionally as an alias of another
    digest     send the weekly trope digest (``--dry-run`` prints it)

``run`` is the daily Cloud Run job (infra/13-trope-vocabulary-jobs.sh). For each proposed
trope, oldest attempt first, it reads what it needs in one short session (the approved
trope names, the nearest approved tropes to the proposal's stored embedding, the aliases on
record, the works that link it with their genres, moods and authors), then:

* SCREENS, with no model call (structural, never `justification`):
  - exactly one approved trope differs from it only in case, spacing, punctuation or a
    plural "s" (``loose_key``): aliased to it;
  - a linked work holds it as a genre/mood fallback (the shared #111 predicate over that
    work's own genres and moods): approved, so genre-as-trope matching keeps reading it;
* otherwise makes the model calls with no session open (``TropeDiscriminator``), and writes
  the verdict through ``service.decide`` (or a deferral through ``service.record_deferred``)
  in its own short transaction.

Rules (as the style job, ADR-085):

* Only ``proposed`` tropes are decided. A verdict the service refuses, or a database error
  after one retry, is logged as a deferral; it never ends the run.
* A trope deferred less than ``--retry-after-days`` ago (3) is not tried again yet.
* ``--max-grounded-calls`` (50) is the cap; each proposal reserves its worst case
  (``WORST_CASE_GROUNDED_CALLS``) before it starts. Screens cost nothing and run past the
  cap. Grounding on Gemini 3+ is billed per search query, 5,000 a month free across the
  account, shared with the style discriminator (50), the style re-scout and enrichment
  (ADR-088, ADR-089).
* An accept needs an embedding: the trope's own (``standardize_trope`` stores one) or the
  name embedded now, as ``standardize_trope`` embeds it.
* A provider outage stops the run (exit 2) without recording anything for that proposal.
* One run at a time: a session-level advisory lock; a second run refuses (exit 1).
* Links a concurrent store wrote to a trope just aliased are moved at the start and the end
  of each run (``service.repoint_aliased_links``).

SCHEMA (CLAUDE.md rule 11). The owner runs ``trial`` BEFORE migration a4ff97e8b8da is applied,
and ``list`` / ``run --dry-run`` may be run then too. Every query those paths make is
column-explicit (never an entity load of ``Trope``, whose model already has the review
columns) and, when the column probe ``service.has_review_columns`` says ``tropes.status`` does
not exist yet, reads every trope as approved with no alias. ``trial --proposed`` refuses there
(nothing can be proposed yet); ``list`` and ``run`` report an empty queue and touch nothing;
``decide``, ``remove`` and ``digest`` refuse. test_trope_vocabulary_db.py runs them on that
schema.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import String, cast, func, select, text
from sqlalchemy.exc import DBAPIError

from agentic_librarian.db.models import Trope, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl.trope_predicate import is_fallback_trope_name
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab.discriminator import Deferral, Outcome, Proposal, Verdict, loose_key
from agentic_librarian.style_vocab.outage import ProviderOutageError
from agentic_librarian.trope_vocab import service
from agentic_librarian.trope_vocab.discriminator import NEIGHBOURS, TropeDiscriminator, search_parts, trope_proposal

Embedder = Callable[[str], Sequence[float]]

DEFAULT_MAX_GROUNDED_CALLS = 50
DEFAULT_RETRY_AFTER_DAYS = 3
WORST_CASE_GROUNDED_CALLS = disc.WORST_CASE_GROUNDED_CALLS
RUN_LOCK_NAMESPACE = service.DECISION_LOCK_NAMESPACE
RUN_LOCK = text("SELECT pg_try_advisory_lock(:namespace, hashtext('trope-discriminator-run'))")
RUN_UNLOCK = text("SELECT pg_advisory_unlock(:namespace, hashtext('trope-discriminator-run'))")
EXIT_OK, EXIT_REFUSED, EXIT_OUTAGE = 0, 1, 2
SAMPLES = 5
# standardize_trope links to an existing (approved or proposed) trope within this distance
# (its default threshold 0.85 similarity); the trial uses it to tell what would be proposed.
SEMANTIC_LINK_DISTANCE = 0.15

SPELLING = "spelling"
FALLBACK = "fallback"
REMOVED = "removed"
SPELLING_REASON = (
    "Differs from the approved trope only in case, spacing, punctuation or a plural s; aliased without a model call."
)
FALLBACK_REASON = (
    "A genre or mood fallback tag of {works} linked work(s) (the #111 predicate); fallback tags are approved "
    "without a model call so genre-as-trope matching keeps reading them (ADR-088)."
)
REMOVED_REASON = (
    "A spelling of {name!r}, which the owner removed (GH #377); rejected without a model call, so the genre "
    "screens never bring the word back under another spelling. The owner may accept it by hand."
)
GENRE_MOOD_REASON = (
    "Names a genre or mood the catalog's works carry (the #111 predicate over every work's tags); the fallback "
    "writer needs such a trope readable, so it is approved without a model call (ADR-088)."
)


class RunRefusedError(RuntimeError):
    """Another trope discriminator run holds the lock; nothing was tried."""


# --- what the discriminator is told --------------------------------------------------------------------


@dataclass(frozen=True)
class Context:
    """One proposal's inputs, read from the database (or built for a trial of a name)."""

    name: str
    description: str | None
    trope_id: UUID | None
    vector: list[float] | None
    nearest: tuple[tuple[str, str | None, float], ...]
    approved_names: tuple[str, ...]
    descriptions: Mapping[str, str | None]
    aliases: tuple[tuple[str, str], ...]
    samples: tuple[str, ...]
    fallback_works: int = 0
    # The name is (a clean of) a genre or mood some work in the catalog carries.
    genre_mood_name: bool = False
    # Tropes the owner removed (rejected, no alias): a spelling of one is that removal (GH #377).
    removed_names: tuple[str, ...] = ()


def spelling_matches(name: str, approved_names: Sequence[str]) -> list[str]:
    """Approved tropes other than ``name`` itself that share its letters-only key."""
    key = loose_key(name)
    return [other for other in approved_names if other != name and loose_key(other) == key]


def read_context(
    session,
    name: str,
    *,
    description: str | None,
    trope_id: UUID | None,
    vector: Sequence[float] | None,
    reviewed: bool = True,
) -> Context:
    """What the screens and the discriminator need about one proposal (``trope_id`` None for
    a name that has no row). The proposal's own row is never its own neighbour or lookup.
    ``reviewed=False``: the schema before a4ff97e8b8da, every trope approved, no alias."""
    names = tuple(n for n in service.approved_names(session, reviewed=reviewed) if n != name)
    nearest = (
        tuple(service.nearest_approved(session, vector, NEIGHBOURS, exclude=trope_id, reviewed=reviewed))
        if vector is not None
        else ()
    )
    aliases = tuple(service.aliased_spellings(session, reviewed=reviewed))
    # Approved tropes that differ only in spelling from the name or one of its search parts
    # are shown (with their descriptions) as alias targets.
    part_keys = {loose_key(part) for part in search_parts(name)} - {loose_key(name), ""}
    wanted = (
        set(spelling_matches(name, names))
        | {other for other in names if loose_key(other) in part_keys}
        | {target for spelling, target in aliases if loose_key(spelling) in part_keys | {loose_key(name)}}
    )
    descriptions = (
        dict(session.execute(select(Trope.name, Trope.description).where(Trope.name.in_(sorted(wanted)))).all())
        if wanted
        else {}
    )
    works = service.linked_works(session, trope_id) if trope_id is not None else []
    fallback = sum(1 for w in works if is_fallback_trope_name(name, list(w.genres), list(w.moods)) is True)
    genre_mood = is_fallback_trope_name(name, sorted(service.catalog_genre_mood_names(session)), []) is True
    removed = tuple(service.owner_removed_names(session)) if reviewed else ()
    samples: list[str] = []
    for work in works[:SAMPLES]:
        samples.extend(a for a in work.authors if a not in samples)
    return Context(
        name=name,
        description=description,
        trope_id=trope_id,
        vector=None if vector is None else list(vector),
        nearest=nearest,
        approved_names=names,
        descriptions=descriptions,
        aliases=aliases,
        samples=tuple(samples),
        fallback_works=fallback,
        genre_mood_name=genre_mood,
        removed_names=removed,
    )


@dataclass(frozen=True)
class Screened:
    """A decision the structure settles, with no model call."""

    kind: str
    decision: str
    reason: str
    alias_to: str | None = None


def screen(context: Context) -> Screened | None:
    """The structural decisions, spelling first: a spelling variant of one approved trope is
    that trope, even when some work also holds it as a fallback. Then genre/mood names (by
    membership, never `justification`): one a linked work holds as its fallback, or one any
    work in the catalog carries as a genre or mood. The fallback writer links such names by
    exact name, so a rejected one would leave a later work's fallback unread. Before those, a
    spelling of a trope the owner removed is rejected: the removal holds for every spelling."""
    matches = spelling_matches(context.name, context.approved_names)
    if len(matches) == 1:
        return Screened(SPELLING, service.ALIAS, SPELLING_REASON, matches[0])
    # An empty key (a name of no ASCII letters) would equal every other empty key.
    key = loose_key(context.name)
    if key and (removed := next((name for name in context.removed_names if loose_key(name) == key), None)):
        return Screened(REMOVED, service.REJECT, REMOVED_REASON.format(name=removed[:200]))
    if context.fallback_works:
        return Screened(FALLBACK, service.ACCEPT, FALLBACK_REASON.format(works=context.fallback_works))
    if context.genre_mood_name:
        return Screened(FALLBACK, service.ACCEPT, GENRE_MOOD_REASON)
    return None


def to_proposal(context: Context) -> Proposal:
    """The discriminator's ``Proposal`` for a context."""
    return trope_proposal(
        context.name,
        context.description,
        context.nearest,
        approved_names=context.approved_names,
        descriptions=dict(context.descriptions),
        aliases=context.aliases,
        samples=context.samples,
        trope_id=context.trope_id,
    )


# --- run -----------------------------------------------------------------------------------------------


@dataclass
class RunResult:
    """What a run did."""

    decided: list[tuple[str, str]] = field(default_factory=list)
    screened: list[tuple[str, Screened]] = field(default_factory=list)
    deferred: list[tuple[str, Deferral]] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    skipped_recent: int = 0
    not_started: int = 0
    grounded_calls: int = 0
    calls: int = 0
    links_moved_by_sweep: int = 0
    outage: str | None = None

    @property
    def exit_code(self) -> int:
        return EXIT_OUTAGE if self.outage else EXIT_OK


def _sweep(db_manager: DatabaseManager) -> int:
    """Move links left on aliased tropes. Never raises: a failed sweep is retried next run."""
    try:
        with db_manager.get_session() as session:
            moved, merged = service.repoint_aliased_links(session)
    except DBAPIError as error:
        print(f"  alias sweep failed, retried next run: {type(error).__name__}: {error}")
        return 0
    return moved + merged


def _note_deferred(db_manager: DatabaseManager, trope_id: UUID, reason: str, evidence: Mapping | None) -> bool:
    try:
        with db_manager.get_session() as session:
            return service.record_deferred(session, trope_id, reason=reason, evidence=evidence)
    except DBAPIError as error:
        print(f"  could not note the deferral: {type(error).__name__}: {error}")
        return False


def _embedding_for_accept(context: Context, stored: bool, embed: Embedder | None) -> list[float] | None:
    """The vector to store with an accept: None when the trope has one already."""
    if stored:
        return None
    if context.vector is not None:
        return context.vector
    if embed is None:
        return None
    try:
        return list(embed(context.name))
    except Exception:  # noqa: BLE001 - the service refuses the accept, which is logged as a deferral
        return None


def _decide_with_retry(
    db_manager: DatabaseManager,
    trope_id: UUID,
    decision: str,
    *,
    reason: str,
    alias_to: str | None,
    definition: str | None,
    embedding: Sequence[float] | None,
    evidence: Mapping | None,
) -> service.DecisionResult:
    """Apply a decision; a transient database error is retried once with it in hand."""
    for attempt in (1, 2):
        try:
            with db_manager.get_session() as session:
                alias_id = None
                if alias_to is not None:
                    target = service.find_trope(session, alias_to)
                    if target is None:
                        raise service.DecisionError(f"no trope named {alias_to!r}")
                    alias_id = target.id
                return service.decide(
                    session,
                    trope_id,
                    decision,
                    decided_by=service.DISCRIMINATOR,
                    reason=reason,
                    alias_to=alias_id,
                    definition=definition,
                    embedding=embedding,
                    evidence=evidence,
                )
        except DBAPIError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


def _write(
    db_manager: DatabaseManager,
    context: Context,
    result: RunResult,
    decision: str,
    *,
    reason: str,
    alias_to: str | None = None,
    definition: str | None = None,
    embedding: Sequence[float] | None = None,
    evidence: Mapping | None = None,
) -> bool:
    try:
        decided = _decide_with_retry(
            db_manager,
            context.trope_id,
            decision,
            reason=reason,
            alias_to=alias_to,
            definition=definition,
            embedding=embedding,
            evidence=evidence,
        )
    except (service.DecisionError, DBAPIError) as error:
        # Logged as deferred, so a verdict the service refuses is not re-bought every day.
        result.refused.append((context.name, str(error)))
        _note_deferred(db_manager, context.trope_id, f"refused: {error}", evidence)
        print(f"REFUSED {context.name!r} - {error}")
        return False
    target = f" -> {alias_to}" if alias_to else ""
    print(
        f"{decision.upper()} {context.name!r}{target} - {reason} "
        f"(links moved {decided.links_repointed}, merged {decided.links_merged})"
    )
    return True


def _apply_screen(
    db_manager: DatabaseManager, context: Context, screened: Screened, stored: bool, embed, result: RunResult
) -> None:
    evidence = {
        "screen": screened.kind,
        "fallback_works": context.fallback_works,
        "genre_mood_name": context.genre_mood_name,
    }
    embedding = _embedding_for_accept(context, stored, embed) if screened.decision == service.ACCEPT else None
    if _write(
        db_manager,
        context,
        result,
        screened.decision,
        reason=screened.reason,
        alias_to=screened.alias_to,
        embedding=embedding,
        evidence=evidence,
    ):
        result.screened.append((context.name, screened))


def _apply(db_manager: DatabaseManager, context: Context, outcome: Outcome, stored: bool, embed, result) -> None:
    verdict = outcome.result
    if isinstance(verdict, Deferral):
        reason = verdict.reason if not verdict.detail else f"{verdict.reason}: {verdict.detail}"
        noted = _note_deferred(db_manager, context.trope_id, reason, verdict.evidence)
        result.deferred.append((context.name, verdict))
        print(f"DEFERRED {context.name!r} - {verdict.reason}" + ("" if noted else " (nothing noted)"))
        return
    embedding = _embedding_for_accept(context, stored, embed) if verdict.decision == service.ACCEPT else None
    if _write(
        db_manager,
        context,
        result,
        verdict.decision,
        reason=verdict.reason,
        alias_to=verdict.alias_to,
        definition=verdict.definition,
        embedding=embedding,
        evidence=verdict.evidence,
    ):
        result.decided.append((context.name, verdict.decision))


def _load(db_manager: DatabaseManager, trope_id: UUID, embed: Embedder | None) -> tuple[Context, bool] | None:
    """The context of a trope that is still proposed, and whether it has a stored embedding.
    A trope stored without one is embedded with no session open (the neighbours need it)."""
    with db_manager.get_session() as session:
        row = service.get_trope(session, trope_id)
        if row is None or row.status != service.PROPOSED:
            return None
        vector = service.stored_embedding(session, trope_id)
        if vector is not None or embed is None:
            context = read_context(session, row.name, description=row.description, trope_id=row.id, vector=vector)
            return context, vector is not None
    try:
        vector = list(embed(row.name))
    except Exception as error:  # noqa: BLE001 - distance is a hint; the decision does not need it
        print(f"  (no embedding for {row.name!r}: {type(error).__name__})")
        vector = None
    with db_manager.get_session() as session:
        return read_context(session, row.name, description=row.description, trope_id=row.id, vector=vector), False


def run(
    db_manager: DatabaseManager,
    discriminator: TropeDiscriminator | None,
    *,
    embed: Embedder | None,
    max_grounded_calls: int = DEFAULT_MAX_GROUNDED_CALLS,
    retry_after_days: int = DEFAULT_RETRY_AFTER_DAYS,
    dry_run: bool = False,
    now: datetime | None = None,
) -> RunResult:
    """Screen and decide proposed tropes until the list, the cap, or an outage stops the run.

    Raises:
        RunRefusedError: Another run holds the lock.
    """
    now = now or datetime.now(UTC)
    result = RunResult()
    lock = db_manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        if not lock.execute(RUN_LOCK, {"namespace": RUN_LOCK_NAMESPACE}).scalar():
            raise RunRefusedError("another trope discriminator run holds the lock; nothing was tried")
        if not dry_run:
            result.links_moved_by_sweep += _sweep(db_manager)
        with db_manager.get_session() as session:
            proposed = service.list_proposed(session)
        cutoff = now - timedelta(days=retry_after_days)
        due = []
        for item in proposed:
            if item.last_attempt is not None and item.last_attempt > cutoff:
                result.skipped_recent += 1
            else:
                due.append(item)
        print(f"proposed tropes: {len(proposed)}; due now: {len(due)}; deferred recently: {result.skipped_recent}")
        for index, item in enumerate(due):
            loaded = _load(db_manager, item.row.id, None if dry_run else embed)
            if loaded is None:
                continue
            context, stored = loaded
            screened = screen(context)
            if screened is not None:
                if dry_run:
                    result.screened.append((context.name, screened))
                    print(f"would {screened.decision} {context.name!r} without a model call ({screened.kind})")
                else:
                    _apply_screen(db_manager, context, screened, stored, embed, result)
                continue
            if result.grounded_calls + WORST_CASE_GROUNDED_CALLS > max_grounded_calls:
                result.not_started += 1
                continue
            if dry_run:
                print(f"would try {context.name!r} (linked {item.links})")
                result.grounded_calls += WORST_CASE_GROUNDED_CALLS
                continue
            try:
                outcome = discriminator.decide(to_proposal(context))
            except ProviderOutageError as error:
                result.outage = str(error)
                result.not_started += len(due) - index
                print(f"STOPPED: provider outage at {context.name!r}: {error}")
                break
            result.grounded_calls += outcome.calls.grounded
            result.calls += outcome.calls.total
            _apply(db_manager, context, outcome, stored, embed, result)
        if not dry_run:
            result.links_moved_by_sweep += _sweep(db_manager)
    finally:
        try:
            lock.execute(RUN_UNLOCK, {"namespace": RUN_LOCK_NAMESPACE})
        finally:
            lock.close()
    print(
        f"decided {len(result.decided)}, screened {len(result.screened)}, deferred {len(result.deferred)}, "
        f"refused {len(result.refused)}, not started {result.not_started}; grounded calls {result.grounded_calls}, "
        f"calls {result.calls}" + (" (dry run: worst case, no call made)" if dry_run else "")
    )
    return result


# --- trial (read-only) --------------------------------------------------------------------------------


@dataclass
class TrialItem:
    """One trial input and what became of it."""

    name: str
    source: str  # input | existing | proposed
    stage: str  # screened | discriminated | not_run
    result: str
    detail: str = ""
    evidence: Mapping | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "source": self.source,
            "stage": self.stage,
            "result": self.result,
            "detail": self.detail,
            "evidence": dict(self.evidence) if self.evidence else None,
        }


@dataclass(frozen=True)
class TrialInput:
    """A name to try, and its row when it has one."""

    name: str
    description: str | None
    source: str
    trope_id: UUID | None = None


def read_trial_input(path: Path) -> list[TrialInput]:
    """Names from a JSON file: a list of strings or of objects with ``name`` (and optionally
    ``description``), or an object whose values are such lists."""
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = list(data.values()) if isinstance(data, dict) else [data]
    out = []
    for group in groups:
        for item in group if isinstance(group, list) else []:
            if isinstance(item, str) and item.strip():
                out.append(TrialInput(item.strip(), None, "input"))
            elif isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
                description = item.get("description") if isinstance(item.get("description"), str) else None
                out.append(TrialInput(item["name"].strip(), description, "input"))
    return out


def _read_only(session) -> None:
    session.execute(text("SET TRANSACTION READ ONLY"))


def sample_existing(session, count: int, *, reviewed: bool = True) -> list[TrialInput]:
    """Up to ``count`` approved tropes linked by exactly one work and not a genre/mood fallback
    of it: what a new proposal usually looks like. A stable pseudo-random order (by a hash of
    the id), so a re-run tries the same ones. Before a4ff97e8b8da every trope is approved."""
    single = select(WorkTrope.trope_id).join(Trope, Trope.id == WorkTrope.trope_id)
    if reviewed:
        single = single.where(Trope.status == service.APPROVED)
    single = single.group_by(WorkTrope.trope_id).having(func.count() == 1).subquery()
    rows = session.execute(
        select(Trope.id, Trope.name, Trope.description)
        .join(single, single.c.trope_id == Trope.id)
        .order_by(func.md5(cast(Trope.id, String)), Trope.id)
    ).all()
    out: list[TrialInput] = []
    for trope_id, name, description in rows:
        works = service.linked_works(session, trope_id)
        if any(is_fallback_trope_name(name, list(w.genres), list(w.moods)) is not False for w in works):
            continue
        out.append(TrialInput(name, description, "existing", trope_id))
        if len(out) == count:
            break
    return out


def _nearest_any(session, vector: Sequence[float], *, reviewed: bool = True) -> tuple[str, float] | None:
    """The approved or proposed trope nearest to ``vector`` (what standardize_trope matches)."""
    distance = Trope.embedding.cosine_distance(list(vector))
    statement = select(Trope.name, distance).where(Trope.embedding.is_not(None)).order_by(distance).limit(1)
    if reviewed:
        statement = statement.where(Trope.status != service.REJECTED)
    row = session.execute(statement).first()
    return (row[0], round(float(row[1]), 4)) if row else None


def trial(
    inputs: Sequence[TrialInput],
    db_manager: DatabaseManager,
    discriminator: TropeDiscriminator | None,
    *,
    embed: Embedder | None,
    max_grounded_calls: int = DEFAULT_MAX_GROUNDED_CALLS,
    estimate: bool = False,
    reviewed: bool | None = None,
) -> list[TrialItem]:
    """Decide ``inputs`` as if each were proposed now. Every session is READ ONLY; model and
    embedding calls are made with no session open; nothing is written. Works on the schema
    before a4ff97e8b8da too (``reviewed`` False, probed when None): every trope approved.

    A name with no row is first screened as ``standardize_trope`` would see it: an exact name
    on record, or a trope within its semantic distance, would be linked, not proposed. Then
    the run's screens, then the discriminator under the cap. ``estimate`` stops before any
    model or embedding call.
    """
    items: list[TrialItem] = []
    grounded = 0
    if reviewed is None:
        with db_manager.get_session() as session:
            _read_only(session)
            reviewed = service.has_review_columns(session)
    for entry in inputs:
        vector: list[float] | None = None
        with db_manager.get_session() as session:
            _read_only(session)
            if entry.trope_id is None:
                existing = service.find_trope(session, entry.name, reviewed=reviewed)
                if existing is not None and existing.name == entry.name:
                    items.append(TrialItem(entry.name, entry.source, "screened", "already_a_trope", existing.status))
                    continue
            else:
                vector = service.stored_embedding(session, entry.trope_id)
        if vector is None and embed is not None and not estimate:
            try:
                vector = list(embed(entry.name))
            except Exception as error:  # noqa: BLE001 - tried without neighbours
                print(f"  (no embedding for {entry.name!r}: {type(error).__name__})")
        with db_manager.get_session() as session:
            _read_only(session)
            if entry.trope_id is None and vector is not None:
                near = _nearest_any(session, vector, reviewed=reviewed)
                if near is not None and near[1] <= SEMANTIC_LINK_DISTANCE:
                    items.append(
                        TrialItem(
                            entry.name, entry.source, "screened", "would_link_to_existing", f"{near[0]} ({near[1]})"
                        )
                    )
                    continue
            context = read_context(
                session,
                entry.name,
                description=entry.description,
                trope_id=entry.trope_id,
                vector=vector,
                reviewed=reviewed,
            )
        screened = screen(context)
        if screened is not None:
            detail = f"{screened.alias_to + ' | ' if screened.alias_to else ''}{screened.reason}"
            items.append(
                TrialItem(entry.name, entry.source, "screened", f"{screened.decision}_{screened.kind}", detail)
            )
            continue
        if estimate or grounded + WORST_CASE_GROUNDED_CALLS > max_grounded_calls:
            reason = "estimate only" if estimate else "over the grounded-call cap"
            items.append(TrialItem(entry.name, entry.source, "not_run", "would_discriminate", reason))
            grounded += WORST_CASE_GROUNDED_CALLS if estimate else 0
            continue
        try:
            outcome = discriminator.decide(to_proposal(context))
        except ProviderOutageError as error:
            items.append(TrialItem(entry.name, entry.source, "not_run", "provider_outage", str(error)))
            break
        grounded += outcome.calls.grounded
        verdict = outcome.result
        if isinstance(verdict, Verdict):
            detail = f"{verdict.alias_to or verdict.definition or ''} | {verdict.reason}".strip(" |")
            items.append(
                TrialItem(entry.name, entry.source, "discriminated", verdict.decision, detail, verdict.evidence)
            )
        else:
            detail = verdict.reason + (f": {verdict.detail}" if verdict.detail else "")
            items.append(TrialItem(entry.name, entry.source, "discriminated", "deferred", detail, verdict.evidence))
    return items


# --- owner commands -------------------------------------------------------------------------------------


def _find(session, name: str) -> service.TropeRow:
    row = service.find_trope(session, name)
    if row is None:
        raise service.DecisionError(f"no trope named {name!r} (or more than one in another case)")
    return row


def owner_decide(
    db_manager: DatabaseManager,
    *,
    name: str,
    decision: str,
    reason: str,
    alias_to: str | None = None,
    definition: str | None = None,
    embed: Embedder | None = None,
) -> service.DecisionResult:
    """Decide one trope by hand. An accept of a trope stored without an embedding embeds its
    name first (with no session open)."""
    vector = None
    if decision == service.ACCEPT:
        with db_manager.get_session() as session:
            row = _find(session, name)
        if not row.has_embedding:
            if embed is None:
                raise service.DecisionError(f"{row.name!r} has no embedding and no embedder was given")
            vector = list(embed(row.name))
    with db_manager.get_session() as session:
        row = _find(session, name)
        target = _find(session, alias_to).id if alias_to else None
        return service.decide(
            session,
            row.id,
            decision,
            decided_by=service.OWNER,
            reason=reason,
            alias_to=target,
            definition=definition,
            embedding=vector,
        )


def owner_remove(
    db_manager: DatabaseManager, *, name: str, reason: str, alias_to: str | None = None
) -> service.DecisionResult:
    """Remove one approved trope."""
    with db_manager.get_session() as session:
        row = _find(session, name)
        target = _find(session, alias_to).id if alias_to else None
        return service.remove(session, row.id, reason=reason, alias_to=target)


# --- command line ----------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Tropes: proposed tropes, the discriminator, the digest.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="the proposed tropes")

    run_parser = commands.add_parser("run", help="screen and decide the proposed tropes (paid)")
    run_parser.add_argument("--max-grounded-calls", type=int, default=DEFAULT_MAX_GROUNDED_CALLS)
    run_parser.add_argument("--retry-after-days", type=int, default=DEFAULT_RETRY_AFTER_DAYS)
    run_parser.add_argument("--dry-run", action="store_true", help="what would be screened and tried; no call")

    trial_parser = commands.add_parser("trial", help="decide names as if proposed; read-only, writes nothing")
    source = trial_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path, help="a JSON file of names")
    source.add_argument("--existing", type=int, metavar="N", help="N approved tropes linked by one work each")
    source.add_argument("--proposed", action="store_true", help="the proposed queue, without deciding it")
    trial_parser.add_argument("--max-grounded-calls", type=int, default=DEFAULT_MAX_GROUNDED_CALLS)
    trial_parser.add_argument("--estimate", action="store_true", help="screen only; no model or embedding call")
    trial_parser.add_argument("--out", type=Path, help="write the results as JSON here")

    decide_parser = commands.add_parser("decide", help="the owner decides a trope")
    decide_parser.add_argument("--name", required=True)
    decide_parser.add_argument("decision", choices=[service.ACCEPT, service.ALIAS, service.REJECT])
    decide_parser.add_argument("--reason", required=True)
    decide_parser.add_argument("--alias-to")
    decide_parser.add_argument("--definition")

    remove_parser = commands.add_parser("remove", help="the owner removes an approved trope")
    remove_parser.add_argument("--name", required=True)
    remove_parser.add_argument("--reason", required=True)
    remove_parser.add_argument("--alias-to")

    digest_parser = commands.add_parser("digest", help="send the weekly trope digest")
    digest_parser.add_argument("--dry-run", action="store_true", help="print it; send and record nothing")
    return parser


def utf8_output(stream=None) -> None:
    """Print UTF-8 whatever the console's code page: trope names hold arrows and dashes, and a
    Windows console (cp1252) raised UnicodeEncodeError on the first one, ending the run. Never
    fatal now; a reader decoding with another code page sees mojibake for those characters
    (set PYTHONIOENCODING or read the --out JSON, which is UTF-8)."""
    stream = stream if stream is not None else sys.stdout
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is not None:
        # A stream already read from, or a closed one, keeps its encoding.
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8", errors="replace")


def _default_embedder() -> Embedder:
    # The same embedding standardize_trope stores: the name alone, on the shared cache.
    from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding

    return lambda value: get_cached_embedding(EMBED_MODEL, value)


def main(
    argv: Sequence[str] | None = None,
    *,
    db_manager: DatabaseManager | None = None,
    discriminator: TropeDiscriminator | None = None,
    embed: Embedder | None = None,
) -> int:
    """Run one subcommand. Returns the process exit status."""
    utf8_output()
    args = build_parser().parse_args(argv)
    db_manager = db_manager or DatabaseManager()
    if args.command == "trial":
        return _main_trial(args, db_manager, discriminator, embed)
    with db_manager.get_session() as session:
        _read_only(session)
        reviewed = service.has_review_columns(session)
    if not reviewed:
        # The schema before a4ff97e8b8da: every trope is approved and nothing can be proposed.
        # A paid run exits non-zero, so a probe that ever misreads a migrated database is loud
        # in the job's status instead of a silent daily "nothing to do".
        if args.command == "list" or (args.command == "run" and args.dry_run):
            print(f"0 proposed trope(s): migration {service.MIGRATION} is not applied; every trope is approved.")
            return EXIT_OK
        print(f"REFUSED: {args.command} needs migration {service.MIGRATION} (no trope review columns yet).")
        return EXIT_REFUSED
    if args.command == "list":
        with db_manager.get_session() as session:
            proposed = service.list_proposed(session)
        for item in proposed:
            last = item.last_attempt.isoformat() if item.last_attempt else "never"
            print(f"{item.row.name}\tlinks {item.links}\tlast attempt {last}")
        print(f"{len(proposed)} proposed trope(s)")
        return EXIT_OK
    if args.command == "run":
        from agentic_librarian.style_vocab.trial import capture_usage

        if not args.dry_run:
            discriminator = discriminator or TropeDiscriminator.from_settings()
            embed = embed or _default_embedder()
        try:
            # A job has no signed-in user: usage rows cannot be written.
            with capture_usage():
                result = run(
                    db_manager,
                    discriminator,
                    embed=embed,
                    max_grounded_calls=args.max_grounded_calls,
                    retry_after_days=args.retry_after_days,
                    dry_run=args.dry_run,
                )
        except RunRefusedError as error:
            print(f"REFUSED: {error}")
            return EXIT_REFUSED
        return result.exit_code
    if args.command == "decide":
        try:
            decided = owner_decide(
                db_manager,
                name=args.name,
                decision=args.decision,
                reason=args.reason,
                alias_to=args.alias_to,
                definition=args.definition,
                embed=embed or (_default_embedder() if args.decision == service.ACCEPT else None),
            )
        except service.DecisionError as error:
            print(f"REFUSED: {error}")
            return EXIT_REFUSED
        print(f"{decided.decision}: now {decided.status}; links moved {decided.links_repointed}")
        return EXIT_OK
    if args.command == "remove":
        try:
            removed = owner_remove(db_manager, name=args.name, reason=args.reason, alias_to=args.alias_to)
        except service.DecisionError as error:
            print(f"REFUSED: {error}")
            return EXIT_REFUSED
        print(
            f"removed: links moved {removed.links_repointed}, aliases re-pointed {removed.aliases_repointed}; "
            "re-approve with `decide accept` to undo"
        )
        return EXIT_OK
    from agentic_librarian.trope_vocab import digest

    return digest.main(db_manager, dry_run=args.dry_run)


def _main_trial(args, db_manager: DatabaseManager, discriminator, embed) -> int:
    from agentic_librarian.etl.style_vocabulary import search_summary
    from agentic_librarian.style_vocab.trial import capture_usage

    with db_manager.get_session() as session:
        _read_only(session)
        reviewed = service.has_review_columns(session)
        if args.proposed and not reviewed:
            print(f"REFUSED: no proposed tropes before migration {service.MIGRATION}; try --existing or --input.")
            return EXIT_REFUSED
        if args.input:
            inputs = read_trial_input(args.input)
        elif args.proposed:
            inputs = [
                TrialInput(p.row.name, p.row.description, "proposed", p.row.id) for p in service.list_proposed(session)
            ]
        else:
            inputs = sample_existing(session, args.existing, reviewed=reviewed)
    if not reviewed:
        print(f"migration {service.MIGRATION} is not applied: every trope is read as approved, with no alias.")
    if not args.estimate:
        discriminator = discriminator or TropeDiscriminator.from_settings()
        embed = embed or _default_embedder()
    with capture_usage() as usage:
        items = trial(
            inputs,
            db_manager,
            discriminator,
            embed=None if args.estimate else embed,
            max_grounded_calls=args.max_grounded_calls,
            estimate=args.estimate,
            reviewed=reviewed,
        )
    counts: dict[str, int] = {}
    for item in items:
        counts[item.result] = counts.get(item.result, 0) + 1
        print(f"{item.result:24} {item.source}: {item.name[:60]!r} {item.detail[:140]}")
    print("summary: " + ", ".join(f"{key} {value}" for key, value in sorted(counts.items())))
    searches = search_summary(items)
    print(
        f"research calls {searches['research_calls']}, search fired on {searches['fired']}; missed: record "
        f"absent {searches['missed']['absent']}, empty {searches['missed']['empty']}, "
        f"unreported {searches['missed']['unreported']}"
    )
    if args.out:
        args.out.write_text(
            json.dumps(
                {
                    "items": [item.to_dict() for item in items],
                    "counts": counts,
                    "searches": searches,
                    "usage": usage.to_list(),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"written: {args.out}")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
