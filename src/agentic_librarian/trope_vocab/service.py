"""Every status change of a trope, and the reads the trope discriminator needs (GH #204, ADR-088).

INVARIANT: this module is the only writer of `tropes.status`, `alias_to`, `decided_by`,
`decided_at` and `reason` after creation, of `trope_decisions` and of `trope_digests`. The
one other writer of a status is creation: `TropeManager.standardize_trope` inserts a new
scout trope as `proposed`, and the trope clean-up's move (`etl/trope_cleanup.py`, GH #377)
inserts its new target as `proposed` and accepts it here in the same transaction, under the
decision lock, so its creation is logged; every other insert takes the server default, `approved`.

What a reader sees: approved tropes only. A `proposed` trope is linked at once and invisible
until decided; a `rejected` one keeps its links unread (an owner's re-approval makes them
visible again) unless it was aliased, which moved them to the target.

Nothing here calls a model, the network or an embedder. Functions take an open Session and
never commit: the caller owns the transaction, so a status change, its links and its log row
land together or not at all.

Concurrency. One transaction-scoped advisory lock (`DECISION_LOCK_NAMESPACE`) serializes
every decision and the digest's read of its window; a decision's time is the database clock
read after that lock, so it never lands in a window the digest already sent (ADR-085's rule).
Links move in ONE statement (DELETE ... RETURNING feeding INSERT ... ON CONFLICT), so a link
committed meanwhile is never deleted without being copied. A store that read a trope before an
alias committed can still link the now-rejected row: `repoint_aliased_links` moves those, and
the discriminator run calls it at its start and end. Persist inserts a work's link with the
ORM after its own lookup; if an alias inserts the same (work, target) link in between, that
persist fails on the primary key and its task retries (named in ADR-088).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import String, func, insert, literal, null, select, text, update
from sqlalchemy.orm import Session

from agentic_librarian.db.get_or_create import advisory_xact_lock
from agentic_librarian.db.models import (
    TROPE_APPROVED,
    TROPE_DECISIONS,
    TROPE_PROPOSED,
    TROPE_REJECTED,
    Author,
    Trope,
    TropeDecision,
    TropeDigest,
    Work,
    WorkContributor,
    WorkTrope,
)

APPROVED, PROPOSED, REJECTED = TROPE_APPROVED, TROPE_PROPOSED, TROPE_REJECTED
ACCEPT, ALIAS, REJECT, REMOVE, DEFERRED = TROPE_DECISIONS
DECISIONS = TROPE_DECISIONS
DISCRIMINATOR, OWNER = "discriminator", "owner"

# pg_advisory_xact_lock(namespace, hashtext(key)); see db/get_or_create.py for the other classes.
DECISION_LOCK_NAMESPACE = 204
_DECISION_LOCK_KEY = "trope-decisions"
REASON_MAX = 500
DEFINITION_MAX = 160
EMBEDDING_DIMENSIONS = 1536
AUTHOR_ROLE = "Author"


class DecisionError(ValueError):
    """The decision may not be made as asked. Nothing was written."""


@dataclass(frozen=True)
class TropeRow:
    """A trope with what a decision needs to know about it."""

    id: UUID
    name: str
    description: str | None
    status: str
    alias_to: UUID | None
    created_at: datetime
    has_embedding: bool


@dataclass(frozen=True)
class DecisionResult:
    """What `decide`, `remove` or `repoint_aliased_links` did.

    Attributes:
        trope_id: The trope decided.
        decision: ``accept``, ``alias``, ``reject`` or ``remove``.
        status: The trope's status afterwards.
        alias_to: The alias target, when there is one.
        links_repointed: Links moved to the alias target.
        links_merged: Links folded into a link the work already had to the target.
        aliases_repointed: Other rejected tropes whose alias moved to the new target.
    """

    trope_id: UUID
    decision: str
    status: str
    alias_to: UUID | None = None
    links_repointed: int = 0
    links_merged: int = 0
    aliases_repointed: int = 0


@dataclass(frozen=True)
class ProposedTrope:
    """A ``proposed`` trope waiting for a decision: how many works link it (invisibly) and
    when the discriminator last deferred it (None: never)."""

    row: TropeRow
    links: int
    last_attempt: datetime | None = None


@dataclass(frozen=True)
class DecisionLogEntry:
    """One logged decision with the names a digest prints. ``links`` is how many works link
    the trope now, or its alias target for an alias."""

    id: UUID
    trope_id: UUID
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


_COLUMNS = (
    Trope.id,
    Trope.name,
    Trope.description,
    Trope.status,
    Trope.alias_to,
    Trope.created_at,
    Trope.embedding.is_not(None),
)
# The same row on the schema BEFORE migration a4ff97e8b8da (no review columns): every trope
# is approved and none has an alias (CLAUDE.md rule 11; the read-only trial runs there).
_PRE_REVIEW_COLUMNS = (
    Trope.id,
    Trope.name,
    Trope.description,
    literal(APPROVED, String).label("status"),
    null().label("alias_to"),
    null().label("created_at"),
    Trope.embedding.is_not(None),
)
MIGRATION = "a4ff97e8b8da"
_REVIEW_COLUMN_PROBE = text(
    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
    "WHERE table_schema = current_schema() AND table_name = 'tropes' AND column_name = 'status')"
)


def has_review_columns(session: Session) -> bool:
    """Whether migration a4ff97e8b8da is applied (``tropes.status`` exists): a column probe,
    so a caller can read the schema before it instead of failing on UndefinedColumn."""
    return bool(session.execute(_REVIEW_COLUMN_PROBE).scalar())


def _columns(reviewed: bool) -> tuple:
    return _COLUMNS if reviewed else _PRE_REVIEW_COLUMNS


def _row(values) -> TropeRow:
    return TropeRow(*values)


# --- locks and clock -------------------------------------------------------------------------------------


def _decision_lock(session: Session) -> None:
    advisory_xact_lock(session, DECISION_LOCK_NAMESPACE, _DECISION_LOCK_KEY)


def decision_clock(session: Session) -> datetime:
    """The database's clock, read after the decision lock: one clock for every writer."""
    return session.execute(select(func.clock_timestamp())).scalar_one()


