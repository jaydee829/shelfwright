"""Every write and read of the style-tag tables (GH #72, #82, #178; ADR-076).

INVARIANT: this module is the only writer of `style_vocabulary` (after the migrations'
seed), of the five tag link tables, of `style_scout_records`, and of the decisions log and
digest record (`style_vocabulary_decisions`, `style_vocabulary_digests`, ADR-085). A scout result reaches the
database through `store_scout` and by no other path, which is what makes "a re-scout
replaces, never appends" and "free text is never a style" true of every caller.

Nothing here calls a model, the network or an embedder. Functions take an open Session
and never commit: the caller owns the transaction, so an entity's tags, its scout record
and the author profiles that depend on it land together or not at all.

Writers: deep enrichment (`enrichment/style_scout.py`, when `STYLE_SCOUT_MODE` is `tags`),
the re-scout tool (`etl/style_rescout.py`), and the maintenance tools that merge
or delete works, editions, authors and narrators (`merge_style_tags`, `delete_style_tags`).
The build plan is docs/superpowers/plans/2026-12-12-style-vocabulary-build.md.

Readers go through `style_vocab/reads.py`; tags are the only style data (the legacy
`styles` tables were archived, ADR-087). The one write the read side needs, a tag's
embedding, is `store_tag_embeddings` here; the vectors are computed by
`style_vocab/tag_embeddings.py`.

What a reader sees. Only tags whose vocabulary row is `approved`, of either provenance. A
`proposed` tag is linked at once and stays invisible until it is accepted; a `rejected`
tag with an alias is stored as its alias target; a `rejected` tag without one is dropped.

Concurrency. Two enrichment tasks can store tags for the same author (or the same work) at
once. `store_scout` takes transaction-scoped advisory locks before it reads, inserts or
deletes anything: the entity's, and for a work also each of its authors' (in id order),
because the work's store recomputes their blended profiles. One writer's
delete-then-insert can therefore never interleave with another's, and under READ COMMITTED
the writer that waited recomputes from everything the first one committed.

Every advisory lock a call needs is taken BEFORE its first vocabulary insert. A
transaction that holds an uncommitted `proposed` row makes any other writer proposing the
same tag wait on it; if it then went on to wait for an advisory lock that the other writer
held, the two would deadlock (a work and its author, scouted at once, proposing one new
tag). New rows are also inserted in one (field, key) order by every writer.

ONE `store_scout` PER TRANSACTION. The ordering above holds within a call, not across
calls: a transaction that stores work W1 and then author B can deadlock with one that
stores work W2 (by B) and then W1's author. A caller that must store several entities
together commits between them, or accepts that Postgres may abort one transaction with a
deadlock error (nothing is half-written; the task retries).

SCHEMA (CLAUDE.md rule 11). `store_scout`, `record_scout_failure` and `list_thin` load the
scout record entity and so need migration `b8c9d0e1f2a3` (`prompt_versions`). The functions
the merge and dedup tools call (`style_holdings`, `merge_style_tags`, `delete_style_tags`,
`recompute_author_profile`) name their columns and never load that entity, because those
tools can run against a database still at `a7b8c9d0e1f2`; keep it that way.

Residuals, named so nobody assumes otherwise:

* The blended author profile (`author_style_tags`) is derived and stored. It is recomputed
  when one of the author's works or the author's scouted profile is stored through this
  module. It is NOT recomputed inside `decide`/`remove` (they return the affected authors
  for the caller to recompute after commit) or when a work gains or loses an author: the
  code that does those must call `recompute_author_profile` or
  `recompute_all_author_profiles`. Reads filter on
  `approved`, so a rejected tag disappears from a stale profile at once; what a stale
  profile can miss is a tag that should have been promoted.
* A re-scout that finds too little evidence does not wipe tags a previous scout stored:
  it only notes the failed attempt. A re-scout that succeeds with fewer fields than
  before does replace the richer result.
* The per-field maximum, Title Case, "an edition with tags is an audiobook" and "an alias
  target is approved" are enforced here, not by the database.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from agentic_librarian.db.get_or_create import advisory_xact_lock
from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    Edition,
    EditionStyleTag,
    Narrator,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyDecision,
    StyleVocabularyDigest,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.style_vocab.derive import DEFAULT_SHARE, PRIOR_WORKS, blend_author_profile
from agentic_librarian.style_vocab.memory import MEMORY_EXCLUDED_FIELDS, GateVerdict
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY, MergedStyle, StoredTag, thin_threshold
from agentic_librarian.style_vocab.research import ResearchNote
from agentic_librarian.style_vocab.validation import canonical_form, match_key, shape_violations
from agentic_librarian.style_vocab.vocabulary import (
    SEED_VOCABULARY,
    Entity,
    FieldKind,
    StyleField,
    Tag,
    TagStatus,
    Vocabulary,
)

# Works and authors share one vocabulary scope; narrators and audiobook editions have their own.
SCOPES: dict[Entity, str] = {
    Entity.WORK: "book",
    Entity.AUTHOR: "book",
    Entity.NARRATOR: "narrator",
    Entity.EDITION: "edition",
}

# pg_advisory_xact_lock(namespace, hashtext(key)); see db/get_or_create.py for the other classes.
STYLE_TAGS_LOCK_NAMESPACE = 72

TAGGED = "tagged"
NOT_ENOUGH_EVIDENCE = "not_enough_evidence"
# A failed re-scout of an entity that already has tags: the tags were kept.
KEPT_PREVIOUS = "kept_previous"

GATE_PASSED = "passed"
GATE_FAILED = "failed"
GATE_NOT_ASKED = "not_asked"

APPROVED = TagStatus.APPROVED.value
PROPOSED = TagStatus.PROPOSED.value
REJECTED = TagStatus.REJECTED.value

AUDIOBOOK = "audiobook"
AUTHOR_ROLE = "Author"

# The same shape the database checks (ck_style_vocabulary_name_shape).
_NAME_SHAPE = re.compile(r"^[A-Za-z]+(-[A-Za-z]+)?( [A-Za-z]+(-[A-Za-z]+)?){0,2}$")
_NAME_MAX = 48

# entity -> (link model, owner column on the link and on the scout record, owner model)
_TARGETS: dict[Entity, tuple[type, str, type]] = {
    Entity.WORK: (WorkStyleTag, "work_id", Work),
    Entity.AUTHOR: (AuthorScoutedStyleTag, "author_id", Author),
    Entity.NARRATOR: (NarratorStyleTag, "narrator_id", Narrator),
    Entity.EDITION: (EditionStyleTag, "edition_id", Edition),
}


class StyleStoreError(ValueError):
    """The scout result may not be stored as given. Nothing was written."""


@dataclass(frozen=True)
class VocabularyRow:
    """A vocabulary row as the planner needs it; a plain value, so planning needs no database."""

    id: UUID
    field: str
    kind: str
    name: str
    match_key: str
    status: str
    alias_to: UUID | None = None
    scale_position: int | None = None


@dataclass(frozen=True)
class ScoutEvidence:
    """What a scout learned besides the tags: the research verdict and the memory gate.

    Attributes:
        search_fired: Whether a web search demonstrably ran; None when the provider cannot say.
        search_queries: The searches the provider reports; None when it reports none.
        research_attempts: Research calls it took.
        source_count: Distinct web sources behind the note.
        verified: The research found this exact subject.
        shortfall: Why the note may not be classified ("search did not fire", "not verified",
            ...); None when there was enough evidence.
        memory_gate: ``passed``, ``failed`` or ``not_asked``.
        memory_gate_reason: The gate's reason, when it was asked.
        research_note: The note's text.
        prompt_versions: ``{prompt file: version}`` for every prompt the scout sent
            (ADR-079); None when the caller did not say.
    """

    search_fired: bool | None
    search_queries: tuple[str, ...] | None
    research_attempts: int
    source_count: int
    verified: bool
    shortfall: str | None = None
    memory_gate: str = GATE_NOT_ASKED
    memory_gate_reason: str | None = None
    research_note: str | None = None
    prompt_versions: Mapping[str, int] | None = None

    @classmethod
    def from_note(
        cls,
        note: ResearchNote,
        gate: GateVerdict | None = None,
        prompt_versions: Mapping[str, int] | None = None,
    ) -> ScoutEvidence:
        """Build from a research note, the gate's verdict when memory was probed, and the
        versions of the prompts sent."""
        return cls(
            search_fired=note.search_fired,
            search_queries=note.search_queries,
            research_attempts=note.attempts,
            source_count=note.source_count,
            verified=note.verified is True,
            shortfall=note.shortfall,
            memory_gate=GATE_NOT_ASKED if gate is None else (GATE_PASSED if gate.passed else GATE_FAILED),
            memory_gate_reason=None if gate is None else gate.reason,
            research_note=note.text or None,
            prompt_versions=None if prompt_versions is None else dict(prompt_versions),
        )


@dataclass(frozen=True)
class PlannedLink:
    """One link row to write."""

    vocabulary_id: UUID
    field: str
    kind: str
    provenance: str
    status: str


@dataclass(frozen=True)
class Dropped:
    """A tag that was not stored, and why."""

    field: str
    name: str
    reason: str


@dataclass(frozen=True)
class NewProposal:
    """A tag no vocabulary row exists for yet: to be created as ``proposed``."""

    field: str
    name: str
    match_key: str


@dataclass
class LinkPlan:
    """What storing a merged scout result will write."""

    links: list[PlannedLink] = field(default_factory=list)
    dropped: list[Dropped] = field(default_factory=list)

    def coverage(self, fields: Sequence[StyleField]) -> dict[str, int]:
        """Fields backed by an approved evidence tag, by approved memory tags only, or empty."""
        sources: dict[str, set[str]] = {}
        for link in self.links:
            if link.status == APPROVED:
                sources.setdefault(link.field, set()).add(link.provenance)
        evidence = sum(1 for f in fields if EVIDENCE in sources.get(f.name, ()))
        memory = sum(1 for f in fields if sources.get(f.name) == {MEMORY})
        return {"fields": len(fields), EVIDENCE: evidence, MEMORY: memory, "empty": len(fields) - evidence - memory}


@dataclass(frozen=True)
class StoreResult:
    """What `store_scout` did.

    Attributes:
        outcome: ``tagged``, ``not_enough_evidence``, or ``kept_previous`` (a failed re-scout
            that left an earlier scout's tags in place).
        links: The link rows now stored for the entity (empty unless ``tagged``).
        created_proposals: Vocabulary rows this call created as ``proposed``.
        dropped: Tags that were not stored, with the reason.
        coverage: Field counts by source, as recorded on the scout record.
        thin: Whether the entity is thin after this call.
        recomputed_authors: Authors whose blended profile was recomputed.
    """

    outcome: str
    links: tuple[PlannedLink, ...] = ()
    created_proposals: tuple[NewProposal, ...] = ()
    dropped: tuple[Dropped, ...] = ()
    coverage: Mapping[str, int] = field(default_factory=dict)
    thin: bool = True
    recomputed_authors: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class TagView:
    """One visible tag on an entity."""

    name: str
    provenance: str
    scale_position: int | None = None


@dataclass(frozen=True)
class ThinEntity:
    """An entity whose tags rest on too little web evidence."""

    entity: Entity
    entity_id: UUID
    scouted_at: datetime
    outcome: str
    outcome_reason: str | None
    evidence_fields: int
    attempts: int
    last_failed_at: datetime | None


# --- planning (pure) ------------------------------------------------------------------------------


def _fields(entity: Entity, vocabulary: Vocabulary) -> dict[str, StyleField]:
    return {f.name: f for f in vocabulary.fields_for(entity)}


def _check_structure(tags: Mapping[str, Sequence[StoredTag]], entity: Entity, vocabulary: Vocabulary) -> None:
    """Refuse a result no correct caller produces. Raised before anything is written."""
    fields = _fields(entity, vocabulary)
    excluded = MEMORY_EXCLUDED_FIELDS.get(entity, frozenset())
    for name, stored in tags.items():
        style_field = fields.get(name)
        if style_field is None:
            raise StyleStoreError(f"{name!r} is not a style field of a {entity.value}")
        distinct = {match_key(tag.name) for tag in stored}
        if len(distinct) > style_field.max_tags:
            raise StyleStoreError(
                f"{name!r} holds at most {style_field.max_tags} tag(s) on a {entity.value}; got {len(distinct)}"
            )
        for tag in stored:
            if tag.provenance not in (EVIDENCE, MEMORY):
                raise StyleStoreError(f"{name!r}: provenance must be evidence or memory, not {tag.provenance!r}")
            if tag.provenance == MEMORY and name in excluded:
                raise StyleStoreError(f"{name!r} on a {entity.value} is evidence-only; memory may not fill it")


def find_new_proposals(
    tags: Mapping[str, Sequence[StoredTag]],
    entity: Entity,
    rows: Sequence[VocabularyRow],
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> list[NewProposal]:
    """Tags that need a new ``proposed`` vocabulary row before they can be linked.

    Only an evidence tag in a pick-several field that is not closed, of a storable shape,
    that no vocabulary row (in any status) already answers. Memory cannot propose; a scale
    and a closed list take no proposals.

    Args:
        tags: The merged result's tags per field.
        entity: What was scouted.
        rows: Every vocabulary row of the entity's scope.
        vocabulary: Field definitions.

    Returns:
        One entry per distinct (field, match key), in canonical form.
    """
    fields = _fields(entity, vocabulary)
    known = {(row.field, row.match_key) for row in rows}
    found: dict[tuple[str, str], NewProposal] = {}
    for name, stored in tags.items():
        style_field = fields.get(name)
        if style_field is None or not style_field.accepts_proposals:
            continue
        for tag in stored:
            canonical = canonical_form(tag.name)
            key = match_key(canonical)
            if tag.provenance != EVIDENCE or (name, key) in known or not storable_name(canonical):
                continue
            found.setdefault((name, key), NewProposal(name, canonical, key))
    return list(found.values())


def storable_name(name: str) -> bool:
    """Whether ``name`` may be a vocabulary row: the validator's shape rules and the database's."""
    return not shape_violations(name) and bool(_NAME_SHAPE.fullmatch(name)) and len(name) <= _NAME_MAX


def plan_links(
    tags: Mapping[str, Sequence[StoredTag]],
    entity: Entity,
    rows: Sequence[VocabularyRow],
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> LinkPlan:
    """Resolve a merged result's tag names to vocabulary rows.

    A name is matched form-insensitively. ``approved`` links; ``proposed`` links (invisibly)
    when the tag rests on evidence; ``rejected`` with an alias links the alias target when
    that is approved; anything else is dropped with a reason. Two tags that resolve to one
    row become one link, evidence winning over memory.

    Args:
        tags: The merged result's tags per field.
        entity: What was scouted.
        rows: Every vocabulary row of the entity's scope, including rows just created for
            this result's proposals.
        vocabulary: Field definitions.

    Returns:
        The links to write and the tags dropped.

    Raises:
        StyleStoreError: Unknown field, too many tags for a field, a provenance that is not
            ``evidence`` or ``memory``, or memory on an evidence-only field.
    """
    _check_structure(tags, entity, vocabulary)
    fields = _fields(entity, vocabulary)
    by_key = {(row.field, row.match_key): row for row in rows}
    by_id = {row.id: row for row in rows}
    plan = LinkPlan()
    chosen: dict[UUID, PlannedLink] = {}
    for name, stored in tags.items():
        for tag in stored:
            row = by_key.get((name, match_key(canonical_form(tag.name))))
            reason = None
            if row is None:
                reason = (
                    "not_in_scale"
                    if fields[name].is_scale
                    else "closed_field"
                    if fields[name].closed
                    else "not_in_vocabulary"
                )
                if reason == "not_in_vocabulary" and tag.provenance == MEMORY:
                    reason = "memory_cannot_propose"
            elif row.status == REJECTED:
                target = by_id.get(row.alias_to) if row.alias_to else None
                if target is None:
                    reason = "rejected_tag"
                elif target.status != APPROVED:
                    reason = "alias_target_not_approved"
                else:
                    row = target
            elif row.status == PROPOSED and tag.provenance == MEMORY:
                reason = "memory_cannot_propose"
            elif row.status == PROPOSED and fields[name].closed:
                reason = "closed_field"
            if reason is not None:
                plan.dropped.append(Dropped(name, tag.name, reason))
                continue
            link = PlannedLink(row.id, row.field, row.kind, tag.provenance, row.status)
            previous = chosen.get(row.id)
            if previous is None or (previous.provenance == MEMORY and tag.provenance == EVIDENCE):
                chosen[row.id] = link
    plan.links = list(chosen.values())
    return plan


# --- vocabulary -------------------------------------------------------------------------------------


def _vocabulary_rows(session: Session, scope: str) -> list[VocabularyRow]:
    statement = (
        select(
            StyleVocabularyTag.id,
            StyleVocabularyTag.field,
            StyleVocabularyTag.kind,
            StyleVocabularyTag.name,
            StyleVocabularyTag.match_key,
            StyleVocabularyTag.status,
            StyleVocabularyTag.alias_to,
            StyleVocabularyTag.scale_position,
        )
        .where(StyleVocabularyTag.entity == scope)
        .order_by(StyleVocabularyTag.field, StyleVocabularyTag.scale_position, StyleVocabularyTag.name)
    )
    return [VocabularyRow(*row) for row in session.execute(statement)]


def proposal_insert(scope: str, proposal: NewProposal, now: datetime):
    """INSERT one ``proposed`` row, doing nothing when another writer already created it."""
    return (
        pg_insert(StyleVocabularyTag)
        .values(
            entity=scope,
            field=proposal.field,
            kind=FieldKind.TAGS.value,
            name=proposal.name,
            match_key=proposal.match_key,
            status=PROPOSED,
            created_at=now,
        )
        .on_conflict_do_nothing(index_elements=["entity", "field", "match_key"])
        .returning(StyleVocabularyTag.id)
    )


def load_vocabulary(session: Session, seed: Vocabulary = SEED_VOCABULARY) -> Vocabulary:
    """The vocabulary as the database holds it: the seed's fields with the stored tags.

    Field definitions (maximum, description, radar axis, cloud) come from ``seed``; the tags
    of each field, their status and their aliases come from `style_vocabulary`, so a tag the
    discriminator accepted is approved here and a removed one is not. A scale's tags are in
    position order; a list's are in seed order with later additions after them.

    Args:
        session: An open session.
        seed: The field definitions to fill.

    Returns:
        A vocabulary the validator, the prompts and the blend can use in place of the seed.
    """
    statement = select(
        StyleVocabularyTag.id,
        StyleVocabularyTag.entity,
        StyleVocabularyTag.field,
        StyleVocabularyTag.name,
        StyleVocabularyTag.definition,
        StyleVocabularyTag.status,
        StyleVocabularyTag.alias_to,
        StyleVocabularyTag.scale_position,
        StyleVocabularyTag.created_at,
    )
    return vocabulary_from_rows(session.execute(statement).all(), seed)


def vocabulary_from_rows(stored: Sequence, seed: Vocabulary = SEED_VOCABULARY) -> Vocabulary:
    """`load_vocabulary` without the query: ``stored`` are rows with ``id``, ``entity``,
    ``field``, ``name``, ``definition``, ``status``, ``alias_to``, ``scale_position`` and
    ``created_at``. Pure, so a test can prove what the prompts render from given rows."""
    names = {row.id: row.name for row in stored}
    fields = []
    for style_field in seed.fields:
        scope = SCOPES[style_field.entities[0]]
        seed_order = {tag.name: index for index, tag in enumerate(style_field.tags)}
        rows = [row for row in stored if row.entity == scope and row.field == style_field.name]
        rows.sort(
            key=lambda row, seed_order=seed_order: (
                row.scale_position if row.scale_position is not None else 0,
                seed_order.get(row.name, len(seed_order)),
                row.created_at,
                row.name,
            )
        )
        tags = tuple(
            Tag(
                row.name, row.definition or "", TagStatus(row.status), names.get(row.alias_to) if row.alias_to else None
            )
            for row in rows
        )
        fields.append(
            StyleField(
                style_field.name,
                style_field.entities,
                style_field.kind,
                style_field.max_tags,
                tags,
                style_field.description,
                radar_axis=style_field.radar_axis,
                cloud=style_field.cloud,
                closed=style_field.closed,
            )
        )
    return Vocabulary(tuple(fields))


@dataclass(frozen=True)
class UnembeddedTag:
    """An approved tag whose embedding is not stored yet."""

    id: UUID
    entity: str
    field: str
    name: str
    definition: str | None


EMBEDDING_DIMENSIONS = 1536


def tags_without_embedding(
    session: Session, scope: str | None = None, ids: Sequence[UUID] | None = None
) -> list[UnembeddedTag]:
    """Approved tags that have no embedding, in a fixed order.

    Args:
        session: An open session.
        scope: ``book``, ``narrator`` or ``edition``; None for all three.
        ids: Only these vocabulary rows; None for every one.
    """
    statement = (
        select(
            StyleVocabularyTag.id,
            StyleVocabularyTag.entity,
            StyleVocabularyTag.field,
            StyleVocabularyTag.name,
            StyleVocabularyTag.definition,
        )
        .where(StyleVocabularyTag.status == APPROVED, StyleVocabularyTag.embedding.is_(None))
        .order_by(StyleVocabularyTag.entity, StyleVocabularyTag.field, StyleVocabularyTag.name)
    )
    if scope is not None:
        statement = statement.where(StyleVocabularyTag.entity == scope)
    if ids is not None:
        statement = statement.where(StyleVocabularyTag.id.in_(list(ids)))
    return [UnembeddedTag(*row) for row in session.execute(statement)]


def tag_embedding_update(vocabulary_id: UUID, vector: Sequence[float]):
    """UPDATE one tag's embedding, only while it has none: a second writer changes nothing."""
    return (
        update(StyleVocabularyTag)
        .where(StyleVocabularyTag.id == vocabulary_id, StyleVocabularyTag.embedding.is_(None))
        .values(embedding=list(vector))
    )


def store_tag_embeddings(session: Session, vectors: Mapping[UUID, Sequence[float]]) -> int:
    """Store embeddings for tags that have none. Idempotent: a stored embedding is never
    overwritten, so two processes filling the same tags leave one value each.

    Args:
        session: An open session; the caller commits.
        vectors: Vocabulary id to its embedding.

    Returns:
        How many tags were given an embedding by this call.

    Raises:
        StyleStoreError: A vector is not `EMBEDDING_DIMENSIONS` long. Nothing was written.
    """
    for vocabulary_id, vector in vectors.items():
        if len(vector) != EMBEDDING_DIMENSIONS:
            raise StyleStoreError(
                f"embedding for {vocabulary_id} has {len(vector)} dimensions, not {EMBEDDING_DIMENSIONS}"
            )
    written = 0
    for vocabulary_id, vector in sorted(vectors.items(), key=lambda item: str(item[0])):
        written += session.execute(tag_embedding_update(vocabulary_id, vector)).rowcount
    return written


# --- storing ----------------------------------------------------------------------------------------


def _lock(session: Session, entity: Entity, entity_id: UUID) -> None:
    advisory_xact_lock(session, STYLE_TAGS_LOCK_NAMESPACE, f"{entity.value}|{entity_id}")


def lock_entity(session: Session, entity: Entity, entity_id: UUID) -> None:
    """Take the lock every writer of this entity's style rows takes, until the transaction ends.

    For a tool that must check an entity's rows and then change them with no store landing
    in between: lock, then read, then write.

    Args:
        session: An open session; the lock is released when its transaction ends.
        entity: The kind of entity.
        entity_id: Its id.
    """
    _lock(session, entity, entity_id)


def _require_owner(session: Session, entity: Entity, entity_id: UUID) -> None:
    _link, _column, owner = _TARGETS[entity]
    if entity is Entity.EDITION:
        row = session.execute(select(Edition.format).where(Edition.id == entity_id)).first()
        if row is None:
            raise StyleStoreError(f"no edition {entity_id}")
        if row.format != AUDIOBOOK:
            raise StyleStoreError(f"edition {entity_id} is {row.format!r}, not an audiobook: it has no style tags")
        return
    if session.execute(select(owner.id).where(owner.id == entity_id)).first() is None:
        raise StyleStoreError(f"no {entity.value} {entity_id}")


def _record(session: Session, entity: Entity, entity_id: UUID) -> StyleScoutRecord | None:
    column = getattr(StyleScoutRecord, _TARGETS[entity][1])
    # populate_existing: the caller's session may have loaded this record before the lock
    # was taken (`list_thin` does). What another writer committed while this call waited
    # must win over that cached copy, or a failed re-scout could wipe the tags it stored.
    statement = select(StyleScoutRecord).where(column == entity_id).execution_options(populate_existing=True)
    return session.execute(statement).scalar_one_or_none()


def _check_prompt_versions(versions: object) -> None:
    """The JSONB column takes anything; a reader comparing versions needs names and positive integers."""
    if versions is None:
        return
    if not isinstance(versions, Mapping) or not all(
        isinstance(name, str) and name and isinstance(version, int) and not isinstance(version, bool) and version >= 1
        for name, version in versions.items()
    ):
        raise StyleStoreError(f"prompt_versions must map prompt file names to versions >= 1, got {versions!r}")


def _write_record(
    session: Session,
    existing: StyleScoutRecord | None,
    entity: Entity,
    entity_id: UUID,
    evidence: ScoutEvidence,
    *,
    outcome: str,
    coverage: Mapping[str, int],
    thin: bool,
    now: datetime,
) -> None:
    record = existing
    if record is None:
        record = StyleScoutRecord(attempts=0, **{_TARGETS[entity][1]: entity_id})
        session.add(record)
    record.scouted_at = now
    record.outcome = outcome
    record.outcome_reason = evidence.shortfall if outcome == NOT_ENOUGH_EVIDENCE else None
    record.search_fired = evidence.search_fired
    record.search_queries = None if evidence.search_queries is None else list(evidence.search_queries)
    record.research_attempts = evidence.research_attempts
    record.source_count = evidence.source_count
    record.verified = evidence.verified
    record.memory_gate = evidence.memory_gate
    record.memory_gate_reason = evidence.memory_gate_reason
    record.evidence_fields = coverage[EVIDENCE]
    record.memory_fields = coverage[MEMORY]
    record.empty_fields = coverage["empty"]
    record.thin = thin
    record.research_note = evidence.research_note
    record.prompt_versions = None if evidence.prompt_versions is None else dict(evidence.prompt_versions)
    record.attempts += 1
    record.last_failed_at = None
    record.last_failure_reason = None
    session.flush()


def _create_proposals(
    session: Session, scope: str, proposals: Sequence[NewProposal], now: datetime
) -> list[NewProposal]:
    """Insert the proposals no other writer has created meanwhile; return the ones this call created."""
    created = []
    # One order for every writer: two stores proposing the same two new tags must not each
    # hold one uncommitted row and wait on the other.
    for proposal in sorted(proposals, key=lambda p: (p.field, p.match_key)):
        if session.execute(proposal_insert(scope, proposal, now)).scalar_one_or_none() is not None:
            created.append(proposal)
    return created


def _authors_of(session: Session, work_id: UUID) -> list[UUID]:
    statement = (
        select(WorkContributor.author_id)
        .where(WorkContributor.work_id == work_id, WorkContributor.role == AUTHOR_ROLE)
        .distinct()
    )
    return sorted(session.execute(statement).scalars(), key=str)


def store_scout(
    session: Session,
    entity: Entity,
    entity_id: UUID,
    merged: MergedStyle | None,
    evidence: ScoutEvidence,
    *,
    now: datetime | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> StoreResult:
    """Store one entity's scout result, replacing whatever a previous scout stored.

    For a work, author (the scouted prior), narrator or audiobook edition. In one
    transaction, under a lock on the entity: new tags are created as ``proposed``
    vocabulary rows, the entity's links are deleted and rewritten, its scout record is
    overwritten, and the blended profile of every author affected is recomputed.

    Not enough evidence (``evidence.shortfall`` set): nothing is tagged. If an earlier
    scout stored tags they are kept and only the failed attempt is noted; otherwise a
    ``not_enough_evidence`` record is stored.

    Args:
        session: An open session; the caller commits.
        entity: What was scouted.
        entity_id: Its id.
        merged: The merged result (`merge.combine`); None when there was not enough evidence.
        evidence: The research verdict and the memory gate.
        now: The scout's time; defaults to the current time.
        vocabulary: Field definitions (maximum per field, which fields are scales).

    Returns:
        What was stored.

    Raises:
        StyleStoreError: The entity does not exist, an edition is not an audiobook, or the
            result is not one a correct scout produces. Nothing was written.
    """
    now = now or datetime.now(UTC)
    link_model, owner_column, _owner = _TARGETS[entity]
    scope = SCOPES[entity]
    fields = vocabulary.fields_for(entity)
    if evidence.shortfall is None and merged is None:
        raise StyleStoreError("a scout with enough evidence must come with its merged tags")
    if evidence.shortfall is not None and merged is not None and any(merged.tags.values()):
        raise StyleStoreError(f"not enough evidence ({evidence.shortfall}) but tags were given: refusing to store them")
    if evidence.memory_gate not in (GATE_PASSED, GATE_FAILED, GATE_NOT_ASKED):
        raise StyleStoreError(f"unknown memory gate verdict {evidence.memory_gate!r}")
    _check_prompt_versions(evidence.prompt_versions)
    tags = merged.tags if merged is not None and evidence.shortfall is None else {}
    _check_structure(tags, entity, vocabulary)

    _lock(session, entity, entity_id)
    # Every lock this call will need, before the first vocabulary insert (module docstring).
    profile_authors: list[UUID] = []
    if entity is Entity.WORK:
        profile_authors = _authors_of(session, entity_id)
    elif entity is Entity.AUTHOR:
        profile_authors = [entity_id]
    for author_id in profile_authors:
        _lock(session, Entity.AUTHOR, author_id)
    _require_owner(session, entity, entity_id)
    existing = _record(session, entity, entity_id)

    if evidence.shortfall is not None and existing is not None and existing.outcome == TAGGED:
        existing.attempts += 1
        existing.last_failed_at = now
        existing.last_failure_reason = evidence.shortfall
        session.flush()
        return StoreResult(
            KEPT_PREVIOUS,
            coverage={
                "fields": len(fields),
                EVIDENCE: existing.evidence_fields,
                MEMORY: existing.memory_fields,
                "empty": existing.empty_fields,
            },
            thin=existing.thin,
        )

    rows = _vocabulary_rows(session, scope)
    wanted = find_new_proposals(tags, entity, rows, vocabulary)
    created = _create_proposals(session, scope, wanted, now)
    if wanted:
        # Re-read even when this call created none of them: a concurrent writer may have
        # created one (or the discriminator decided it) between the first read and the
        # insert, and that row is the one to link.
        rows = _vocabulary_rows(session, scope)
    plan = plan_links(tags, entity, rows, vocabulary)

    removed = session.execute(delete(link_model).where(getattr(link_model, owner_column) == entity_id)).rowcount
    if plan.links:
        session.execute(
            insert(link_model),
            [
                {
                    owner_column: entity_id,
                    "vocabulary_id": link.vocabulary_id,
                    "entity": scope,
                    "field": link.field,
                    "kind": link.kind,
                    "provenance": link.provenance,
                    "scouted_at": now,
                }
                for link in plan.links
            ],
        )
    coverage = plan.coverage(fields)
    thin = coverage[EVIDENCE] < thin_threshold(len(fields))
    outcome = TAGGED if evidence.shortfall is None else NOT_ENOUGH_EVIDENCE
    _write_record(
        session, existing, entity, entity_id, evidence, outcome=outcome, coverage=coverage, thin=thin, now=now
    )

    # An author's blended profile depends on these links; nothing to redo when none changed.
    authors = profile_authors if plan.links or removed else []
    for author_id in authors:
        recompute_author_profile(session, author_id, now=now, seed=vocabulary)

    return StoreResult(
        outcome,
        links=tuple(plan.links),
        created_proposals=tuple(created),
        dropped=tuple(plan.dropped),
        coverage=coverage,
        thin=thin,
        recomputed_authors=tuple(authors),
    )


# --- reading ----------------------------------------------------------------------------------------


def read_tags(session: Session, entity: Entity, entity_ids: Iterable[UUID]) -> dict[UUID, dict[str, list[TagView]]]:
    """Visible tags of several entities, grouped by field, with provenance.

    Only tags whose vocabulary row is ``approved``. For an author this is the scouted
    prior; the blended profile is `read_author_profiles`.

    Args:
        session: An open session.
        entity: The kind of entity.
        entity_ids: Their ids.

    Returns:
        ``{entity id: {field: [tags]}}``. An entity with no visible tag is absent; a field
        with none is absent. Evidence tags come before memory tags, then by name.
    """
    ids = list(entity_ids)
    if not ids:
        return {}
    link_model, owner_column, _owner = _TARGETS[entity]
    owner = getattr(link_model, owner_column)
    statement = (
        select(
            owner,
            StyleVocabularyTag.field,
            StyleVocabularyTag.name,
            link_model.provenance,
            StyleVocabularyTag.scale_position,
        )
        .join(StyleVocabularyTag, StyleVocabularyTag.id == link_model.vocabulary_id)
        .where(owner.in_(ids), StyleVocabularyTag.status == APPROVED)
        .order_by(owner, StyleVocabularyTag.field, link_model.provenance, StyleVocabularyTag.name)
    )
    out: dict[UUID, dict[str, list[TagView]]] = {}
    for owner_id, field_name, name, provenance, position in session.execute(statement):
        out.setdefault(owner_id, {}).setdefault(field_name, []).append(TagView(name, provenance, position))
    return out


def entity_tags(session: Session, entity: Entity, entity_id: UUID) -> dict[str, list[TagView]]:
    """Visible tags of one entity by field; empty when it has none. See `read_tags`."""
    return read_tags(session, entity, [entity_id]).get(entity_id, {})


def read_author_profiles(session: Session, author_ids: Iterable[UUID]) -> dict[UUID, dict[str, list[str]]]:
    """The stored blended profiles of several authors: ``{author id: {field: [tag names]}}``.

    Filtered to ``approved`` tags at read time, so a tag rejected since the last recompute
    is not returned. A list field's tags are in name order.
    """
    ids = list(author_ids)
    if not ids:
        return {}
    statement = (
        select(AuthorStyleTag.author_id, StyleVocabularyTag.field, StyleVocabularyTag.name)
        .join(StyleVocabularyTag, StyleVocabularyTag.id == AuthorStyleTag.vocabulary_id)
        .where(AuthorStyleTag.author_id.in_(ids), StyleVocabularyTag.status == APPROVED)
        .order_by(AuthorStyleTag.author_id, StyleVocabularyTag.field, StyleVocabularyTag.name)
    )
    out: dict[UUID, dict[str, list[str]]] = {}
    for author_id, field_name, name in session.execute(statement):
        out.setdefault(author_id, {}).setdefault(field_name, []).append(name)
    return out


def _names(tags: Mapping[str, Sequence[TagView]]) -> dict[str, list[str]]:
    return {name: [tag.name for tag in views] for name, views in tags.items()}


def compute_author_profile(
    session: Session,
    author_id: UUID,
    *,
    vocabulary: Vocabulary | None = None,
    prior_works: int = PRIOR_WORKS,
    share: float = DEFAULT_SHARE,
) -> dict[str, list[str]]:
    """Blend an author's scouted profile with the visible tags of their works. Writes nothing.

    The scouted profile counts as ``prior_works`` works (`derive.blend_author_profile`).
    The works are those the author is credited on with role "Author"; a work with no
    visible tag is ignored.

    Args:
        session: An open session.
        author_id: The author.
        vocabulary: The vocabulary to blend in; defaults to the database's.
        prior_works: The weight of the scouted profile, in works.
        share: Minimum blended share for a list tag.

    Returns:
        Field name to tag names, for every author field.
    """
    vocabulary = vocabulary or load_vocabulary(session)
    scouted = _names(entity_tags(session, Entity.AUTHOR, author_id))
    work_ids = session.execute(
        select(WorkContributor.work_id)
        .where(WorkContributor.author_id == author_id, WorkContributor.role == AUTHOR_ROLE)
        .distinct()
    ).scalars()
    work_tags = [_names(tags) for tags in read_tags(session, Entity.WORK, work_ids).values()]
    return blend_author_profile(work_tags, scouted or None, vocabulary, prior_works, share)


def recompute_author_profile(
    session: Session,
    author_id: UUID,
    *,
    now: datetime | None = None,
    seed: Vocabulary = SEED_VOCABULARY,
    prior_works: int = PRIOR_WORKS,
    share: float = DEFAULT_SHARE,
) -> dict[str, list[str]]:
    """Recompute and store an author's blended profile, replacing the stored one.

    Takes the author's lock first, so a concurrent store for the same author (their scouted
    profile, or another of their works) waits and then recomputes from what this one
    committed.

    Args:
        session: An open session; the caller commits.
        author_id: The author.
        now: Recorded as ``computed_at``; defaults to the current time.
        seed: Field definitions; the tags come from the database.
        prior_works: The weight of the scouted profile, in works.
        share: Minimum blended share for a list tag.

    Returns:
        The profile stored.
    """
    now = now or datetime.now(UTC)
    _lock(session, Entity.AUTHOR, author_id)
    profile = compute_author_profile(
        session, author_id, vocabulary=load_vocabulary(session, seed), prior_works=prior_works, share=share
    )
    rows = {(row.field, row.name): row for row in _vocabulary_rows(session, SCOPES[Entity.AUTHOR])}
    session.execute(delete(AuthorStyleTag).where(AuthorStyleTag.author_id == author_id))
    values = [
        {
            "author_id": author_id,
            "vocabulary_id": rows[(field_name, name)].id,
            "entity": SCOPES[Entity.AUTHOR],
            "field": field_name,
            "kind": rows[(field_name, name)].kind,
            "computed_at": now,
        }
        for field_name, names in profile.items()
        for name in names
    ]
    if values:
        session.execute(insert(AuthorStyleTag), values)
    return profile


def recompute_all_author_profiles(session: Session, *, now: datetime | None = None, **blend) -> int:
    """Recompute every author that has a scouted profile, a stored profile or a tagged work.

    For a change that touches many authors at once: the prior's weight, or a vocabulary
    row accepted, aliased or rejected.

    Returns:
        How many authors were recomputed.
    """
    authors = set(session.execute(select(AuthorScoutedStyleTag.author_id).distinct()).scalars())
    authors |= set(session.execute(select(AuthorStyleTag.author_id).distinct()).scalars())
    authors |= set(
        session.execute(
            select(WorkContributor.author_id)
            .join(WorkStyleTag, WorkStyleTag.work_id == WorkContributor.work_id)
            .where(WorkContributor.role == AUTHOR_ROLE)
            .distinct()
        ).scalars()
    )
    for author_id in sorted(authors, key=str):
        recompute_author_profile(session, author_id, now=now, **blend)
    return len(authors)


def list_thin(session: Session, entity: Entity | None = None, *, limit: int | None = None) -> list[ThinEntity]:
    """Scouted entities whose tags rest on too little web evidence, least recently scouted first.

    Includes entities scouted with not enough evidence at all. An entity never scouted has
    no record and is not listed: finding those is the re-scout planner's job.

    Args:
        session: An open session.
        entity: Restrict to one kind of entity; None lists all four.
        limit: At most this many.

    Returns:
        The thin entities.
    """
    statement = (
        select(StyleScoutRecord)
        .where(StyleScoutRecord.thin.is_(True))
        .order_by(StyleScoutRecord.scouted_at, StyleScoutRecord.id)
    )
    if entity is not None:
        statement = statement.where(getattr(StyleScoutRecord, _TARGETS[entity][1]).is_not(None))
    if limit is not None:
        statement = statement.limit(limit)
    out = []
    for record in session.execute(statement).scalars():
        kind, owner_id = next(
            (kind, getattr(record, target[1])) for kind, target in _TARGETS.items() if getattr(record, target[1])
        )
        out.append(
            ThinEntity(
                kind,
                owner_id,
                record.scouted_at,
                record.outcome,
                record.outcome_reason,
                record.evidence_fields,
                record.attempts,
                record.last_failed_at,
            )
        )
    return out


# --- failures ---------------------------------------------------------------------------------------


def record_scout_failure(
    session: Session,
    entity: Entity,
    entity_id: UUID,
    reason: str,
    *,
    now: datetime | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> bool:
    """Note that a scout of this entity failed before it produced a result to store.

    For a scout that raised (the provider was down, the research call failed, the time
    budget ran out). Tags an earlier scout stored are untouched. An entity with no record
    gets one with outcome ``not_enough_evidence`` and the failure as its reason, so the
    planner sees it as attempted and retries it after the failed-search interval instead
    of on every pass.

    Args:
        session: An open session; the caller commits.
        entity: What was scouted.
        entity_id: Its id.
        reason: Why it failed; stored, truncated to 500 characters.
        now: When; defaults to the current time.
        vocabulary: Field definitions (for the empty-field count of a first record).

    Returns:
        False when the entity no longer exists (nothing was written), else True.
    """
    now = now or datetime.now(UTC)
    reason = (reason or "scout failed")[:500]
    _lock(session, entity, entity_id)
    try:
        _require_owner(session, entity, entity_id)
    except StyleStoreError:
        return False
    record = _record(session, entity, entity_id)
    if record is None:
        record = StyleScoutRecord(
            scouted_at=now,
            outcome=NOT_ENOUGH_EVIDENCE,
            outcome_reason=reason,
            search_fired=None,
            search_queries=None,
            research_attempts=0,
            source_count=0,
            verified=False,
            memory_gate=GATE_NOT_ASKED,
            evidence_fields=0,
            memory_fields=0,
            empty_fields=len(vocabulary.fields_for(entity)),
            thin=True,
            attempts=0,
            **{_TARGETS[entity][1]: entity_id},
        )
        session.add(record)
    record.attempts += 1
    record.last_failed_at = now
    record.last_failure_reason = reason
    session.flush()
    return True


# --- merging and deleting owners --------------------------------------------------------------------

MOVE = "move"
DROP = "drop"
NOTHING = "nothing"


@dataclass(frozen=True)
class StyleHolding:
    """What style rows one entity holds.

    Attributes:
        links: Scouted tag links (for an author: the scouted profile, not the blend).
        record_outcome: The scout record's outcome; None when there is no record.
        profile_links: Blended-profile rows (authors only).
    """

    links: int = 0
    record_outcome: str | None = None
    profile_links: int = 0

    @property
    def empty(self) -> bool:
        return not self.links and self.record_outcome is None and not self.profile_links


@dataclass(frozen=True)
class StyleMergeResult:
    """What `merge_style_tags` or `delete_style_tags` did."""

    operation: str
    links_moved: int = 0
    links_deleted: int = 0
    records_moved: int = 0
    records_deleted: int = 0
    profile_links_deleted: int = 0


def style_merge_operation(survivor: StyleHolding, loser: StyleHolding) -> str:
    """What merging ``loser`` into ``survivor`` does with the loser's style rows.

    The survivor keeps its own tags. If it has none it takes the loser's, with the
    loser's scout record (tags are only readable with the record that says how they were
    scouted). With no tags on either side the survivor keeps its own record and takes the
    loser's only when it has none.

    Returns:
        ``move`` (the loser's tags and record go to the survivor), ``drop`` (they are
        deleted) or ``nothing`` (the loser holds no style rows).
    """
    if loser.empty:
        return NOTHING
    if not loser.links and loser.record_outcome is None:
        return DROP  # only a derived profile, which is never carried
    if not survivor.links and (loser.links or survivor.record_outcome is None):
        return MOVE
    return DROP


def style_holdings(session: Session, entity: Entity, entity_ids: Iterable[UUID]) -> dict[UUID, StyleHolding]:
    """The style rows held by several entities of one kind. Read-only.

    Returns:
        A holding for every id asked about (an empty one when it holds nothing).
    """
    ids = list(entity_ids)
    if not ids:
        return {}
    link_model, owner_column, _owner = _TARGETS[entity]
    owner = getattr(link_model, owner_column)
    links = dict(session.execute(select(owner, func.count()).where(owner.in_(ids)).group_by(owner)).all())
    record_owner = getattr(StyleScoutRecord, owner_column)
    records = dict(session.execute(select(record_owner, StyleScoutRecord.outcome).where(record_owner.in_(ids))).all())
    profiles: dict[UUID, int] = {}
    if entity is Entity.AUTHOR:
        profiles = dict(
            session.execute(
                select(AuthorStyleTag.author_id, func.count())
                .where(AuthorStyleTag.author_id.in_(ids))
                .group_by(AuthorStyleTag.author_id)
            ).all()
        )
    return {i: StyleHolding(links.get(i, 0), records.get(i), profiles.get(i, 0)) for i in ids}


def _delete_owner_rows(session: Session, entity: Entity, entity_id: UUID) -> tuple[int, int, int]:
    link_model, owner_column, _owner = _TARGETS[entity]
    links = session.execute(delete(link_model).where(getattr(link_model, owner_column) == entity_id)).rowcount
    records = session.execute(
        delete(StyleScoutRecord).where(getattr(StyleScoutRecord, owner_column) == entity_id)
    ).rowcount
    profile = 0
    if entity is Entity.AUTHOR:
        profile = session.execute(delete(AuthorStyleTag).where(AuthorStyleTag.author_id == entity_id)).rowcount
    return links, records, profile


def delete_style_tags(session: Session, entity: Entity, entity_id: UUID) -> StyleMergeResult:
    """Delete every style row an entity holds, so the entity itself can be deleted.

    Its scouted tags, its scout record and (for an author) its blended profile. The tag
    tables' foreign keys have no ON DELETE action, so a tool that deletes a work, author,
    narrator or edition calls this (or `merge_style_tags`) first. Blended profiles of
    OTHER authors that depended on a deleted work are the caller's to recompute.

    Args:
        session: An open session; the caller commits.
        entity: The kind of entity.
        entity_id: Its id.

    Returns:
        What was deleted.
    """
    _lock(session, entity, entity_id)
    links, records, profile = _delete_owner_rows(session, entity, entity_id)
    operation = DROP if links or records or profile else NOTHING
    return StyleMergeResult(operation, links_deleted=links, records_deleted=records, profile_links_deleted=profile)


def merge_style_tags(session: Session, entity: Entity, survivor_id: UUID, loser_id: UUID) -> StyleMergeResult:
    """Fold the loser's style rows into the survivor's, ahead of deleting the loser.

    The rule is `style_merge_operation`. After this the loser holds no style row of any
    kind. An author's blended profile is derived: the loser's is deleted, never moved, and
    the caller recomputes the survivor's (`recompute_author_profile`) once the works have
    been re-pointed. The same goes for the authors of merged works.

    Locks both entities, lower id first. A maintenance tool holds many of these locks in
    one transaction, so it can deadlock with a live enrichment store; Postgres then aborts
    one of the two and nothing is half-written.

    Args:
        session: An open session; the caller commits.
        entity: The kind of both entities.
        survivor_id: The row that stays.
        loser_id: The row about to be deleted.

    Returns:
        What was done.

    Raises:
        StyleStoreError: The two ids are the same, or tags would move onto an edition that
            is not an audiobook. Nothing was written.
    """
    if survivor_id == loser_id:
        raise StyleStoreError(f"cannot merge {entity.value} {survivor_id} into itself")
    for entity_id in sorted((survivor_id, loser_id), key=str):
        _lock(session, entity, entity_id)
    holdings = style_holdings(session, entity, [survivor_id, loser_id])
    operation = style_merge_operation(holdings[survivor_id], holdings[loser_id])
    if operation == NOTHING:
        return StyleMergeResult(NOTHING)
    if operation == DROP:
        links, records, profile = _delete_owner_rows(session, entity, loser_id)
        return StyleMergeResult(DROP, links_deleted=links, records_deleted=records, profile_links_deleted=profile)

    if holdings[loser_id].links:
        _require_owner(session, entity, survivor_id)  # an edition taking tags must be an audiobook
    link_model, owner_column, _owner = _TARGETS[entity]
    record_owner = getattr(StyleScoutRecord, owner_column)
    records_deleted = session.execute(delete(StyleScoutRecord).where(record_owner == survivor_id)).rowcount
    links_moved = session.execute(
        update(link_model).where(getattr(link_model, owner_column) == loser_id).values({owner_column: survivor_id})
    ).rowcount
    records_moved = session.execute(
        update(StyleScoutRecord).where(record_owner == loser_id).values({owner_column: survivor_id})
    ).rowcount
    profile = 0
    if entity is Entity.AUTHOR:
        profile = session.execute(delete(AuthorStyleTag).where(AuthorStyleTag.author_id == loser_id)).rowcount
    return StyleMergeResult(
        MOVE,
        links_moved=links_moved,
        records_moved=records_moved,
        records_deleted=records_deleted,
        profile_links_deleted=profile,
    )


# --- decisions on vocabulary rows (ADR-085) -------------------------------------------------------
#
# The discriminator (`style_vocab/discriminator.py`, run by `etl/style_vocabulary.py`) and the
# owner (`scripts/style_vocabulary.py`) change a tag's status only through `decide` and
# `remove`, which also append the decision to `style_vocabulary_decisions` in the same
# transaction. Rules:
#
# * Scales are never touched: a scale row cannot be decided or removed.
# * A closed list (`StyleField.closed`) cannot gain a tag by decision: accept is refused there.
# * An alias target is an approved tag of the same entity and field; anything else is a
#   failure (`DecisionError`) and nothing is written.
# * Accepting makes the links scouts already stored visible at once, with no re-scout.
#   An alias re-points the links at the target (a link whose owner already has the target is
#   merged into it, evidence winning); a reject or a removal without an alias keeps the
#   links, unread, so re-approving undoes it.
# * The scout records of the entities whose visible tags changed get their coverage counts
#   and `thin` flag recomputed, so the thin sweep sees what readers see.
#
# Concurrency. Every decision takes one transaction-scoped advisory lock, so two decisions
# (two discriminator runs, or a run and the owner) are serialized and each reads what the
# other committed. Before it writes a row it also takes the entity lock of every entity that
# links the tag (`_lock_owners`), the lock a scout store holds while it rewrites an entity's
# links, so a decision and a store on the same entity run one after the other (found in the
# adversarial review of PR #218: without them they could deadlock, or a store's insert could
# hit a unique violation). Links are moved in one statement per table, so a link committed
# meanwhile is never deleted without being copied. Residual: an entity that did NOT link the
# tag when the decision started, whose store read the vocabulary before the alias committed,
# links the now-rejected row; `repoint_aliased_links`, run at the start and end of every
# discriminator run, moves such links. Until then that one tag is not read there.
#
# Author profiles. `decide` and `remove` return the authors whose blended profile may have
# changed; the caller recomputes each in its own transaction after this one commits
# (`recompute_author_profile`), which keeps a decision's lock set small.

ACCEPT = "accept"
ALIAS = "alias"
REJECT = "reject"
REMOVE = "remove"
DEFERRED = "deferred"
DECISIONS = (ACCEPT, ALIAS, REJECT, REMOVE, DEFERRED)
DISCRIMINATOR = "discriminator"
OWNER = "owner"

VOCABULARY_DECISION_LOCK_NAMESPACE = 85
_DECISION_LOCK_KEY = "style-vocabulary-decisions"
REASON_MAX = 500
DEFINITION_MAX = 160

# The scouted link tables: owner column and the entity whose fields they hold.
_SCOUTED_LINKS: tuple[tuple[type, str, Entity], ...] = (
    (WorkStyleTag, "work_id", Entity.WORK),
    (AuthorScoutedStyleTag, "author_id", Entity.AUTHOR),
    (NarratorStyleTag, "narrator_id", Entity.NARRATOR),
    (EditionStyleTag, "edition_id", Entity.EDITION),
)


class DecisionError(StyleStoreError):
    """The decision may not be made as asked. Nothing was written."""


@dataclass(frozen=True)
class DecisionResult:
    """What `decide`, `remove` or `repoint_aliased_links` did.

    Attributes:
        vocabulary_id: The tag decided.
        decision: ``accept``, ``alias``, ``reject`` or ``remove``.
        status: The tag's status afterwards.
        alias_to: The alias target, when there is one.
        links_repointed: Links moved to the alias target.
        links_merged: Links dropped because their owner already had the target.
        aliases_repointed: Other rejected rows whose alias moved to the new target.
        records_refreshed: Scout records whose coverage was recomputed.
        affected_authors: Authors whose blended profile the caller must recompute.
    """

    vocabulary_id: UUID
    decision: str
    status: str
    alias_to: UUID | None = None
    links_repointed: int = 0
    links_merged: int = 0
    aliases_repointed: int = 0
    records_refreshed: int = 0
    affected_authors: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class VocabularyTagRow:
    """A vocabulary row with what a decision needs to know about it."""

    id: UUID
    entity: str
    field: str
    kind: str
    name: str
    definition: str | None
    status: str
    alias_to: UUID | None
    created_at: datetime


@dataclass(frozen=True)
class ProposedTag:
    """A ``proposed`` tag waiting for a decision.

    Attributes:
        row: The vocabulary row.
        links: How many entities link it (invisibly).
        last_attempt: When the discriminator last deferred it; None if never.
    """

    row: VocabularyTagRow
    links: int
    last_attempt: datetime | None = None


@dataclass(frozen=True)
class DecisionLogEntry:
    """One logged decision with the names a digest prints.

    ``links`` is how many entities link the tag now, or its alias target for an alias.
    """

    id: UUID
    vocabulary_id: UUID
    entity: str
    field: str
    name: str
    decision: str
    decided_by: str
    decided_at: datetime
    reason: str
    previous_status: str
    alias_name: str | None
    definition: str | None
    links: int
    evidence: Mapping | None


_TAG_COLUMNS = (
    StyleVocabularyTag.id,
    StyleVocabularyTag.entity,
    StyleVocabularyTag.field,
    StyleVocabularyTag.kind,
    StyleVocabularyTag.name,
    StyleVocabularyTag.definition,
    StyleVocabularyTag.status,
    StyleVocabularyTag.alias_to,
    StyleVocabularyTag.created_at,
)


def _decision_lock(session: Session) -> None:
    advisory_xact_lock(session, VOCABULARY_DECISION_LOCK_NAMESPACE, _DECISION_LOCK_KEY)


def lock_decisions(session: Session) -> datetime:
    """Take the decision lock until the transaction ends and return the database's clock.

    For the digest: holding the lock while it reads its window means no decision is in
    flight, and any decision made later takes its time after this one (``decision_clock``),
    so it falls in the next window. A decision's time read before the lock, or from another
    machine's clock, could fall behind a window already sent and never be reported.
    """
    _decision_lock(session)
    return decision_clock(session)


def decision_clock(session: Session) -> datetime:
    """The database's clock, read after the decision lock: one clock for every writer."""
    return session.execute(select(func.clock_timestamp())).scalar_one()


def get_tag(session: Session, vocabulary_id: UUID) -> VocabularyTagRow | None:
    """One vocabulary row by id, in any status."""
    row = session.execute(select(*_TAG_COLUMNS).where(StyleVocabularyTag.id == vocabulary_id)).first()
    return VocabularyTagRow(*row) if row else None


def find_tag(session: Session, scope: str, field_name: str, name: str) -> VocabularyTagRow | None:
    """A vocabulary row of a field by name, compared form-insensitively, in any status."""
    statement = select(*_TAG_COLUMNS).where(
        StyleVocabularyTag.entity == scope,
        StyleVocabularyTag.field == field_name,
        StyleVocabularyTag.match_key == match_key(canonical_form(name)),
    )
    row = session.execute(statement).first()
    return VocabularyTagRow(*row) if row else None


def approved_tags(session: Session, scope: str, field_name: str) -> list[VocabularyTagRow]:
    """The approved tags of one field, by name."""
    statement = (
        select(*_TAG_COLUMNS)
        .where(
            StyleVocabularyTag.entity == scope,
            StyleVocabularyTag.field == field_name,
            StyleVocabularyTag.status == APPROVED,
        )
        .order_by(StyleVocabularyTag.scale_position, StyleVocabularyTag.name)
    )
    return [VocabularyTagRow(*row) for row in session.execute(statement)]


def approved_tag_embeddings(session: Session, scope: str, field_name: str) -> dict[UUID, list[float]]:
    """Stored embeddings of a field's approved tags (a tag with none is absent)."""
    statement = select(StyleVocabularyTag.id, StyleVocabularyTag.embedding).where(
        StyleVocabularyTag.entity == scope,
        StyleVocabularyTag.field == field_name,
        StyleVocabularyTag.status == APPROVED,
        StyleVocabularyTag.embedding.is_not(None),
    )
    return {row.id: [float(x) for x in row.embedding] for row in session.execute(statement)}


def _link_counts(session: Session, ids: Sequence[UUID]) -> dict[UUID, int]:
    counts: dict[UUID, int] = dict.fromkeys(ids, 0)
    if not ids:
        return counts
    for link_model, _owner, _entity in _SCOUTED_LINKS:
        statement = (
            select(link_model.vocabulary_id, func.count())
            .where(link_model.vocabulary_id.in_(list(ids)))
            .group_by(link_model.vocabulary_id)
        )
        for vocabulary_id, count in session.execute(statement):
            counts[vocabulary_id] += count
    return counts


def last_deferred(session: Session, ids: Sequence[UUID]) -> dict[UUID, datetime]:
    """When the discriminator last deferred each tag (absent: never)."""
    if not ids:
        return {}
    statement = (
        select(StyleVocabularyDecision.vocabulary_id, func.max(StyleVocabularyDecision.decided_at))
        .where(StyleVocabularyDecision.vocabulary_id.in_(list(ids)), StyleVocabularyDecision.decision == DEFERRED)
        .group_by(StyleVocabularyDecision.vocabulary_id)
    )
    return dict(session.execute(statement).all())


def list_proposed(session: Session, scope: str | None = None) -> list[ProposedTag]:
    """Every ``proposed`` tag: never tried first, then least recently deferred, then oldest.

    Args:
        session: An open session.
        scope: ``book``, ``narrator`` or ``edition``; None for all.
    """
    statement = select(*_TAG_COLUMNS).where(StyleVocabularyTag.status == PROPOSED)
    if scope is not None:
        statement = statement.where(StyleVocabularyTag.entity == scope)
    rows = [VocabularyTagRow(*row) for row in session.execute(statement)]
    ids = [row.id for row in rows]
    links = _link_counts(session, ids)
    attempts = last_deferred(session, ids)
    out = [ProposedTag(row, links[row.id], attempts.get(row.id)) for row in rows]
    epoch = datetime.min.replace(tzinfo=UTC)
    out.sort(key=lambda p: (p.last_attempt is not None, p.last_attempt or epoch, p.row.created_at, p.row.name))
    return out


def linked_owners(session: Session, vocabulary_id: UUID, limit: int = 5) -> list[tuple[Entity, UUID]]:
    """Up to ``limit`` entities that link a tag, earliest scout first."""
    found: list[tuple[datetime, Entity, UUID]] = []
    for link_model, owner, entity in _SCOUTED_LINKS:
        column = getattr(link_model, owner)
        statement = (
            select(column, link_model.scouted_at)
            .where(link_model.vocabulary_id == vocabulary_id)
            .order_by(link_model.scouted_at, column)
            .limit(limit)
        )
        found.extend((scouted_at, entity, owner_id) for owner_id, scouted_at in session.execute(statement))
    found.sort(key=lambda item: (item[0], str(item[2])))
    return [(entity, owner_id) for _at, entity, owner_id in found[:limit]]


def _clean_line(value: str | None, what: str, limit: int) -> str:
    text = " ".join((value or "").split())
    if not text:
        raise DecisionError(f"a {what} is required")
    if len(text) > limit:
        raise DecisionError(f"the {what} is longer than {limit} characters")
    return text


def _owners_linking(session: Session, ids: Sequence[UUID]) -> dict[Entity, set[UUID]]:
    owners: dict[Entity, set[UUID]] = {}
    for link_model, owner, entity in _SCOUTED_LINKS:
        column = getattr(link_model, owner)
        found = set(session.execute(select(column).where(link_model.vocabulary_id.in_(list(ids)))).scalars())
        if found:
            owners.setdefault(entity, set()).update(found)
    return owners


def _authors_for(session: Session, ids: Sequence[UUID], owners: Mapping[Entity, set[UUID]]) -> tuple[UUID, ...]:
    """Authors whose blend can change: they link one of ``ids`` in their scouted profile or
    stored blend, or are credited on a work that links one."""
    authors = set(owners.get(Entity.AUTHOR, set()))
    authors |= set(
        session.execute(select(AuthorStyleTag.author_id).where(AuthorStyleTag.vocabulary_id.in_(list(ids)))).scalars()
    )
    works = owners.get(Entity.WORK)
    if works:
        authors |= set(
            session.execute(
                select(WorkContributor.author_id).where(
                    WorkContributor.work_id.in_(list(works)), WorkContributor.role == AUTHOR_ROLE
                )
            ).scalars()
        )
    return tuple(sorted(authors, key=str))


def _repoint_links(session: Session, source: UUID, target: UUID) -> tuple[int, int]:
    """Move every scouted link of ``source`` to ``target``.

    ONE statement per link table (DELETE ... RETURNING feeding INSERT ... ON CONFLICT), so
    one snapshot sees both halves: a link a concurrent store commits in between can never be
    deleted without being copied (it stays on ``source`` for `repoint_aliased_links`). A link
    whose owner already has ``target`` is merged into it, its provenance becoming evidence if
    either was (as `plan_links` merges two names for one tag). Returns (moved, merged).
    """
    moved = merged = 0
    for link_model, owner, _entity in _SCOUTED_LINKS:
        table = link_model.__tablename__
        # Table and column names are this module's constants, never input.
        statement = text(
            f"""
            WITH moved AS (
                DELETE FROM {table} WHERE vocabulary_id = :source
                RETURNING {owner}, entity, field, kind, provenance, scouted_at
            )
            INSERT INTO {table} AS link ({owner}, vocabulary_id, entity, field, kind, provenance, scouted_at)
            SELECT {owner}, :target, entity, field, kind, provenance, scouted_at FROM moved
            ON CONFLICT ({owner}, vocabulary_id) DO UPDATE
                SET provenance = CASE WHEN EXCLUDED.provenance = 'evidence' THEN 'evidence' ELSE link.provenance END
            RETURNING (xmax = 0) AS inserted
            """
        )
        rows = session.execute(statement, {"source": source, "target": target}).scalars().all()
        moved += sum(1 for inserted in rows if inserted)
        merged += sum(1 for inserted in rows if not inserted)
    return moved, merged


def _lock_owners(session: Session, owners: Mapping[Entity, set[UUID]]) -> None:
    """Take the entity lock of every owner whose links a decision changes, in one global order
    (works, then authors, then narrators, then editions, each by id), before any row write.

    A scout store holds its entity's lock (then its authors') while it deletes and rewrites the
    entity's links, so with these locks a decision and a store on the same entity run one after
    the other: no deadlock on their link rows, no unique violation, and a store that waited
    reads the vocabulary as the decision left it. Stores take work before author, as this
    order does, and never take the decision lock, so no cycle can form. Cost: one advisory lock
    per linked entity, held until the decision commits.
    """
    for entity in (Entity.WORK, Entity.AUTHOR, Entity.NARRATOR, Entity.EDITION):
        for owner_id in sorted(owners.get(entity, ()), key=str):
            _lock(session, entity, owner_id)


def _refresh_coverage(
    session: Session, owners: Mapping[Entity, set[UUID]], vocabulary: Vocabulary = SEED_VOCABULARY
) -> int:
    """Recompute the coverage counts and `thin` of the ``tagged`` scout records of ``owners``
    from their approved links, as `store_scout` computes them. Returns records updated."""
    refreshed = 0
    for link_model, owner, entity in _SCOUTED_LINKS:
        ids = owners.get(entity)
        if not ids:
            continue
        fields = [f.name for f in vocabulary.fields_for(entity)]
        owner_column = getattr(link_model, owner)
        sources: dict[UUID, dict[str, set[str]]] = {}
        statement = (
            select(owner_column, StyleVocabularyTag.field, link_model.provenance)
            .join(StyleVocabularyTag, StyleVocabularyTag.id == link_model.vocabulary_id)
            .where(owner_column.in_(list(ids)), StyleVocabularyTag.status == APPROVED)
        )
        for owner_id, field_name, provenance in session.execute(statement):
            sources.setdefault(owner_id, {}).setdefault(field_name, set()).add(provenance)
        record_owner = getattr(StyleScoutRecord, owner)
        for owner_id in sorted(ids, key=str):
            by_field = sources.get(owner_id, {})
            evidence = sum(1 for f in fields if EVIDENCE in by_field.get(f, ()))
            memory = sum(1 for f in fields if by_field.get(f) == {MEMORY})
            refreshed += session.execute(
                update(StyleScoutRecord)
                .where(record_owner == owner_id, StyleScoutRecord.outcome == TAGGED)
                .values(
                    evidence_fields=evidence,
                    memory_fields=memory,
                    empty_fields=len(fields) - evidence - memory,
                    thin=evidence < thin_threshold(len(fields)),
                )
            ).rowcount
    return refreshed


def _log(
    session: Session,
    row: VocabularyTagRow,
    decision: str,
    *,
    decided_by: str,
    reason: str,
    now: datetime,
    alias_to: UUID | None = None,
    definition: str | None = None,
    evidence: Mapping | None = None,
) -> None:
    session.execute(
        insert(StyleVocabularyDecision).values(
            vocabulary_id=row.id,
            decision=decision,
            decided_by=decided_by,
            decided_at=now,
            reason=reason,
            alias_to=alias_to,
            definition=definition,
            previous_status=row.status,
            evidence=None if evidence is None else dict(evidence),
        )
    )


def _alias_target(session: Session, row: VocabularyTagRow, alias_to: UUID | None) -> VocabularyTagRow:
    target = get_tag(session, alias_to) if alias_to is not None else None
    if target is None:
        raise DecisionError(f"alias target {alias_to} does not exist")
    if target.id == row.id:
        raise DecisionError(f"{row.name!r} cannot be an alias of itself")
    if (target.entity, target.field) != (row.entity, row.field):
        raise DecisionError(
            f"alias target {target.name!r} is a {target.entity} {target.field!r} tag, not {row.entity} {row.field!r}"
        )
    if target.status != APPROVED:
        raise DecisionError(f"alias target {target.name!r} is {target.status}, not approved")
    return target


def _field_of(row: VocabularyTagRow, vocabulary: Vocabulary) -> StyleField:
    entity = next(e for e, scope in SCOPES.items() if scope == row.entity)
    style_field = vocabulary.get(entity, row.field)
    if style_field is None:  # pragma: no cover - the database's foreign key to style_fields
        raise DecisionError(f"{row.field!r} is not a {row.entity} field")
    return style_field


def decide(
    session: Session,
    vocabulary_id: UUID,
    decision: str,
    *,
    decided_by: str,
    reason: str,
    alias_to: UUID | None = None,
    definition: str | None = None,
    embedding: Sequence[float] | None = None,
    evidence: Mapping | None = None,
    now: datetime | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> DecisionResult:
    """Accept, alias or reject a tag, and log the decision.

    The discriminator decides ``proposed`` tags only. The owner may also re-approve a
    ``rejected`` tag (``accept``), which undoes a removal: the links kept since are visible
    again (links an alias moved stay with the alias target).

    Args:
        session: An open session; the caller commits, then recomputes
            ``result.affected_authors``.
        vocabulary_id: The tag.
        decision: ``accept``, ``alias`` or ``reject``.
        decided_by: ``discriminator`` or ``owner``.
        reason: One line.
        alias_to: The approved tag of the same field, for ``alias``.
        definition: One line, for ``accept`` (optional when re-approving a tag that has one).
        embedding: The accepted tag's embedding of "field: Tag — definition"; optional. This
            module never embeds: the callers (`etl/style_vocabulary.py`) embed an accepted
            tag from its stored row after commit (`tag_embeddings.fill_missing`). An accept
            that changes the definition without an embedding clears the stored one.
        evidence: For the discriminator: model, neighbours shown, search queries.
        now: Decision time; defaults to the database's clock, read after the decision lock
            (`decision_clock`), so the weekly digest's windows never miss it.
        vocabulary: Field definitions (closed lists, field counts for coverage).

    Returns:
        What was done.

    Raises:
        DecisionError: The tag does not exist, is a scale step, is not in a status this
            decider may decide, a closed list would gain a tag, the alias target is not an
            approved tag of the same field, or a required line is missing. Nothing was
            written.
    """
    if decision not in (ACCEPT, ALIAS, REJECT):
        raise DecisionError(f"unknown decision {decision!r} (a removal is `remove`)")
    if decided_by not in (DISCRIMINATOR, OWNER):
        raise DecisionError(f"decided_by must be discriminator or owner, not {decided_by!r}")
    reason = _clean_line(reason, "reason", REASON_MAX)
    if decision != ALIAS and alias_to is not None:
        raise DecisionError("only an alias names an alias target")
    if embedding is not None and len(embedding) != EMBEDDING_DIMENSIONS:
        raise DecisionError(f"embedding has {len(embedding)} dimensions, not {EMBEDDING_DIMENSIONS}")

    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_tag(session, vocabulary_id)
    if row is None:
        raise DecisionError(f"no vocabulary row {vocabulary_id}")
    if row.kind == FieldKind.SCALE.value:
        raise DecisionError(f"{row.name!r} is a {row.field!r} scale step; scales are never decided")
    allowed = {PROPOSED, REJECTED} if (decided_by == OWNER and decision == ACCEPT) else {PROPOSED}
    if row.status not in allowed:
        raise DecisionError(f"{row.name!r} is {row.status}; the {decided_by} cannot {decision} it")
    style_field = _field_of(row, vocabulary)

    values: dict = {"decided_by": decided_by, "decided_at": now, "reason": reason}
    target: VocabularyTagRow | None = None
    if decision == ACCEPT:
        if style_field.closed and row.status == PROPOSED:
            # Re-approving a removed tag of a closed list restores it; a proposal never joins one.
            raise DecisionError(f"{row.field!r} is a closed list: a proposal there can only be aliased or rejected")
        if not storable_name(row.name):
            raise DecisionError(f"{row.name!r} is not a storable tag name")
        definition = _clean_line(definition or row.definition, "definition", DEFINITION_MAX)
        values.update(status=APPROVED, alias_to=None, definition=definition)
        if embedding is not None:
            values["embedding"] = list(embedding)
        elif definition != row.definition:
            # A stored vector was built from the old definition and `store_tag_embeddings`
            # never overwrites: clear it so the caller's fill embeds the new text.
            values["embedding"] = None
    elif decision == ALIAS:
        target = _alias_target(session, row, alias_to)
        values.update(status=REJECTED, alias_to=target.id)
    else:
        values.update(status=REJECTED, alias_to=None)

    # Only owners of THIS tag change: one that holds only the alias target keeps what it reads.
    ids = [row.id]
    owners = _owners_linking(session, ids)
    _lock_owners(session, owners)
    session.execute(update(StyleVocabularyTag).where(StyleVocabularyTag.id == row.id).values(**values))
    moved = merged = 0
    if target is not None:
        moved, merged = _repoint_links(session, row.id, target.id)
    _log(
        session,
        row,
        decision,
        decided_by=decided_by,
        reason=reason,
        now=now,
        alias_to=target.id if target else None,
        definition=values["definition"] if decision == ACCEPT else None,
        evidence=evidence,
    )
    refreshed = _refresh_coverage(session, owners, vocabulary)
    authors = _authors_for(session, ids, owners)
    session.flush()
    return DecisionResult(
        row.id,
        decision,
        values["status"],
        target.id if target else None,
        links_repointed=moved,
        links_merged=merged,
        records_refreshed=refreshed,
        affected_authors=authors,
    )


def remove(
    session: Session,
    vocabulary_id: UUID,
    *,
    reason: str,
    alias_to: UUID | None = None,
    now: datetime | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> DecisionResult:
    """The owner removes an approved tag (seeded or accepted): status ``rejected``, decided
    by ``owner``, logged as ``remove``.

    Without an alias the tag's links are kept and stop being read at once, so re-approving
    (`decide` ``accept`` by the owner) undoes it. With an alias the links are re-pointed at
    the target, and every rejected row that aliased this tag now aliases the target, so no
    alias chain is left. The tag leaves the next classify prompt either way.

    Raises:
        DecisionError: The tag does not exist, is a scale step, is not approved, or the
            alias target is not another approved tag of the same field. Nothing was written.
    """
    reason = _clean_line(reason, "reason", REASON_MAX)
    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_tag(session, vocabulary_id)
    if row is None:
        raise DecisionError(f"no vocabulary row {vocabulary_id}")
    if row.kind == FieldKind.SCALE.value:
        raise DecisionError(f"{row.name!r} is a {row.field!r} scale step; scales are never removed")
    if row.status != APPROVED:
        raise DecisionError(f"{row.name!r} is {row.status}; only an approved tag can be removed (use decide)")
    target = _alias_target(session, row, alias_to) if alias_to is not None else None
    # Only owners of THIS tag change: one that holds only the alias target keeps what it reads.
    ids = [row.id]
    owners = _owners_linking(session, ids)
    _lock_owners(session, owners)
    session.execute(
        update(StyleVocabularyTag)
        .where(StyleVocabularyTag.id == row.id)
        .values(
            status=REJECTED, alias_to=target.id if target else None, decided_by=OWNER, decided_at=now, reason=reason
        )
    )
    moved = merged = flattened = 0
    if target is not None:
        moved, merged = _repoint_links(session, row.id, target.id)
        flattened = session.execute(
            update(StyleVocabularyTag).where(StyleVocabularyTag.alias_to == row.id).values(alias_to=target.id)
        ).rowcount
    _log(session, row, REMOVE, decided_by=OWNER, reason=reason, now=now, alias_to=target.id if target else None)
    refreshed = _refresh_coverage(session, owners, vocabulary)
    authors = _authors_for(session, ids, owners)
    session.flush()
    return DecisionResult(
        row.id,
        REMOVE,
        REJECTED,
        target.id if target else None,
        links_repointed=moved,
        links_merged=merged,
        aliases_repointed=flattened,
        records_refreshed=refreshed,
        affected_authors=authors,
    )


def record_deferred(
    session: Session,
    vocabulary_id: UUID,
    *,
    reason: str,
    evidence: Mapping | None = None,
    now: datetime | None = None,
) -> bool:
    """Log that the discriminator tried a proposed tag and decided nothing; the tag stays
    ``proposed`` and invisible. Returns False, logging nothing, when the tag is no longer
    proposed (someone decided it meanwhile)."""
    reason = _clean_line(reason, "reason", REASON_MAX)
    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_tag(session, vocabulary_id)
    if row is None or row.status != PROPOSED:
        return False
    _log(session, row, DEFERRED, decided_by=DISCRIMINATOR, reason=reason, now=now, evidence=evidence)
    session.flush()
    return True


def repoint_aliased_links(session: Session, vocabulary: Vocabulary = SEED_VOCABULARY) -> DecisionResult | None:
    """Move links that still point at a rejected tag whose alias target is approved.

    A scout store that planned its links before an alias committed can insert a link to the
    newly rejected tag after it (the concurrency note above). Idempotent; logs nothing (the
    alias is already logged). Returns None when there was nothing to move.
    """
    _decision_lock(session)
    target = StyleVocabularyTag.__table__.alias("alias_target")
    statement = (
        select(StyleVocabularyTag.id, StyleVocabularyTag.alias_to)
        .join(target, target.c.id == StyleVocabularyTag.alias_to)
        .where(StyleVocabularyTag.status == REJECTED, target.c.status == APPROVED)
        .order_by(StyleVocabularyTag.id)
    )
    pairs = list(session.execute(statement).tuples())
    counts = _link_counts(session, [source for source, _target in pairs])
    pairs = [(source, alias) for source, alias in pairs if counts[source]]
    if not pairs:
        return None
    ids = [source for source, _alias in pairs]
    owners = _owners_linking(session, ids)
    _lock_owners(session, owners)
    moved = merged = 0
    for source, alias in pairs:
        pair_moved, pair_merged = _repoint_links(session, source, alias)
        moved, merged = moved + pair_moved, merged + pair_merged
    refreshed = _refresh_coverage(session, owners, vocabulary)
    authors = _authors_for(session, ids, owners)
    session.flush()
    return DecisionResult(
        pairs[0][0],
        ALIAS,
        REJECTED,
        None,
        links_repointed=moved,
        links_merged=merged,
        records_refreshed=refreshed,
        affected_authors=authors,
    )


def decisions_between(session: Session, start: datetime, end: datetime) -> list[DecisionLogEntry]:
    """Logged decisions with ``start <= decided_at < end``, oldest first, with the tag's
    names and how many entities link the tag (or its alias target) now."""
    target = StyleVocabularyTag.__table__.alias("alias_target")
    statement = (
        select(
            StyleVocabularyDecision.id,
            StyleVocabularyDecision.vocabulary_id,
            StyleVocabularyTag.entity,
            StyleVocabularyTag.field,
            StyleVocabularyTag.name,
            StyleVocabularyDecision.decision,
            StyleVocabularyDecision.decided_by,
            StyleVocabularyDecision.decided_at,
            StyleVocabularyDecision.reason,
            StyleVocabularyDecision.previous_status,
            target.c.name.label("alias_name"),
            StyleVocabularyDecision.definition,
            StyleVocabularyDecision.alias_to,
            StyleVocabularyDecision.evidence,
        )
        .join(StyleVocabularyTag, StyleVocabularyTag.id == StyleVocabularyDecision.vocabulary_id)
        .outerjoin(target, target.c.id == StyleVocabularyDecision.alias_to)
        .where(StyleVocabularyDecision.decided_at >= start, StyleVocabularyDecision.decided_at < end)
        .order_by(StyleVocabularyDecision.decided_at, StyleVocabularyDecision.id)
    )
    rows = session.execute(statement).all()
    links = _link_counts(session, list({row.alias_to or row.vocabulary_id for row in rows}))
    return [
        DecisionLogEntry(
            row.id,
            row.vocabulary_id,
            row.entity,
            row.field,
            row.name,
            row.decision,
            row.decided_by,
            row.decided_at,
            row.reason,
            row.previous_status,
            row.alias_name,
            row.definition,
            links[row.alias_to or row.vocabulary_id],
            row.evidence,
        )
        for row in rows
    ]


def latest_digest_end(session: Session) -> datetime | None:
    """Where the last digest that was sent stopped; None before the first."""
    return session.execute(select(func.max(StyleVocabularyDigest.period_end))).scalar_one_or_none()


def record_digest(
    session: Session, start: datetime, end: datetime, decisions: int, *, now: datetime | None = None
) -> None:
    """Record that a digest covering ``[start, end)`` was sent."""
    session.execute(
        insert(StyleVocabularyDigest).values(
            period_start=start, period_end=end, sent_at=now or datetime.now(UTC), decisions=decisions
        )
    )
    session.flush()
