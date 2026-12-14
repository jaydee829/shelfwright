"""The style vocabulary's operator tool and scheduled job (GH #72, ADR-085).

Subcommands (``python -m agentic_librarian.etl.style_vocabulary <command>``, or
``scripts/style_vocabulary.py``):

    list       the proposed tags, with how many entities link each and the last attempt
    run        the discriminator over the proposed tags, under a cap on grounded calls
               (``--dry-run`` lists what it would try and the worst-case calls; no model call)
    trial      decide proposals read from a JSON file; writes NOTHING to the database
    decide     the owner accepts, aliases or rejects a tag by hand (or re-approves one)
    remove     the owner removes an approved tag, optionally as an alias of another
    digest     send the weekly digest (``--dry-run`` prints it)

``run`` is the daily Cloud Run job (infra/12-style-vocabulary-jobs.sh). For each proposed
tag, oldest attempt first, it reads what the discriminator needs in one short session
(the field's approved tags and their stored embeddings, the lookups, the names of up to five
entities that suggested the tag), embeds with no session open, makes the model calls with no
session open, and writes the decision through ``service.decide`` (or notes a deferral
through ``service.record_deferred``) in its own short transaction, then recomputes each
affected author's blended profile in a transaction of its own. Rules:

* It decides only ``proposed`` tags, never a scale, never across fields (``service.decide``
  refuses; the refusal is logged as a deferral, so it waits like one).
* A database error while applying a verdict is retried once (the verdict is in hand), then
  logged as a deferral; it never ends the run.
* A tag deferred less than ``--retry-after-days`` ago (3) is not tried again yet, so a
  proposal the model cannot settle does not take the cap every day.
* ``--max-grounded-calls`` (50) is the cap; each proposal reserves its worst case
  (``discriminator.WORST_CASE_GROUNDED_CALLS``) before it starts. Grounding on Gemini 3+ is
  billed per search query, 5,000 a month free across the account, shared with production
  enrichment and the re-scout (ADR-089).
* A provider outage stops the run (exit 2) without recording anything for that proposal.
* One run at a time: a session-level advisory lock; a second run refuses (exit 1) and
  spends nothing.
* Links a concurrent scout stored to a tag just aliased are moved at the start and the end
  of each run (``service.repoint_aliased_links``).
* Every approved tag gets an embedding (ADR-085 amendment). An accept, by the run or by the
  owner's ``decide``, embeds the tag from its stored row once the decision has committed; a
  failed embedding leaves the tag approved, prints a WARNING naming it, and never undoes the
  decision. Each run first embeds every approved tag still without one (a failed embedding,
  or tags a migration inserted), and reports the count.

What is compared: only the vocabulary. Legacy free-text styles are never read here; the
trial can take them as sample inputs ("what if this were proposed?").
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from agentic_librarian.db.models import Author, Edition, Narrator, StyleVocabularyTag, Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.style_vocab import discriminator as disc
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.discriminator import Deferral, Discriminator, Outcome, Proposal, Verdict
from agentic_librarian.style_vocab.outage import ProviderOutageError
from agentic_librarian.style_vocab.service import ProposedTag, VocabularyTagRow
from agentic_librarian.style_vocab.tag_embeddings import BACKFILL_COMMAND, FillResult, embedding_text, fill_missing
from agentic_librarian.style_vocab.validation import (
    KnownNames,
    canonical_form,
    contains_name,
    match_key,
    shape_violations,
    validate_scout_output,
)
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

Embedder = Callable[[str], Sequence[float]]

DEFAULT_MAX_GROUNDED_CALLS = 50
DEFAULT_RETRY_AFTER_DAYS = 3
RUN_LOCK_NAMESPACE = 85
RUN_LOCK = text("SELECT pg_try_advisory_lock(:namespace, hashtext('style-discriminator-run'))")
RUN_UNLOCK = text("SELECT pg_advisory_unlock(:namespace, hashtext('style-discriminator-run'))")

EXIT_OK, EXIT_REFUSED, EXIT_OUTAGE = 0, 1, 2

_ENTITY_OF_SCOPE = {"book": Entity.WORK, "narrator": Entity.NARRATOR, "edition": Entity.EDITION}
_SCOPE_OF_INPUT = {
    "book": "book",
    "work": "book",
    "author": "book",
    "narrator": "narrator",
    "edition": "edition",
}


class RunRefusedError(RuntimeError):
    """Another discriminator run holds the lock; nothing was tried."""


# --- what the discriminator is told --------------------------------------------------------------------


def _style_field(scope: str, field_name: str, vocabulary: Vocabulary) -> StyleField | None:
    return vocabulary.get(_ENTITY_OF_SCOPE[scope], field_name)


@dataclass(frozen=True)
class Context:
    """One proposal's inputs before embedding: read from the database, or built for the trial.

    ``approved`` keeps each approved tag's id and stored embedding (None when none).
    """

    name: str
    scope: str
    field: str
    description: str
    closed: bool
    approved: tuple[tuple[str, str, list[float] | None], ...]
    other_fields: tuple[str, ...]
    aliases: tuple[tuple[str, str], ...]
    samples: tuple[str, ...]
    vocabulary_id: UUID | None = None


def _sample_names(session, owners: Sequence[tuple[Entity, UUID]]) -> tuple[str, ...]:
    names: list[str] = []
    for entity, owner_id in owners:
        if entity is Entity.WORK:
            value = session.execute(select(Work.title).where(Work.id == owner_id)).scalar_one_or_none()
        elif entity is Entity.EDITION:
            value = session.execute(
                select(Work.title).join(Edition, Edition.work_id == Work.id).where(Edition.id == owner_id)
            ).scalar_one_or_none()
        elif entity is Entity.AUTHOR:
            value = session.execute(select(Author.name).where(Author.id == owner_id)).scalar_one_or_none()
        else:
            value = session.execute(select(Narrator.name).where(Narrator.id == owner_id)).scalar_one_or_none()
        if value:
            names.append(value)
    return tuple(names)


def read_context(session, row: VocabularyTagRow, vocabulary: Vocabulary) -> Context | None:
    """What the discriminator needs about one vocabulary row, from the database; None when
    the row's field is not in ``vocabulary``."""
    style_field = _style_field(row.entity, row.field, vocabulary)
    if style_field is None:
        return None
    approved = service.approved_tags(session, row.entity, row.field)
    vectors = service.approved_tag_embeddings(session, row.entity, row.field)
    other_fields = tuple(
        f.name
        for f in vocabulary.fields_for(_ENTITY_OF_SCOPE[row.entity])
        if f.name != row.field
        and (found := service.find_tag(session, row.entity, f.name, row.name)) is not None
        and found.status == service.APPROVED
    )
    names = {tag.id: tag.name for tag in approved}
    key = disc.loose_key(row.name)
    rejected = session.execute(
        select(StyleVocabularyTag.name, StyleVocabularyTag.alias_to).where(
            StyleVocabularyTag.entity == row.entity,
            StyleVocabularyTag.field == row.field,
            StyleVocabularyTag.status == service.REJECTED,
            StyleVocabularyTag.alias_to.is_not(None),
        )
    ).all()
    aliases = tuple(
        (name, names[target]) for name, target in rejected if target in names and disc.loose_key(name) == key
    )
    samples = _sample_names(session, service.linked_owners(session, row.id))
    return Context(
        name=row.name,
        scope=row.entity,
        field=row.field,
        description=style_field.description,
        closed=style_field.closed,
        approved=tuple((tag.name, tag.definition or "", vectors.get(tag.id)) for tag in approved),
        other_fields=other_fields,
        aliases=aliases,
        samples=samples,
        vocabulary_id=row.id,
    )


