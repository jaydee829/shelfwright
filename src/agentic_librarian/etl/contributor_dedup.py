"""Dedup Author/Narrator rows that differ only by case/whitespace, folding all links onto one
survivor (Spec 2026-06-23). Session in, summary out; the CLI is scripts/clean_catalog.py. Sibling
of etl/tag_backfill.py for the contributor tables.

Style tags (GH #72): a loser's scouted style tags and scout record go to the survivor when
the survivor has none of its own, and are deleted otherwise; a loser author's blended
profile is deleted and the survivor's recomputed once it holds the loser's works. The rule
and the code are in etl/style_tag_merge.py; the dry run lists each operation by id. Nothing
style-related is touched in a database that has no style-tag tables yet."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Author, AuthorStyle, Narrator, NarratorStyle, WorkContributor, edition_narrators
from agentic_librarian.etl import style_tag_merge
from agentic_librarian.style_vocab.vocabulary import Entity


def norm_name(name: str | None) -> str:
    """Whitespace-collapsed, case-folded key. Two rows are 'the same' iff these match."""
    return " ".join((name or "").split()).casefold()


def _pick_survivor(rows: list):
    """Cleanest display name wins: no surrounding whitespace first, then any-uppercase over
    all-lowercase; deterministic id tiebreak (so it never depends on random UUID order)."""
    return sorted(
        rows,
        key=lambda r: (
            0 if r.name == r.name.strip() else 1,
            0 if any(c.isupper() for c in r.name) else 1,
            str(r.id),
        ),
    )[0]


def _dup_groups(rows: list) -> list[list]:
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        groups[norm_name(r.name)].append(r)
    return [g for g in groups.values() if len(g) > 1]


@dataclass
class ContributorChange:
    kind: str  # "author" | "narrator"
    survivor: str
    merged: list[str]  # loser display names folded into the survivor
    # GH #72: one line per loser that holds style tags or a scout record, saying whether
    # they move to the survivor or are dropped, by id.
    style_tags: list[str] = field(default_factory=list)


def _merge_authors(session: Session) -> list[ContributorChange]:
    changes: list[ContributorChange] = []
    for group in _dup_groups(session.query(Author).all()):
        survivor = _pick_survivor(group)
        survivor.name = survivor.name.strip()  # store a clean display name (no stray whitespace)
        losers = [a for a in group if a.id != survivor.id]
        for loser in losers:
            # work_contributors: re-point unless (work, survivor, role) already exists (true dup)
            for wc in session.query(WorkContributor).filter_by(author_id=loser.id).all():
                target = (
                    session.query(WorkContributor)
                    .filter_by(work_id=wc.work_id, author_id=survivor.id, role=wc.role)
                    .first()
                )
                if target is not None:
                    session.delete(wc)  # survivor already has this (work, role) — drop the true dup
                else:
                    wc.author_id = survivor.id  # re-point the PK in place
            # author_styles: re-point unless (survivor, style, attr) already exists
            for st in session.query(AuthorStyle).filter_by(author_id=loser.id).all():
                target = (
                    session.query(AuthorStyle)
                    .filter_by(author_id=survivor.id, style_id=st.style_id, attribute_type=st.attribute_type)
                    .first()
                )
                if target is not None:
                    session.delete(st)
                else:
                    st.author_id = survivor.id
            session.flush()  # land re-points before deleting the loser row (no dangling FK)
        planned = style_tag_merge.plan_merges(session, Entity.AUTHOR, survivor.id, [a.id for a in losers])
        style_tag_merge.apply_merges(session, Entity.AUTHOR, survivor.id, [a.id for a in losers], planned)
        for loser in losers:
            session.delete(loser)
        session.flush()
        # The survivor now holds every loser's works; its blended profile follows.
        style_tag_merge.recompute_author_profiles(session, [survivor.id])
        changes.append(
            ContributorChange("author", survivor.name, [a.name for a in losers], [op.describe() for op in planned])
        )
    return changes


def _merge_narrators(session: Session) -> list[ContributorChange]:
    changes: list[ContributorChange] = []
    for group in _dup_groups(session.query(Narrator).all()):
        survivor = _pick_survivor(group)
        survivor.name = survivor.name.strip()  # store a clean display name (no stray whitespace)
        losers = [n for n in group if n.id != survivor.id]
        for loser in losers:
            # edition_narrators is a Core association table -> operate via Core statements
            edition_ids = (
                session.execute(
                    select(edition_narrators.c.edition_id).where(edition_narrators.c.narrator_id == loser.id)
                )
                .scalars()
                .all()
            )
            for eid in edition_ids:
                exists = session.execute(
                    select(edition_narrators.c.edition_id).where(
                        edition_narrators.c.edition_id == eid,
                        edition_narrators.c.narrator_id == survivor.id,
                    )
                ).first()
                session.execute(
                    delete(edition_narrators).where(
                        edition_narrators.c.edition_id == eid,
                        edition_narrators.c.narrator_id == loser.id,
                    )
                )
                if not exists:
                    session.execute(edition_narrators.insert().values(edition_id=eid, narrator_id=survivor.id))
            for st in session.query(NarratorStyle).filter_by(narrator_id=loser.id).all():
                target = (
                    session.query(NarratorStyle)
                    .filter_by(narrator_id=survivor.id, style_id=st.style_id, attribute_type=st.attribute_type)
                    .first()
                )
                if target is not None:
                    session.delete(st)
                else:
                    st.narrator_id = survivor.id
            session.flush()
        planned = style_tag_merge.plan_merges(session, Entity.NARRATOR, survivor.id, [n.id for n in losers])
        style_tag_merge.apply_merges(session, Entity.NARRATOR, survivor.id, [n.id for n in losers], planned)
        for loser in losers:
            session.delete(loser)
        session.flush()
        changes.append(
            ContributorChange("narrator", survivor.name, [n.name for n in losers], [op.describe() for op in planned])
        )
    return changes


def plan_contributor_changes(session: Session) -> list[ContributorChange]:
    """Read-only preview of the merges apply would perform (authors + narrators)."""
    out: list[ContributorChange] = []
    for kind, rows in (("author", session.query(Author).all()), ("narrator", session.query(Narrator).all())):
        entity = Entity.AUTHOR if kind == "author" else Entity.NARRATOR
        for group in _dup_groups(rows):
            survivor = _pick_survivor(group)
            losers = [r for r in group if r.id != survivor.id]
            planned = style_tag_merge.plan_merges(session, entity, survivor.id, [r.id for r in losers])
            out.append(
                ContributorChange(kind, survivor.name, [r.name for r in losers], [op.describe() for op in planned])
            )
    return out


def apply_contributor_changes(session: Session) -> list[ContributorChange]:
    """Merge author then narrator dup-groups (narrators added in Task 3). Returns what was merged."""
    return _merge_authors(session) + _merge_narrators(session)


def contributor_inventory(session: Session) -> dict:
    """Read-only: the duplicate groups for authors and narrators."""
    return {
        "authors": [[r.name for r in g] for g in _dup_groups(session.query(Author).all())],
        "narrators": [[r.name for r in g] for g in _dup_groups(session.query(Narrator).all())],
    }
