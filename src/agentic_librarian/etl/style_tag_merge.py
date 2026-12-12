"""What the merge and dedup tools do with style tags (GH #72; ADR-078).

The style-tag tables reference `works`, `authors`, `narrators` and `editions` with no ON
DELETE action, so a tool that deletes one of those rows must first carry or drop the rows
that hang off it. The rule, for a loser merged into a survivor:

    the survivor keeps its own tags;
    if it has none, it takes the loser's, with the loser's scout record;
    otherwise the loser's tags and record are deleted;
    a blended author profile is derived, so it is deleted and recomputed, never moved.

This module plans those operations (read-only, so a dry run can list them by id) and
applies them through `style_vocab/service.py`, the only writer of those tables. Apply
re-decides each operation from the rows as they are at that moment and REFUSES when it
differs from the planned one: a tag set must not be moved or deleted that the reviewed
report did not say would be.

Each caller asks `has_style_tables` first. The older tools are written to run against a
database that has not had every migration; before `a7b8c9d0e1f2` there are no such tables
and nothing here may touch them. Before `b8c9d0e1f2a3` the tables exist without
`style_scout_records.prompt_versions`, which the model has: every statement here and in
the service functions it calls names its columns, and none may load the record entity
(test_style_prompt_versions_db.py runs the merge, delete and rollback at that revision).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import WorkContributor
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import DROP, MOVE, NOTHING, StyleHolding
from agentic_librarian.style_vocab.vocabulary import Entity

AUTHOR_ROLE = "Author"


class StyleMergeDriftError(ValueError):
    """The style rows changed between the plan and the apply. The caller's transaction
    must be rolled back; nothing may be half-merged."""


@dataclass(frozen=True)
class StyleMergeOp:
    """One planned operation on a loser's style rows.

    Attributes:
        entity: ``work``, ``author``, ``narrator`` or ``edition``.
        operation: ``move`` (to the survivor) or ``drop`` (deleted).
        loser_id: The row about to be deleted.
        survivor_id: The row that stays; None for a plain delete with no survivor.
        links: How many tag links the loser holds.
    """

    entity: str
    operation: str
    loser_id: UUID
    survivor_id: UUID | None
    links: int = 0

    @property
    def token(self) -> str:
        """An opaque plan token: the operation is part of it, so a move that became a
        drop between review and apply is a new token."""
        return f"{self.operation}_style_tags:{self.entity}:{(self.loser_id, self.survivor_id)}"

    def describe(self) -> str:
        if self.survivor_id is None:
            return f"drop style tags of {self.entity} {self.loser_id} ({self.links} tag link(s))"
        verb = "move to" if self.operation == MOVE else "drop; kept on"
        return f"style tags of {self.entity} {self.loser_id} ({self.links} tag link(s)): {verb} {self.survivor_id}"


def has_style_tables(session: Session) -> bool:
    """Whether the style-tag tables exist in the database this session talks to."""
    return sa_inspect(session.connection()).has_table("style_scout_records")


def plan_merges(session: Session, entity: Entity, survivor_id: UUID, loser_ids: Sequence[UUID]) -> list[StyleMergeOp]:
    """READ ONLY. What merging each loser into the survivor, in order, does with its style rows.

    Simulated in order: once the survivor has taken one loser's tags, a later loser's are
    dropped. Losers that hold no style rows are left out.
    """
    if not loser_ids or not has_style_tables(session):
        return []
    holdings = service.style_holdings(session, entity, [survivor_id, *loser_ids])
    survivor = holdings[survivor_id]
    ops: list[StyleMergeOp] = []
    for loser_id in loser_ids:
        loser = holdings[loser_id]
        operation = service.style_merge_operation(survivor, loser)
        if operation == NOTHING:
            continue
        ops.append(StyleMergeOp(entity.value, operation, loser_id, survivor_id, loser.links))
        if operation == MOVE:
            survivor = StyleHolding(loser.links, loser.record_outcome, survivor.profile_links)
    return ops


def plan_deletes(session: Session, entity: Entity, entity_ids: Sequence[UUID]) -> list[StyleMergeOp]:
    """READ ONLY. The style rows a plain delete of each entity (no survivor) would drop."""
    if not entity_ids or not has_style_tables(session):
        return []
    holdings = service.style_holdings(session, entity, entity_ids)
    return [
        StyleMergeOp(entity.value, DROP, entity_id, None, holdings[entity_id].links)
        for entity_id in entity_ids
        if not holdings[entity_id].empty
    ]


def apply_merges(
    session: Session,
    entity: Entity,
    survivor_id: UUID,
    loser_ids: Iterable[UUID],
    planned: Iterable[StyleMergeOp],
) -> dict[str, int]:
    """Merge each loser's style rows into the survivor's, exactly as planned.

    Args:
        session: An open session; the caller commits.
        entity: The kind of the rows.
        survivor_id: The row that stays.
        loser_ids: The rows about to be deleted, in the planned order.
        planned: The plan's operations (any entity; only this survivor's are compared).

    Returns:
        ``{"move": n, "drop": n}``.

    Raises:
        StyleMergeDriftError: What a loser's rows call for now is not what was planned.
    """
    counts = {MOVE: 0, DROP: 0}
    if not has_style_tables(session):
        return counts
    expected = {
        op.loser_id: op.operation for op in planned if op.entity == entity.value and op.survivor_id == survivor_id
    }
    for loser_id in loser_ids:
        result = service.merge_style_tags(session, entity, survivor_id, loser_id)
        if result.operation != expected.get(loser_id, NOTHING):
            raise StyleMergeDriftError(
                f"style tags of {entity.value} {loser_id} changed since the plan: planned "
                f"{expected.get(loser_id, NOTHING)!r}, now {result.operation!r}. Nothing may be applied; "
                "run a new dry run."
            )
        if result.operation in counts:
            counts[result.operation] += 1
    return counts


def apply_deletes(session: Session, entity: Entity, entity_ids: Iterable[UUID]) -> int:
    """Delete the style rows of entities that are about to be deleted with no survivor.

    Returns:
        How many of them held any.
    """
    if not has_style_tables(session):
        return 0
    dropped = 0
    for entity_id in entity_ids:
        if service.delete_style_tags(session, entity, entity_id).operation == DROP:
            dropped += 1
    return dropped


def authors_of_works(session: Session, work_ids: Sequence[UUID]) -> list[UUID]:
    """READ ONLY. Authors (role Author) of any of the works, in id order."""
    if not work_ids:
        return []
    rows = session.execute(
        select(WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(list(work_ids)), WorkContributor.role == AUTHOR_ROLE)
        .distinct()
    ).scalars()
    return sorted(rows, key=str)


def works_hold_tags(session: Session, work_ids: Sequence[UUID]) -> bool:
    """READ ONLY. Whether any of the works has a style tag (so its authors' blends depend on it)."""
    if not work_ids or not has_style_tables(session):
        return False
    return any(holding.links for holding in service.style_holdings(session, Entity.WORK, work_ids).values())


def recompute_author_profiles(session: Session, author_ids: Iterable[UUID]) -> int:
    """Recompute the blended profile of each author that still exists.

    Returns:
        How many were recomputed.
    """
    if not has_style_tables(session):
        return 0
    from agentic_librarian.db.models import Author

    count = 0
    for author_id in sorted(set(author_ids), key=str):
        if session.execute(select(Author.id).where(Author.id == author_id)).first() is None:
            continue
        service.recompute_author_profile(session, author_id)
        count += 1
    return count