def to_proposal(context: Context, embed: Embedder | None) -> Proposal:
    """The proposal with its nearest approved tags of the same field. Embeds with no
    session open; without an embedder (or when embedding fails) it has no neighbours."""
    neighbours: list = []
    if embed is not None and context.approved:
        try:
            vector = embed(embedding_text(context.field, context.name, None))
            others = {
                name: stored if stored is not None else embed(embedding_text(context.field, name, definition))
                for name, definition, stored in context.approved
            }
            neighbours = disc.nearest(vector, others)
        except Exception as error:  # noqa: BLE001 - distance is a hint; the decision does not need it
            print(f"  (no embedding distances for {context.field}: {context.name}: {type(error).__name__})")
    return Proposal(
        name=context.name,
        scope=context.scope,
        field=context.field,
        description=context.description,
        approved=tuple((name, definition) for name, definition, _stored in context.approved),
        closed=context.closed,
        neighbours=tuple(neighbours),
        other_fields=context.other_fields,
        aliases=context.aliases,
        samples=context.samples,
        vocabulary_id=context.vocabulary_id,
    )


# --- run -----------------------------------------------------------------------------------------------


@dataclass
class RunResult:
    """What a run did."""

    decided: list[tuple[Proposal, Verdict]] = field(default_factory=list)
    deferred: list[tuple[Proposal, Deferral]] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    skipped_recent: int = 0
    not_started: int = 0
    grounded_calls: int = 0
    calls: int = 0
    links_repointed_by_sweep: int = 0
    outage: str | None = None
    # The safety net at the start of the run: approved tags it embedded, and those it could
    # not (on a dry run: every approved tag without an embedding).
    tags_embedded: int = 0
    tags_left: tuple[str, ...] = ()
    # Tags this run accepted whose embedding failed; the next run's safety net retries them.
    accepted_without_embedding: list[str] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return EXIT_OUTAGE if self.outage else EXIT_OK