def lock_decisions(session: Session) -> datetime:
    """Take the decision lock until the transaction ends and return the database's clock (for
    the digest: no decision is in flight while it reads its window)."""
    _decision_lock(session)
    return decision_clock(session)


# --- reads -----------------------------------------------------------------------------------------------


def get_trope(session: Session, trope_id: UUID) -> TropeRow | None:
    """One trope by id, in any status."""
    row = session.execute(select(*_COLUMNS).where(Trope.id == trope_id)).first()
    return _row(row) if row else None


def find_trope(session: Session, name: str, *, reviewed: bool = True) -> TropeRow | None:
    """A trope by its exact name, else by its name in any case when only one matches.
    ``reviewed=False`` reads the schema before a4ff97e8b8da (every trope approved)."""
    columns = _columns(reviewed)
    row = session.execute(select(*columns).where(Trope.name == name)).first()
    if row:
        return _row(row)
    rows = session.execute(select(*columns).where(func.lower(Trope.name) == name.strip().lower())).all()
    return _row(rows[0]) if len(rows) == 1 else None


def link_counts(session: Session, ids: Sequence[UUID]) -> dict[UUID, int]:
    """How many works link each trope."""
    counts: dict[UUID, int] = dict.fromkeys(ids, 0)
    if ids:
        statement = (
            select(WorkTrope.trope_id, func.count())
            .where(WorkTrope.trope_id.in_(list(ids)))
            .group_by(WorkTrope.trope_id)
        )
        counts.update(dict(session.execute(statement).all()))
    return counts


def last_deferred(session: Session, ids: Sequence[UUID]) -> dict[UUID, datetime]:
    """When the discriminator last deferred each trope (absent: never)."""
    if not ids:
        return {}
    statement = (
        select(TropeDecision.trope_id, func.max(TropeDecision.decided_at))
        .where(TropeDecision.trope_id.in_(list(ids)), TropeDecision.decision == DEFERRED)
        .group_by(TropeDecision.trope_id)
    )
    return dict(session.execute(statement).all())