def recompute_authors(db_manager: DatabaseManager, authors: Sequence[UUID]) -> int:
    """Recompute each author's blended profile in its own transaction. Returns how many failed."""
    failed = 0
    for author_id in authors:
        try:
            with db_manager.get_session() as session:
                service.recompute_author_profile(session, author_id)
        except Exception as error:  # noqa: BLE001 - one author must not stop the rest
            failed += 1
            print(f"  could not recompute author {author_id}: {type(error).__name__}: {error}")
    return failed


def _sweep(db_manager: DatabaseManager) -> int:
    """Move links left on aliased tags. Never raises: a failed sweep is retried next run."""
    try:
        with db_manager.get_session() as session:
            result = service.repoint_aliased_links(session)
    except DBAPIError as error:
        print(f"  alias sweep failed, retried next run: {type(error).__name__}: {error}")
        return 0
    if result is None:
        return 0
    recompute_authors(db_manager, result.affected_authors)
    return result.links_repointed + result.links_merged


def _note_deferred(db_manager: DatabaseManager, proposal: Proposal, reason: str, evidence: Mapping | None) -> bool:
    """Log a deferral, so the proposal waits ``--retry-after-days`` instead of coming first
    tomorrow. False when the tag is no longer proposed, or the database refused."""
    try:
        with db_manager.get_session() as session:
            return service.record_deferred(
                session, proposal.vocabulary_id, reason=reason[: service.REASON_MAX], evidence=evidence
            )
    except DBAPIError as error:
        print(f"  could not note the deferral: {type(error).__name__}: {error}")
        return False


def _embed_accepted(db_manager: DatabaseManager, vocabulary_id: UUID, embed: Embedder | None, label: str) -> FillResult:
    """Embed a tag just accepted, from its stored row, after the decision committed.

    After, not inside: `service` never calls an embedder and no embedding call is made with a
    session open (GH #123). Building the text from the stored row (the canonical name, the
    definition as `decide` cleaned it) gives the exact vector the backfill command would. A
    re-approved tag whose embedding still matches its definition is not embedded again.
    """
    if embed is not None:
        filled = fill_missing(db_manager, embed, ids=[vocabulary_id])
        # A failed read leaves `left` empty: whether the tag has an embedding is unknown.
        return FillResult(left=(label,), error=filled.error) if filled.error and not filled.left else filled
    try:
        with db_manager.get_session() as session:
            missing = service.tags_without_embedding(session, ids=[vocabulary_id])
    except DBAPIError:
        missing = True
    return FillResult(left=(label,), error="no embedder") if missing else FillResult()


def _some(labels: Sequence[str], limit: int = 10) -> str:
    shown = ", ".join(labels[:limit])
    return shown if len(labels) <= limit else f"{shown} and {len(labels) - limit} more"


def _embedding_warning(labels: Sequence[str], error: str | None) -> str:
    return (
        f"WARNING: {len(labels)} approved tag(s) still have no embedding ({error}): {_some(labels)}. "
        f"A free-text style request cannot reach them until `{BACKFILL_COMMAND}` runs; "
        "the next discriminator run retries them."
    )


def _fill_before_run(db_manager: DatabaseManager, embed: Embedder | None, dry_run: bool, result: RunResult) -> None:
    """The safety net: embed every approved tag that has none, before deciding anything.

    Catches whatever another path left unembedded: an accept whose embedding failed, or tags
    a migration inserted (a migration cannot call the embedder). Usually nothing; a handful
    of embedding calls when it is not.
    """
    if dry_run or embed is None:
        try:
            with db_manager.get_session() as session:
                pending = service.tags_without_embedding(session)
        except DBAPIError as error:
            print(f"  could not count tags without an embedding: {type(error).__name__}: {error}")
            return
        result.tags_left = tuple(f"{t.entity}/{t.field}: {t.name}" for t in pending)
        if pending:
            verb = "would embed" if dry_run else "no embedder: cannot embed"
            print(f"{verb} {len(pending)} approved tag(s) that have no embedding: {_some(result.tags_left)}")
        return
    filled = fill_missing(db_manager, embed)
    result.tags_embedded, result.tags_left = filled.embedded, filled.left
    if filled.embedded:
        print(f"embedded {filled.embedded} approved tag(s) that had no embedding")
    if filled.left:
        print(_embedding_warning(filled.left, filled.error))
    elif filled.error:
        print(f"WARNING: could not check for approved tags without an embedding ({filled.error})")


def _decide_with_retry(db_manager: DatabaseManager, proposal: Proposal, verdict: Verdict):
    """Apply a verdict; a transient database error (a deadlock, a dropped connection) is
    retried once with the verdict already in hand, so its model calls are not wasted."""
    for attempt in (1, 2):
        try:
            with db_manager.get_session() as session:
                alias_id = None
                if verdict.alias_to is not None:
                    target = service.find_tag(session, proposal.scope, proposal.field, verdict.alias_to)
                    alias_id = target.id if target else None
                return service.decide(
                    session,
                    proposal.vocabulary_id,
                    verdict.decision,
                    decided_by=service.DISCRIMINATOR,
                    reason=verdict.reason,
                    alias_to=alias_id,
                    definition=verdict.definition,
                    evidence=verdict.evidence,
                )
        except DBAPIError:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")  # pragma: no cover


def _apply(db_manager: DatabaseManager, outcome: Outcome, embed: Embedder | None, result: RunResult) -> None:
    proposal, verdict = outcome.proposal, outcome.result
    label = f"{proposal.scope}/{proposal.field}: {proposal.name}"
    if isinstance(verdict, Deferral):
        reason = verdict.reason if not verdict.detail else f"{verdict.reason}: {verdict.detail}"
        noted = _note_deferred(db_manager, proposal, reason, verdict.evidence)
        result.deferred.append((proposal, verdict))
        print(f"DEFERRED {label} - {verdict.reason}" + ("" if noted else " (nothing noted)"))
        return
    try:
        decided = _decide_with_retry(db_manager, proposal, verdict)
    except (service.DecisionError, DBAPIError) as error:
        # Logged as deferred, so a verdict the service refuses is not re-bought every day.
        result.refused.append((label, str(error)))
        _note_deferred(db_manager, proposal, f"refused: {error}", verdict.evidence)
        print(f"REFUSED {label} - {error}")
        return
    recompute_authors(db_manager, decided.affected_authors)
    result.decided.append((proposal, verdict))
    target = f" -> {verdict.alias_to}" if verdict.alias_to else ""
    print(
        f"{verdict.decision.upper()} {label}{target} - {verdict.reason} "
        f"(links moved {decided.links_repointed}, merged {decided.links_merged}, authors {len(decided.affected_authors)})"
    )
    if decided.status == service.APPROVED:
        embedded = _embed_accepted(db_manager, decided.vocabulary_id, embed, label)
        if embedded.left:
            result.accepted_without_embedding.extend(embedded.left)
            print(_embedding_warning(embedded.left, embedded.error))