def list_proposed(session: Session) -> list[ProposedTrope]:
    """Every ``proposed`` trope: never tried first, then least recently deferred, then oldest."""
    rows = [_row(r) for r in session.execute(select(*_COLUMNS).where(Trope.status == PROPOSED))]
    ids = [row.id for row in rows]
    links = link_counts(session, ids)
    attempts = last_deferred(session, ids)
    out = [ProposedTrope(row, links[row.id], attempts.get(row.id)) for row in rows]
    epoch = datetime.min.replace(tzinfo=UTC)
    out.sort(key=lambda p: (p.last_attempt is not None, p.last_attempt or epoch, p.row.created_at, p.row.name))
    return out


def approved_names(session: Session, *, reviewed: bool = True) -> list[str]:
    """Every approved trope's name (the spelling lookup compares against all of them); every
    trope's before a4ff97e8b8da."""
    statement = select(Trope.name).order_by(Trope.name)
    if reviewed:
        statement = statement.where(Trope.status == APPROVED)
    return list(session.execute(statement).scalars())


def stored_embedding(session: Session, trope_id: UUID) -> list[float] | None:
    """A trope's stored embedding, or None."""
    vector = session.execute(select(Trope.embedding).where(Trope.id == trope_id)).scalar_one_or_none()
    return None if vector is None else [float(x) for x in vector]


def nearest_approved(
    session: Session, vector: Sequence[float], k: int, *, exclude: UUID | None = None, reviewed: bool = True
) -> list[tuple[str, str | None, float]]:
    """The ``k`` approved tropes nearest to ``vector`` by cosine distance, nearest first:
    (name, description, distance). Every trope counts before a4ff97e8b8da."""
    distance = Trope.embedding.cosine_distance(list(vector))
    statement = (
        select(Trope.name, Trope.description, distance)
        .where(Trope.embedding.is_not(None))
        .order_by(distance, Trope.name)
        .limit(k)
    )
    if reviewed:
        statement = statement.where(Trope.status == APPROVED)
    if exclude is not None:
        statement = statement.where(Trope.id != exclude)
    return [(name, description, round(float(d), 4)) for name, description, d in session.execute(statement)]


def aliased_spellings(session: Session, *, reviewed: bool = True) -> list[tuple[str, str]]:
    """(rejected trope, its approved alias target) for every alias on record; none before
    a4ff97e8b8da."""
    if not reviewed:
        return []
    target = Trope.__table__.alias("alias_target")
    statement = (
        select(Trope.name, target.c.name)
        .join(target, target.c.id == Trope.alias_to)
        .where(Trope.status == REJECTED, target.c.status == APPROVED)
        .order_by(Trope.name)
    )
    return [(name, target_name) for name, target_name in session.execute(statement)]


def removed_trope_ids(session: Session) -> set[UUID]:
    """Tropes that are rejected with no alias: their links are kept, unread, so that re-approving the trope
    brings them back (`decide` accept). The fallback prune must not delete them (GH #377). An aliased trope
    has no links left (they moved to its target); an approved one, decided or not, is the prune's to prune."""
    statement = select(Trope.id).where(Trope.status == REJECTED, Trope.alias_to.is_(None))
    return set(session.execute(statement).scalars())


def owner_removed_names(session: Session) -> list[str]:
    """The names of tropes the owner removed without an alias (rejected, decided by the owner)."""
    statement = (
        select(Trope.name)
        .where(Trope.status == REJECTED, Trope.alias_to.is_(None), Trope.decided_by == OWNER)
        .order_by(Trope.name)
    )
    return list(session.execute(statement).scalars())


def catalog_genre_mood_names(session: Session) -> frozenset[str]:
    """Every genre and mood any work carries, lower case (they are stored cleaned)."""
    names: set[str] = set()
    for column in (Work.genres, Work.moods):
        names.update(session.execute(select(func.lower(func.unnest(column))).distinct()).scalars())
    return frozenset(n for n in names if n)