def run(
    db_manager: DatabaseManager,
    discriminator: Discriminator | None,
    *,
    embed: Embedder | None,
    max_grounded_calls: int = DEFAULT_MAX_GROUNDED_CALLS,
    retry_after_days: int = DEFAULT_RETRY_AFTER_DAYS,
    dry_run: bool = False,
    now: datetime | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> RunResult:
    """Decide proposed tags until the cap, the list, or an outage stops the run.

    Raises:
        RunRefusedError: Another run holds the lock.
    """
    now = now or datetime.now(UTC)
    result = RunResult()
    lock = db_manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        if not lock.execute(RUN_LOCK, {"namespace": RUN_LOCK_NAMESPACE}).scalar():
            raise RunRefusedError("another style discriminator run holds the lock; nothing was tried")
        if not dry_run:
            result.links_repointed_by_sweep += _sweep(db_manager)
        _fill_before_run(db_manager, embed, dry_run, result)
        with db_manager.get_session() as session:
            proposed = service.list_proposed(session)
        cutoff = now - timedelta(days=retry_after_days)
        due: list[ProposedTag] = []
        for tag in proposed:
            if tag.last_attempt is not None and tag.last_attempt > cutoff:
                result.skipped_recent += 1
            else:
                due.append(tag)
        print(f"proposed tags: {len(proposed)}; due now: {len(due)}; deferred recently: {result.skipped_recent}")
        for index, tag in enumerate(due):
            if result.grounded_calls + disc.WORST_CASE_GROUNDED_CALLS > max_grounded_calls:
                result.not_started = len(due) - index
                break
            if dry_run:
                print(f"would try {tag.row.entity}/{tag.row.field}: {tag.row.name} (linked {tag.links})")
                result.grounded_calls += disc.WORST_CASE_GROUNDED_CALLS
                continue
            with db_manager.get_session() as session:
                row = service.get_tag(session, tag.row.id)
                context = read_context(session, row, vocabulary) if row and row.status == service.PROPOSED else None
            if context is None:
                continue
            proposal = to_proposal(context, embed)
            try:
                outcome = discriminator.decide(proposal)
            except ProviderOutageError as error:
                result.outage = str(error)
                result.not_started = len(due) - index
                print(f"STOPPED: provider outage at {proposal.field}: {proposal.name}: {error}")
                break
            result.grounded_calls += outcome.calls.grounded
            result.calls += outcome.calls.total
            _apply(db_manager, outcome, embed, result)
        if not dry_run:
            result.links_repointed_by_sweep += _sweep(db_manager)
    finally:
        try:
            lock.execute(RUN_UNLOCK, {"namespace": RUN_LOCK_NAMESPACE})
        finally:
            lock.close()
    print(
        f"decided {len(result.decided)}, deferred {len(result.deferred)}, refused {len(result.refused)}, "
        f"not started {result.not_started}; grounded calls {result.grounded_calls}, calls {result.calls}"
        + (" (dry run: worst case, no call made)" if dry_run else "")
        + f"; tags embedded before the run {result.tags_embedded}, left without one {len(result.tags_left)}"
        + f", accepted without one {len(result.accepted_without_embedding)}"
    )
    return result


# --- trial ---------------------------------------------------------------------------------------------


@dataclass
class TrialItem:
    """One input of the trial and what became of it."""

    scope: str
    field: str | None
    name: str
    stage: str  # screened | discriminated | not_run
    result: str
    detail: str = ""
    evidence: Mapping | None = None

    def to_dict(self) -> dict:
        return {
            "scope": self.scope,
            "field": self.field,
            "name": self.name,
            "stage": self.stage,
            "result": self.result,
            "detail": self.detail,
            "evidence": dict(self.evidence) if self.evidence else None,
        }


def read_trial_input(path: Path) -> list[tuple[str, str | None, str]]:
    """(scope, field or None, name) for every entry of a trial file.

    Takes a list of objects, or an object whose values are such lists. Each object names the
    value as ``name``, its scope as ``entity`` (book, work, author, narrator, edition) or as
    ``category`` (the legacy styles' Work / Author / Narrator), and optionally ``field``.
    Anything else in an object (titles, counts) is ignored.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = list(data.values()) if isinstance(data, dict) else [data]
    entries = []
    for group in groups:
        for item in group if isinstance(group, list) else []:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            raw_scope = str(item.get("entity") or item.get("category") or "").lower()
            scope = _SCOPE_OF_INPUT.get(raw_scope)
            if scope is None:
                continue
            entries.append((scope, item.get("field") or None, item["name"]))
    return entries


def _screen(scope: str, field_name: str | None, name: str, vocabulary: Vocabulary) -> TrialItem | None:
    """What the content rules and the vocabulary settle without a model call; None when the
    value would become a proposal for the discriminator."""
    entity = _ENTITY_OF_SCOPE[scope]
    if field_name is None:
        matches = [
            f"{f.name}: {result.accepted[f.name][0]}"
            for f in vocabulary.fields_for(entity)
            if (result := validate_scout_output({f.name: name}, entity, vocabulary=vocabulary)).accepted.get(f.name)
        ]
        if matches:
            return TrialItem(scope, None, name, "screened", "already_a_tag", "; ".join(matches))
        candidate = canonical_form(name)
        broken = [r.value for r in shape_violations(candidate) if r.value not in ("whitespace", "title_case")]
        if contains_name(candidate, KnownNames(), vocabulary.words()):
            broken.append("name")
        if broken:
            return TrialItem(scope, None, name, "screened", "refused_by_validator", broken[0])
        return TrialItem(scope, None, name, "not_run", "needs_a_field", "give --legacy-field to discriminate it")
    if vocabulary.get(entity, field_name) is None:
        return TrialItem(scope, field_name, name, "screened", "unknown_field")
    result = validate_scout_output({field_name: name}, entity, vocabulary=vocabulary)
    if result.accepted.get(field_name):
        return TrialItem(scope, field_name, name, "screened", "already_a_tag", result.accepted[field_name][0])
    if result.rejections:
        return TrialItem(scope, field_name, name, "screened", "refused_by_validator", result.rejections[0].rule.value)
    return None


def search_summary(items: Sequence[TrialItem]) -> dict:
    """Research calls made, how many the provider shows a search for, and every miss by its
    grounding record: ``absent`` (no grounding metadata) or ``empty`` (metadata, no query)."""
    missed = dict.fromkeys(disc.RECORD_KINDS, 0)
    calls = 0
    for item in items:
        evidence = item.evidence or {}
        calls += int(evidence.get("research_attempts") or 0)
        for attempt in evidence.get("missed_attempts") or ():
            missed[attempt.get("grounding_record") or "unreported"] += 1
    return {"research_calls": calls, "fired": calls - sum(missed.values()), "missed": missed}


def trial_context(scope: str, field_name: str, name: str, vocabulary: Vocabulary) -> Context:
    """A proposal's context from a vocabulary alone (no database, no samples)."""
    entity = _ENTITY_OF_SCOPE[scope]
    style_field = vocabulary.get(entity, field_name)
    key = match_key(canonical_form(name))
    loose = disc.loose_key(name)
    other_fields = tuple(
        f.name
        for f in vocabulary.fields_for(entity)
        if f.name != field_name and any(match_key(t) == key for t in f.approved_names)
    )
    aliases = tuple(
        (tag.name, tag.alias_to)
        for tag in style_field.tags
        if tag.alias_to and tag.alias_to in style_field.approved_names and disc.loose_key(tag.name) == loose
    )
    return Context(
        name=canonical_form(name),
        scope=scope,
        field=field_name,
        description=style_field.description,
        closed=style_field.closed,
        approved=tuple((t.name, t.definition, None) for t in style_field.approved_tags),
        other_fields=other_fields,
        aliases=aliases,
        samples=(),
    )


def trial(
    entries: Sequence[tuple[str, str | None, str]],
    discriminator: Discriminator | None,
    *,
    embed: Embedder | None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    legacy_field: str | None = None,
    max_grounded_calls: int = DEFAULT_MAX_GROUNDED_CALLS,
    estimate: bool = False,
) -> list[TrialItem]:
    """Decide proposals from a file. Opens no database session and writes nothing.

    Each entry is first screened as a scout's value would be (the validator, then the
    vocabulary); only what would become a proposal reaches the discriminator, under the cap.
    ``estimate`` stops before any model or embedding call and marks what would be tried.
    """
    items: list[TrialItem] = []
    grounded = 0
    seen: set[tuple[str, str, str]] = set()
    for scope, field_name, name in entries:
        field_name = field_name or legacy_field
        screened = _screen(scope, field_name, name, vocabulary)
        if screened is not None:
            items.append(screened)
            continue
        key = (scope, field_name, match_key(canonical_form(name)))
        if key in seen:
            items.append(TrialItem(scope, field_name, name, "screened", "duplicate", "decided once above"))
            continue
        seen.add(key)
        if estimate or grounded + disc.WORST_CASE_GROUNDED_CALLS > max_grounded_calls:
            reason = "estimate only" if estimate else "over the grounded-call cap"
            items.append(TrialItem(scope, field_name, name, "not_run", "would_discriminate", reason))
            grounded += disc.WORST_CASE_GROUNDED_CALLS if estimate else 0
            continue
        proposal = to_proposal(trial_context(scope, field_name, name, vocabulary), embed)
        try:
            outcome = discriminator.decide(proposal)
        except ProviderOutageError as error:
            items.append(TrialItem(scope, field_name, name, "not_run", "provider_outage", str(error)))
            break
        grounded += outcome.calls.grounded
        verdict = outcome.result
        if isinstance(verdict, Verdict):
            detail = verdict.alias_to or verdict.definition or ""
            items.append(
                TrialItem(
                    scope,
                    field_name,
                    name,
                    "discriminated",
                    verdict.decision,
                    f"{detail} | {verdict.reason}".strip(" |"),
                    verdict.evidence,
                )
            )
        else:
            detail = f"{verdict.reason}" + (f": {verdict.detail}" if verdict.detail else "")
            items.append(TrialItem(scope, field_name, name, "discriminated", "deferred", detail, verdict.evidence))
    return items


# --- owner commands -------------------------------------------------------------------------------------


def _find(session, scope: str, field_name: str, name: str) -> VocabularyTagRow:
    row = service.find_tag(session, scope, field_name, name)
    if row is None:
        raise service.DecisionError(f"no {scope} {field_name!r} tag named {name!r}")
    return row


@dataclass(frozen=True)
class OwnerDecision:
    """What `owner_decide` did: the decision, and for an accept what became of the embedding."""

    decided: service.DecisionResult
    embedding: FillResult | None = None


def owner_decide(
    db_manager: DatabaseManager,
    *,
    scope: str,
    field_name: str,
    name: str,
    decision: str,
    reason: str,
    alias_to: str | None = None,
    definition: str | None = None,
    embed: Embedder | None = None,
) -> OwnerDecision:
    """Decide one tag by hand, then recompute the affected authors and, for an accept, embed
    the tag from its stored row (approve-and-warn: a failed embedding is reported in
    ``embedding``, never raised; the decision stands)."""
    with db_manager.get_session() as session:
        row = _find(session, scope, field_name, name)
        target = _find(session, scope, field_name, alias_to).id if alias_to else None
        decided = service.decide(
            session,
            row.id,
            decision,
            decided_by=service.OWNER,
            reason=reason,
            alias_to=target,
            definition=definition,
        )
    recompute_authors(db_manager, decided.affected_authors)
    embedding = None
    if decided.status == service.APPROVED:
        embedding = _embed_accepted(db_manager, decided.vocabulary_id, embed, f"{scope}/{field_name}: {row.name}")
    return OwnerDecision(decided, embedding)


def owner_remove(
    db_manager: DatabaseManager, *, scope: str, field_name: str, name: str, reason: str, alias_to: str | None = None
) -> service.DecisionResult:
    """Remove one approved tag, then recompute the affected authors."""
    with db_manager.get_session() as session:
        row = _find(session, scope, field_name, name)
        target = _find(session, scope, field_name, alias_to).id if alias_to else None
        removed = service.remove(session, row.id, reason=reason, alias_to=target)
    recompute_authors(db_manager, removed.affected_authors)
    return removed


# --- command line ----------------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Style vocabulary: proposed tags, the discriminator, the digest.")
    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("list", help="the proposed tags")

    run_parser = commands.add_parser("run", help="the discriminator over the proposed tags (paid)")
    run_parser.add_argument("--max-grounded-calls", type=int, default=DEFAULT_MAX_GROUNDED_CALLS)
    run_parser.add_argument("--retry-after-days", type=int, default=DEFAULT_RETRY_AFTER_DAYS)
    run_parser.add_argument("--dry-run", action="store_true", help="list what would be tried; no model call")

    trial_parser = commands.add_parser("trial", help="decide proposals from a JSON file; writes no database row")
    trial_parser.add_argument("--input", type=Path, required=True)
    trial_parser.add_argument("--legacy-field", help="the field to try entries that name none")
    trial_parser.add_argument("--from-db", action="store_true", help="read the live vocabulary (read-only)")
    trial_parser.add_argument("--max-grounded-calls", type=int, default=DEFAULT_MAX_GROUNDED_CALLS)
    trial_parser.add_argument("--estimate", action="store_true", help="screen only; no model or embedding call")
    trial_parser.add_argument("--no-embeddings", action="store_true", help="no distances (no embedding calls)")
    trial_parser.add_argument("--out", type=Path, help="write the results as JSON here")

    for name, help_text in (("decide", "the owner decides a tag"), ("remove", "the owner removes an approved tag")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--scope", choices=["book", "narrator", "edition"], required=True)
        sub.add_argument("--field", required=True)
        sub.add_argument("--name", required=True)
        sub.add_argument("--reason", required=True)
        sub.add_argument("--alias-to")
        if name == "decide":
            sub.add_argument("decision", choices=[service.ACCEPT, service.ALIAS, service.REJECT])
            sub.add_argument("--definition")

    digest_parser = commands.add_parser("digest", help="send the weekly digest")
    digest_parser.add_argument("--dry-run", action="store_true", help="print it; send and record nothing")
    return parser


def _default_embedder() -> Embedder:
    from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding

    return lambda value: get_cached_embedding(EMBED_MODEL, value)


def main(
    argv: Sequence[str] | None = None,
    *,
    db_manager: DatabaseManager | None = None,
    discriminator: Discriminator | None = None,
    embed: Embedder | None = None,
) -> int:
    """Run one subcommand. Returns the process exit status."""
    args = build_parser().parse_args(argv)
    if args.command == "trial":
        return _main_trial(args, db_manager, discriminator, embed)
    db_manager = db_manager or DatabaseManager()
    if args.command == "list":
        with db_manager.get_session() as session:
            proposed = service.list_proposed(session)
        for tag in proposed:
            last = tag.last_attempt.isoformat() if tag.last_attempt else "never"
            print(f"{tag.row.entity}\t{tag.row.field}\t{tag.row.name}\tlinks {tag.links}\tlast attempt {last}")
        print(f"{len(proposed)} proposed tag(s)")
        return EXIT_OK
    if args.command == "run":
        from agentic_librarian.style_vocab.trial import capture_usage

        if not args.dry_run:
            discriminator = discriminator or Discriminator.from_settings()
            embed = embed or _default_embedder()
        try:
            # A job has no signed-in user: usage rows cannot be written (see the embed command).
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
        from agentic_librarian.style_vocab.trial import capture_usage

        if args.decision == service.ACCEPT:
            embed = embed or _default_embedder()
        try:
            # An operator run has no signed-in user: usage rows cannot be written (see the embed command).
            with capture_usage():
                outcome = owner_decide(
                    db_manager,
                    scope=args.scope,
                    field_name=args.field,
                    name=args.name,
                    decision=args.decision,
                    reason=args.reason,
                    alias_to=args.alias_to,
                    definition=args.definition,
                    embed=embed,
                )
        except service.DecisionError as error:
            print(f"REFUSED: {error}")
            return EXIT_REFUSED
        decided = outcome.decided
        print(f"{decided.decision}: now {decided.status}; links moved {decided.links_repointed}")
        if outcome.embedding is not None:
            if outcome.embedding.left:
                print(_embedding_warning(outcome.embedding.left, outcome.embedding.error))
            else:
                print("embedding stored" if outcome.embedding.embedded else "embedding already stored")
        return EXIT_OK
    if args.command == "remove":
        try:
            removed = owner_remove(
                db_manager,
                scope=args.scope,
                field_name=args.field,
                name=args.name,
                reason=args.reason,
                alias_to=args.alias_to,
            )
        except service.DecisionError as error:
            print(f"REFUSED: {error}")
            return EXIT_REFUSED
        print(
            f"removed: links moved {removed.links_repointed}, aliases re-pointed {removed.aliases_repointed}; "
            "re-approve with `decide accept` to undo"
        )
        return EXIT_OK
    from agentic_librarian.style_vocab import digest

    return digest.main(db_manager, dry_run=args.dry_run)


def _main_trial(args, db_manager, discriminator, embed) -> int:
    vocabulary = SEED_VOCABULARY
    if args.from_db:
        db_manager = db_manager or DatabaseManager()
        with db_manager.get_session() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            vocabulary = service.load_vocabulary(session)
    entries = read_trial_input(args.input)
    if not args.estimate:
        discriminator = discriminator or Discriminator.from_settings()
        if not args.no_embeddings:
            embed = embed or _default_embedder()
    from agentic_librarian.style_vocab.trial import capture_usage

    with capture_usage():
        items = trial(
            entries,
            discriminator,
            embed=None if args.no_embeddings or args.estimate else embed,
            vocabulary=vocabulary,
            legacy_field=args.legacy_field,
            max_grounded_calls=args.max_grounded_calls,
            estimate=args.estimate,
        )
    counts: dict[str, int] = {}
    for item in items:
        counts[item.result] = counts.get(item.result, 0) + 1
        print(f"{item.result:22} {item.scope}/{item.field or '-'}: {item.name[:60]!r} {item.detail[:120]}")
    print("summary: " + ", ".join(f"{key} {value}" for key, value in sorted(counts.items())))
    searches = search_summary(items)
    print(
        f"research calls {searches['research_calls']}, search fired on {searches['fired']}; missed: record "
        f"absent {searches['missed']['absent']}, empty {searches['missed']['empty']}, "
        f"unreported {searches['missed']['unreported']}"
    )
    if args.out:
        args.out.write_text(
            json.dumps({"items": [item.to_dict() for item in items], "counts": counts, "searches": searches}, indent=2)
            + "\n",
            encoding="utf-8",
        )
        print(f"written: {args.out}")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