def cleanup_held_trope_ids(session: Session) -> set[UUID]:
    """Tropes the catalog clean-up tools (`trope_backfill`, `fallback_repair`) must not rename,
    merge or delete: any trope that is not approved (the discriminator, or the owner, owns its
    status), that the append-only decisions log references (a delete would violate its
    foreign key and lose the history), or that another trope aliases."""
    statement = (
        select(Trope.id)
        .where(Trope.status != APPROVED)
        .union(
            select(TropeDecision.trope_id),
            select(TropeDecision.alias_to).where(TropeDecision.alias_to.is_not(None)),
            select(Trope.alias_to).where(Trope.alias_to.is_not(None)),
        )
    )
    return set(session.execute(statement).scalars())


@dataclass(frozen=True)
class LinkedWork:
    """A work that links a trope: what the fallback screen and the name check read."""

    work_id: UUID
    genres: tuple[str, ...]
    moods: tuple[str, ...]
    authors: tuple[str, ...]


def linked_works(session: Session, trope_id: UUID, limit: int | None = None) -> list[LinkedWork]:
    """The works that link a trope, by work id (all of them unless ``limit``)."""
    statement = (
        select(Work.id, Work.genres, Work.moods)
        .join(WorkTrope, WorkTrope.work_id == Work.id)
        .where(WorkTrope.trope_id == trope_id)
        .order_by(Work.id)
    )
    if limit is not None:
        statement = statement.limit(limit)
    works = session.execute(statement).all()
    authors: dict[UUID, list[str]] = {}
    if works:
        rows = session.execute(
            select(WorkContributor.work_id, Author.name)
            .join(Author, Author.id == WorkContributor.author_id)
            .where(WorkContributor.work_id.in_([w.id for w in works]), WorkContributor.role == AUTHOR_ROLE)
            .order_by(Author.name)
        ).all()
        for work_id, name in rows:
            authors.setdefault(work_id, []).append(name)
    return [LinkedWork(w.id, tuple(w.genres or ()), tuple(w.moods or ()), tuple(authors.get(w.id, ()))) for w in works]


# --- decisions -----------------------------------------------------------------------------------------


def _clean_line(value: str | None, what: str, limit: int, *, required: bool = True) -> str | None:
    line = " ".join((value or "").split())
    if not line:
        if required:
            raise DecisionError(f"a {what} is required")
        return None
    if len(line) > limit:
        raise DecisionError(f"the {what} is longer than {limit} characters")
    return line


def _repoint_links(session: Session, source: UUID, target: UUID) -> tuple[int, int]:
    """Move every work link of ``source`` to ``target`` in one statement. A work that already
    links ``target`` keeps one link: the higher relevance, and the target's justification
    unless it has none (`trope_backfill._move_links`'s fold). Returns (moved, merged)."""
    statement = text(
        """
        WITH moved AS (
            DELETE FROM work_tropes WHERE trope_id = :source
            RETURNING work_id, relevance_score, justification
        )
        INSERT INTO work_tropes AS link (work_id, trope_id, relevance_score, justification)
        SELECT work_id, :target, relevance_score, justification FROM moved
        ON CONFLICT (work_id, trope_id) DO UPDATE
            SET relevance_score = GREATEST(link.relevance_score, EXCLUDED.relevance_score),
                justification = COALESCE(link.justification, EXCLUDED.justification)
        RETURNING (xmax = 0) AS inserted
        """
    )
    rows = session.execute(statement, {"source": source, "target": target}).scalars().all()
    moved = sum(1 for inserted in rows if inserted)
    return moved, len(rows) - moved


def _log(
    session: Session,
    row: TropeRow,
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
        insert(TropeDecision).values(
            trope_id=row.id,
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


def _alias_target(session: Session, row: TropeRow, alias_to: UUID | None) -> TropeRow:
    target = get_trope(session, alias_to) if alias_to is not None else None
    if target is None:
        raise DecisionError(f"alias target {alias_to} does not exist")
    if target.id == row.id:
        raise DecisionError(f"{row.name!r} cannot be an alias of itself")
    if target.status != APPROVED:
        raise DecisionError(f"alias target {target.name!r} is {target.status}, not approved")
    return target


def decide(
    session: Session,
    trope_id: UUID,
    decision: str,
    *,
    decided_by: str,
    reason: str,
    alias_to: UUID | None = None,
    definition: str | None = None,
    embedding: Sequence[float] | None = None,
    evidence: Mapping | None = None,
    now: datetime | None = None,
) -> DecisionResult:
    """Accept, alias or reject a trope, and log the decision.

    The discriminator decides ``proposed`` tropes only. The owner may also re-approve a
    ``rejected`` trope (``accept``), which undoes a removal: the links kept since are visible
    again (links an alias moved stay with the target).

    Args:
        session: An open session; the caller commits.
        trope_id: The trope.
        decision: ``accept``, ``alias`` or ``reject``.
        decided_by: ``discriminator`` or ``owner``.
        reason: One line.
        alias_to: An approved trope, for ``alias``.
        definition: One line, for ``accept``; becomes the description when the trope has none.
        embedding: The trope's name embedding, for an accept of a trope stored without one.
        evidence: For the discriminator: models, neighbours shown, search queries.
        now: Decision time; defaults to the database's clock read after the decision lock.

    Raises:
        DecisionError: The trope does not exist, is not in a status this decider may decide,
            an accept would leave an approved trope with no embedding, the alias target is
            not another approved trope, or a required line is missing. Nothing was written.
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
    definition = _clean_line(definition, "definition", DEFINITION_MAX, required=False)

    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_trope(session, trope_id)
    if row is None:
        raise DecisionError(f"no trope {trope_id}")
    allowed = {PROPOSED, REJECTED} if (decided_by == OWNER and decision == ACCEPT) else {PROPOSED}
    if row.status not in allowed:
        raise DecisionError(f"{row.name!r} is {row.status}; the {decided_by} cannot {decision} it")

    values: dict = {"decided_by": decided_by, "decided_at": now, "reason": reason}
    target: TropeRow | None = None
    if decision == ACCEPT:
        if not row.has_embedding and embedding is None:
            # Matching reads trope vectors: an approved trope without one is never found.
            raise DecisionError(f"{row.name!r} has no embedding; accept it with one")
        values.update(status=APPROVED, alias_to=None)
        if embedding is not None:
            values["embedding"] = list(embedding)
        if definition and not row.description:
            values["description"] = definition
    elif decision == ALIAS:
        target = _alias_target(session, row, alias_to)
        values.update(status=REJECTED, alias_to=target.id)
    else:
        values.update(status=REJECTED, alias_to=None)

    session.execute(update(Trope).where(Trope.id == row.id).values(**values))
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
        definition=definition if decision == ACCEPT else None,
        evidence=evidence,
    )
    session.flush()
    return DecisionResult(row.id, decision, values["status"], target.id if target else None, moved, merged)


def remove(
    session: Session,
    trope_id: UUID,
    *,
    reason: str,
    alias_to: UUID | None = None,
    now: datetime | None = None,
) -> DecisionResult:
    """The owner removes an approved trope (an existing one or an accepted one): status
    ``rejected``, decided by ``owner``, logged as ``remove``.

    Without an alias the links are kept and stop being read at once, so re-approving
    (`decide` ``accept`` by the owner) undoes it. With an alias the links move to the target,
    and every rejected trope that aliased this one now aliases the target (no chains).

    Raises:
        DecisionError: The trope does not exist, is not approved, or the alias target is not
            another approved trope. Nothing was written.
    """
    reason = _clean_line(reason, "reason", REASON_MAX)
    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_trope(session, trope_id)
    if row is None:
        raise DecisionError(f"no trope {trope_id}")
    if row.status != APPROVED:
        raise DecisionError(f"{row.name!r} is {row.status}; only an approved trope can be removed (use decide)")
    target = _alias_target(session, row, alias_to) if alias_to is not None else None
    session.execute(
        update(Trope)
        .where(Trope.id == row.id)
        .values(
            status=REJECTED, alias_to=target.id if target else None, decided_by=OWNER, decided_at=now, reason=reason
        )
    )
    moved = merged = flattened = 0
    if target is not None:
        moved, merged = _repoint_links(session, row.id, target.id)
        flattened = session.execute(update(Trope).where(Trope.alias_to == row.id).values(alias_to=target.id)).rowcount
    _log(session, row, REMOVE, decided_by=OWNER, reason=reason, now=now, alias_to=target.id if target else None)
    session.flush()
    return DecisionResult(row.id, REMOVE, REJECTED, target.id if target else None, moved, merged, flattened)


def record_deferred(
    session: Session,
    trope_id: UUID,
    *,
    reason: str,
    evidence: Mapping | None = None,
    now: datetime | None = None,
) -> bool:
    """Log that the discriminator tried a proposed trope and decided nothing; it stays
    ``proposed`` and invisible. False, logging nothing, when it is no longer proposed."""
    reason = _clean_line((reason or "")[:REASON_MAX], "reason", REASON_MAX)
    _decision_lock(session)
    now = now or decision_clock(session)
    row = get_trope(session, trope_id)
    if row is None or row.status != PROPOSED:
        return False
    _log(session, row, DEFERRED, decided_by=DISCRIMINATOR, reason=reason, now=now, evidence=evidence)
    session.flush()
    return True


def repoint_aliased_links(session: Session) -> tuple[int, int]:
    """Move links that still point at a rejected trope whose alias target is approved (a store
    that read the trope before the alias committed). Idempotent; logs nothing (the alias is
    already logged). Returns (moved, merged)."""
    _decision_lock(session)
    target = Trope.__table__.alias("alias_target")
    pairs = session.execute(
        select(Trope.id, Trope.alias_to)
        .join(target, target.c.id == Trope.alias_to)
        .where(Trope.status == REJECTED, target.c.status == APPROVED)
        .order_by(Trope.id)
    ).all()
    counts = link_counts(session, [source for source, _target in pairs])
    moved = merged = 0
    for source, alias in pairs:
        if counts[source]:
            pair_moved, pair_merged = _repoint_links(session, source, alias)
            moved, merged = moved + pair_moved, merged + pair_merged
    session.flush()
    return moved, merged


# --- the log and the digest record -------------------------------------------------------------------


def decisions_between(session: Session, start: datetime, end: datetime) -> list[DecisionLogEntry]:
    """Logged decisions with ``start <= decided_at < end``, oldest first, with the trope's
    names and how many works link the trope (or its alias target) now."""
    target = Trope.__table__.alias("alias_target")
    statement = (
        select(
            TropeDecision.id,
            TropeDecision.trope_id,
            Trope.name,
            TropeDecision.decision,
            TropeDecision.decided_by,
            TropeDecision.decided_at,
            TropeDecision.reason,
            TropeDecision.previous_status,
            target.c.name.label("alias_name"),
            TropeDecision.definition,
            TropeDecision.alias_to,
            TropeDecision.evidence,
        )
        .join(Trope, Trope.id == TropeDecision.trope_id)
        .outerjoin(target, target.c.id == TropeDecision.alias_to)
        .where(TropeDecision.decided_at >= start, TropeDecision.decided_at < end)
        .order_by(TropeDecision.decided_at, TropeDecision.id)
    )
    rows = session.execute(statement).all()
    links = link_counts(session, list({row.alias_to or row.trope_id for row in rows}))
    return [
        DecisionLogEntry(
            row.id,
            row.trope_id,
            row.name,
            row.decision,
            row.decided_by,
            row.decided_at,
            row.reason,
            row.previous_status,
            row.alias_name,
            row.definition,
            links[row.alias_to or row.trope_id],
            row.evidence,
        )
        for row in rows
    ]


def first_decision(session: Session) -> datetime | None:
    """When the decisions log begins; None while it is empty."""
    return session.execute(select(func.min(TropeDecision.decided_at))).scalar_one_or_none()


def latest_digest_end(session: Session) -> datetime | None:
    """Where the last trope digest that was sent stopped; None before the first."""
    return session.execute(select(func.max(TropeDigest.period_end))).scalar_one_or_none()


def record_digest(session: Session, start: datetime, end: datetime, decisions: int, now: datetime) -> None:
    """Record that a trope digest covering ``[start, end)`` was sent."""
    session.execute(insert(TropeDigest).values(period_start=start, period_end=end, sent_at=now, decisions=decisions))
    session.flush()
