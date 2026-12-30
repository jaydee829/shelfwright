"""Dedup planner + applier for Phase 6.3's THE USER GATE (Spec 2026-07-12): finds prod duplicate
rows that would violate the incoming unique constraints (migration 48e3762d6c0c) and merges them.
Session in, plan/summary out; the CLI is scripts/clean_catalog.py's --dedup-for-constraints mode.

Structural distinguishers only, per the #69 lesson (memory: verify-backfill-distinguisher) — a
backfill once nearly deleted real rows because it trusted a sometimes-populated column
(work_tropes.justification) as a class label. Every class here groups on real relationships
(FK link counts) or normalized values (lower(name), COALESCE(format, '')) — never on a column
that is only sometimes populated.

plan_dedup is read-only. apply_dedup takes the PLAN — not the session's current state — and
touches only the exact ids the plan named ("apply what was shown"). If a planned row vanished
between plan and apply (e.g. a concurrent write), it is skipped and counted under
"skipped_stale", never re-derived.

plan_id_set / plan_delta (Spec 2026-07-12 follow-up to #95): --apply is a SEPARATE invocation
from the reviewed dry-run and re-plans from scratch — new duplicates from live traffic in the
gap would otherwise be applied without operator review, defeating the gate. plan_id_set turns a
plan into a per-class id set; plan_delta cross-checks a fresh plan's id set against the ids the
operator actually reviewed (parsed back from the dry-run report) and returns what's new. See
scripts/clean_catalog.py's --apply flow for how a non-empty delta refuses.

Every token in that id set is TAGGED with its operation (`merge:` / `repoint:` / `delete:` /
`report:`, see plan_id_set's docstring) so an operation FLIP on the same underlying id between
the reviewed dry-run and the fresh apply-time plan (e.g. a concurrent write turns a reviewed
repoint into a delete) is visible as a new token, not hidden behind an unchanged bare id.

INVARIANT (found live against prod, GH #95): this module runs against the PRE-migration schema
— the gate precedes `alembic upgrade head` by design, so migration 48e3762d6c0c has NOT landed
yet when plan_dedup/apply_dedup run. Never entity-load Work here (`session.query(Work)` /
`session.get(Work, ...)`) — it must not reference post-migration columns (e.g.
deep_enriched_at), which don't exist on prod's works table at this point and raise
UndefinedColumn. The one Work reference in this module (_plan_duplicate_works) is already
column-explicit (`session.query(Work.id, Work.title, Author.name)`) — keep any future Work
query that shape. Author/Narrator/Edition/ReadingHistory/Suggestions entity loads are safe:
this migration adds no columns to those tables.

SAME INVARIANT, migration e5f6a7b8c9d0 (GH #160): that revision ADDS columns to `suggestions`
and creates `to_read`. Run against a database that has not had it yet, a plain
`session.query(Suggestions)` would select columns that do not exist. So in this module:
  - every Suggestions load carries `_SUGGESTION_PRE_STATE` (load_only of the columns that
    predate the revision) — never query or `session.get` Suggestions without it;
  - `to_read` is never entity-loaded (the ToRead model is not imported here): it is read and
    written through `_TO_READ`, the Core table, with explicit columns, and only after
    `_has_to_read` says the table exists.
test_works_merge_to_read.py downgrades to the pre-state schema and runs plan + apply to prove it.

SAME INVARIANT, migration a7b8c9d0e1f2 (GH #72): the style-tag tables reference works,
editions, authors and narrators with no ON DELETE action, so every delete in this module
first carries or drops the loser's tags (rule and code: etl/style_tag_merge.py; the only
writer is style_vocab/service.py). None of those tables is touched until
`style_tag_merge.has_style_tables` says they exist, so the module still runs against a
database from before that revision. The operations are planned by id, shown in the report
and tokenised like every other operation; apply refuses if one would differ.

SAME INVARIANT, migration e1f2a3b4c5d6 (GH #300): `work_series` references works with no ON
DELETE action, so the works merge moves or drops a losing work's series links before it deletes
the work, and never merges two works that sit at different positions of one series (rule and
code: etl/series_link_merge.py; the only writer is series/service.py).
Neither series table is touched until `series_link_merge.has_series_tables` says they exist,
they are read and written with explicit columns, and the series models are not imported here.
The operations are planned by id, shown in the report and tokenised like every other
operation; apply refuses if one would differ. test_series_pre_migration_db.py drops both
tables and runs plan + apply. The dedup gate (`plan_dedup`/`apply_dedup`) deletes author,
narrator and edition rows, never a work, so it has no series statement.

SAME INVARIANT, migration a3b4c5d6e7f8 (GH #334): it adds `reading_history.rating_skipped_at`.
The model maps that column deferred, so the ReadingHistory entity loads here do not select it;
never undefer it here, and never INSERT a ReadingHistory in this module. A read that is deleted
as a duplicate takes its skip with it, which costs at most one repeated question.
test_rating_skipped_pre_migration_db.py drops the column and runs plan + apply of both tools.

The retired legacy style tables (`styles`, `author_styles`, `narrator_styles`, `work_styles`;
ADR-087) are neither read nor written here. This code ships before migration 7178d520873c
archives them, and in that window their link tables still hold foreign keys into works,
authors and narrators. So every apply that deletes one of those rows first calls
`legacy_styles.refuse_if_referenced` with exactly the ids it is about to delete: a live legacy
row on one of them refuses the whole apply, before anything is written, instead of failing
on a foreign key halfway through. A report written by the code before the retirement still
carries legacy-style tokens; `legacy_style_tokens` (dedup gate) and `parse_works_merge_report`
(works merge) find them, so that report is refused rather than applied as a plan the operator
reviewed with different contents.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import Select, delete, func, select, update
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, load_only
from sqlalchemy.orm.attributes import set_committed_value

from agentic_librarian.db import legacy_styles
from agentic_librarian.db.models import (
    Author,
    Base,
    DetectedDuplicate,
    Edition,
    Narrator,
    ReadingHistory,
    Suggestions,
    Work,
    WorkContributor,
    WorkTrope,
    edition_narrators,
)
from agentic_librarian.enrichment import alternative_titles, two_phase
from agentic_librarian.enrichment.two_phase import _normalize
from agentic_librarian.etl import series_link_merge, style_tag_merge
from agentic_librarian.etl.series_backfill import _main_volume
from agentic_librarian.etl.series_link_merge import SeriesLinkOp
from agentic_librarian.etl.style_tag_merge import StyleMergeOp
from agentic_librarian.pitches.title_match import series_label_positions
from agentic_librarian.series.display import LinkRow, label_says_another_volume, read_links
from agentic_librarian.series.names import series_key
from agentic_librarian.series.service import LinkPlace, links_can_be_read
from agentic_librarian.series.stored_title import bare_title
from agentic_librarian.style_vocab.vocabulary import Entity

# See the module docstring: the only shape in which this module may load Suggestions.
_SUGGESTION_PRE_STATE = load_only(
    Suggestions.id,
    Suggestions.work_id,
    Suggestions.user_id,
    Suggestions.suggested_at,
    Suggestions.status,
)

# Core table, not the ORM model, so nothing here can entity-load a table that may not exist.
_TO_READ = Base.metadata.tables["to_read"]
_TO_READ_ACTIVE = ("saved", "reading")


def _has_to_read(session: Session) -> bool:
    """Whether `to_read` exists in the database this session talks to (it does not before
    migration e5f6a7b8c9d0). Asked of the session's own connection so the answer belongs to
    the transaction the plan and the apply run in."""
    return sa_inspect(session.connection()).has_table(_TO_READ.name)


# --------------------------------------------------------------------------------------------
# Plan dataclasses. Every entry carries the EXACT ids involved — apply_dedup never re-derives.
# --------------------------------------------------------------------------------------------


@dataclass
class ContributorMergeGroup:
    """One duplicate-name group for authors or narrators. repoint = (loser_id, [ids to
    re-point onto the survivor]); delete = (loser_id, [ids to delete outright — PK collisions
    with something the survivor already has])."""

    survivor_id: UUID
    survivor_name: str
    loser_ids: list[UUID]
    loser_names: list[str]
    # work_contributors (authors) / edition_narrators (narrators): (loser_id, pk_tuple) to repoint
    repoint_links: list[tuple[UUID, tuple]] = field(default_factory=list)
    delete_links: list[tuple[UUID, tuple]] = field(default_factory=list)
    # GH #72: what happens to each loser's style tags, scout record and blended profile.
    style_tag_ops: list[StyleMergeOp] = field(default_factory=list)


@dataclass
class EditionMergeGroup:
    survivor_id: UUID
    work_id: UUID
    fmt: str | None
    loser_ids: list[UUID]
    # reading_history ids to repoint onto survivor_id, and ids to delete (date-collision)
    repoint_reading_history: list[UUID] = field(default_factory=list)
    delete_reading_history: list[UUID] = field(default_factory=list)
    # edition_narrators: (loser_edition_id, narrator_id) to repoint / delete
    repoint_narrators: list[tuple[UUID, UUID]] = field(default_factory=list)
    delete_narrators: list[tuple[UUID, UUID]] = field(default_factory=list)
    # GH #72: what happens to each loser edition's style tags and scout record.
    style_tag_ops: list[StyleMergeOp] = field(default_factory=list)


@dataclass
class KeepDeleteGroup:
    """Exact-duplicate rows (reading_history, suggestions): keep one id, delete the rest."""

    survivor_id: UUID
    loser_ids: list[UUID]
    detail: str = ""


@dataclass
class WorkDupReport:
    """REPORT ONLY — never applied. Normalized title+author collisions for the operator to
    triage case by case (works carry no cross-table unique; see #95 decision 5)."""

    work_ids: list[UUID]
    titles: list[str]
    norm_key: str


@dataclass
class DedupPlan:
    duplicate_authors: list[ContributorMergeGroup] = field(default_factory=list)
    duplicate_narrators: list[ContributorMergeGroup] = field(default_factory=list)
    duplicate_editions: list[EditionMergeGroup] = field(default_factory=list)
    duplicate_reading_history: list[KeepDeleteGroup] = field(default_factory=list)
    duplicate_suggestions: list[KeepDeleteGroup] = field(default_factory=list)
    orphan_authors: list[UUID] = field(default_factory=list)
    # GH #72: style rows (a scouted profile, a scout record, a blended profile) that go
    # with an orphan author when it is deleted.
    orphan_author_style_ops: list[StyleMergeOp] = field(default_factory=list)
    duplicate_works_report_only: list[WorkDupReport] = field(default_factory=list)
    # Final-review Critical (GH #95 follow-up): groups DROPPED from the classes above because
    # they intersect another class's plan in a way that would compose into row loss if both
    # applied from the SAME pre-apply snapshot (see _defer_intersecting_groups's docstring).
    # Keyed by the class name the group was dropped FROM ("duplicate_editions" /
    # "duplicate_reading_history"); each entry is {"reason": str, ...group-identifying fields}.
    # EXPECTED on intersecting data, not an error — a subsequent dry-run/apply pass (the
    # runbook's existing loop) re-plans after the intersecting class has already applied, so the
    # intersection is gone and the deferred group applies cleanly on the next pass.
    deferred_intersections: dict[str, list[dict]] = field(default_factory=dict)

    def summary(self) -> dict[str, int]:
        return {
            "duplicate_authors": len(self.duplicate_authors),
            "duplicate_narrators": len(self.duplicate_narrators),
            "duplicate_editions": len(self.duplicate_editions),
            "duplicate_reading_history": len(self.duplicate_reading_history),
            "duplicate_suggestions": len(self.duplicate_suggestions),
            "orphan_authors": len(self.orphan_authors),
            "duplicate_works_report_only": len(self.duplicate_works_report_only),
        }


# --------------------------------------------------------------------------------------------
# Survivor selection
# --------------------------------------------------------------------------------------------


def _pick_survivor_by_links(rows: list, link_counts: dict) -> object:
    """Survivor = the row referenced by the MOST FK links; tie-break lowest str(id). This is a
    structural choice (link count), not a sometimes-populated column — documented per the
    class docstrings below. Author/Narrator have no created_at, so "oldest" is not available;
    "most-linked" approximates "the one everything already points at" and minimizes repoints."""
    return sorted(rows, key=lambda r: (-link_counts.get(r.id, 0), str(r.id)))[0]


# --------------------------------------------------------------------------------------------
# Class 1 & 2: duplicate_authors / duplicate_narrators
# --------------------------------------------------------------------------------------------


def _plan_authors(session: Session) -> list[ContributorMergeGroup]:
    # Minor 3 (final review): every group query is order_by'd on its pk so dry-run and an
    # apply-time re-plan against unchanged data classify IDENTICALLY (which collision link goes
    # to repoint vs delete depends on iteration order when two losers/links race for the same
    # key) — without this, a Postgres row order that happens to differ between two plans over the
    # same data can flip a classification and trip the apply-gate's drift-refuse spuriously.
    authors = session.query(Author).order_by(Author.id).all()
    groups: dict[str, list[Author]] = defaultdict(list)
    for a in authors:
        groups[a.name.lower()].append(a)

    link_counts = Counter(row.author_id for row in session.query(WorkContributor.author_id).all())

    out: list[ContributorMergeGroup] = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        survivor = _pick_survivor_by_links(rows, link_counts)
        losers = sorted((a for a in rows if a.id != survivor.id), key=lambda a: str(a.id))
        group = ContributorMergeGroup(
            survivor_id=survivor.id,
            survivor_name=survivor.name,
            loser_ids=[loser.id for loser in losers],
            loser_names=[loser.name for loser in losers],
        )
        survivor_wc_keys = {
            (wc.work_id, wc.role)
            for wc in session.query(WorkContributor)
            .filter_by(author_id=survivor.id)
            .order_by(WorkContributor.work_id, WorkContributor.role)
            .all()
        }
        for loser in losers:
            for wc in (
                session.query(WorkContributor)
                .filter_by(author_id=loser.id)
                .order_by(WorkContributor.work_id, WorkContributor.role)
                .all()
            ):
                key = (wc.work_id, wc.role)
                pk = (wc.work_id, wc.author_id, wc.role)
                if key in survivor_wc_keys:
                    group.delete_links.append((loser.id, pk))
                else:
                    group.repoint_links.append((loser.id, pk))
                    survivor_wc_keys.add(key)
        out.append(group)
    return out


def _plan_narrators(session: Session) -> list[ContributorMergeGroup]:
    # Minor 3 (final review): order_by + sorted losers — see _plan_authors's comment.
    narrators = session.query(Narrator).order_by(Narrator.id).all()
    groups: dict[str, list[Narrator]] = defaultdict(list)
    for n in narrators:
        groups[n.name.lower()].append(n)

    link_counts = Counter(row.narrator_id for row in session.execute(select(edition_narrators.c.narrator_id)).all())

    out: list[ContributorMergeGroup] = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        survivor = _pick_survivor_by_links(rows, link_counts)
        losers = sorted((n for n in rows if n.id != survivor.id), key=lambda n: str(n.id))
        group = ContributorMergeGroup(
            survivor_id=survivor.id,
            survivor_name=survivor.name,
            loser_ids=[loser.id for loser in losers],
            loser_names=[loser.name for loser in losers],
        )
        survivor_edition_ids = {
            row.edition_id
            for row in session.execute(
                select(edition_narrators.c.edition_id)
                .where(edition_narrators.c.narrator_id == survivor.id)
                .order_by(edition_narrators.c.edition_id)
            ).all()
        }
        for loser in losers:
            loser_edition_ids = [
                row.edition_id
                for row in session.execute(
                    select(edition_narrators.c.edition_id)
                    .where(edition_narrators.c.narrator_id == loser.id)
                    .order_by(edition_narrators.c.edition_id)
                ).all()
            ]
            for eid in loser_edition_ids:
                pk = (eid, loser.id)
                if eid in survivor_edition_ids:
                    group.delete_links.append((loser.id, pk))
                else:
                    group.repoint_links.append((loser.id, pk))
                    survivor_edition_ids.add(eid)
        out.append(group)
    return out


def _apply_contributor_group(session: Session, group: ContributorMergeGroup, *, kind: str) -> dict[str, int]:
    """kind: 'author' | 'narrator'. Applies exactly the ids in `group`; anything vanished since
    planning is skipped and counted under skipped_stale.

    No cascade hides behind `session.delete(loser)` any more: the only ORM cascade that could
    silently take an unplanned row with the loser was the legacy style relationship, now
    retired, and a live legacy row on a loser is refused for the whole apply up front
    (`apply_dedup`, `legacy_styles.refuse_if_referenced`). `skipped_unsafe` stays in the stats
    for the shape `apply_dedup` sums; it is always 0 here."""
    stats = {"merged": 0, "skipped_stale": 0, "skipped_unsafe": 0}
    survivor_id_present = session.get(Author if kind == "author" else Narrator, group.survivor_id) is not None
    if not survivor_id_present:
        stats["skipped_stale"] += 1
        return stats

    if kind == "author":
        for _loser_id, pk in group.repoint_links:
            work_id, author_id, role = pk
            wc = session.get(WorkContributor, {"work_id": work_id, "author_id": author_id, "role": role})
            if wc is None:
                stats["skipped_stale"] += 1
                continue
            wc.author_id = group.survivor_id
        for _loser_id, pk in group.delete_links:
            work_id, author_id, role = pk
            wc = session.get(WorkContributor, {"work_id": work_id, "author_id": author_id, "role": role})
            if wc is None:
                stats["skipped_stale"] += 1
                continue
            session.delete(wc)
        session.flush()
    else:
        for _loser_id, pk in group.repoint_links:
            edition_id, narrator_id = pk
            exists = session.execute(
                select(edition_narrators.c.edition_id).where(
                    edition_narrators.c.edition_id == edition_id,
                    edition_narrators.c.narrator_id == narrator_id,
                )
            ).first()
            if exists is None:
                stats["skipped_stale"] += 1
                continue
            session.execute(
                delete(edition_narrators).where(
                    edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
                )
            )
            session.execute(edition_narrators.insert().values(edition_id=edition_id, narrator_id=group.survivor_id))
        for _loser_id, pk in group.delete_links:
            edition_id, narrator_id = pk
            session.execute(
                delete(edition_narrators).where(
                    edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
                )
            )
        session.flush()

    model = Author if kind == "author" else Narrator
    for loser_id in group.loser_ids:
        row = session.get(model, loser_id)
        if row is None:
            stats["skipped_stale"] += 1
            continue
        # GH #72: the loser's style tags go to the survivor or are dropped, as planned, before
        # the row they hang off is deleted (no ON DELETE action on those foreign keys).
        style_tag_merge.apply_merges(
            session,
            Entity.AUTHOR if kind == "author" else Entity.NARRATOR,
            group.survivor_id,
            [loser_id],
            group.style_tag_ops,
        )
        session.delete(row)
    session.flush()
    if kind == "author":
        # The survivor now holds the losers' works: its blended profile is recomputed.
        style_tag_merge.recompute_author_profiles(session, [group.survivor_id])
    stats["merged"] = 1
    return stats


# --------------------------------------------------------------------------------------------
# Class 3: duplicate_editions
# --------------------------------------------------------------------------------------------


def _plan_editions(session: Session) -> list[EditionMergeGroup]:
    # Minor 3 (final review): order_by + sorted losers — see _plan_authors's comment. The
    # per-loser ReadingHistory ordering here is the SAME lever behind the edition x
    # reading_history intersection this plan defers (_defer_intersecting_groups): which row of
    # an exact-duplicate date-collision pair gets repoint vs delete depends on this order, so
    # dry-run and an apply-time re-plan must see the identical order every time.
    editions = session.query(Edition).order_by(Edition.id).all()
    groups: dict[tuple[UUID, str], list[Edition]] = defaultdict(list)
    for e in editions:
        groups[(e.work_id, e.format or "")].append(e)

    rh_counts = Counter(row.edition_id for row in session.query(ReadingHistory.edition_id).all())
    en_counts = Counter(row.edition_id for row in session.execute(select(edition_narrators.c.edition_id)).all())
    link_counts = Counter()
    for eid, n in rh_counts.items():
        link_counts[eid] += n
    for eid, n in en_counts.items():
        link_counts[eid] += n

    out: list[EditionMergeGroup] = []
    for (work_id, fmt), rows in groups.items():
        if len(rows) < 2:
            continue
        survivor = _pick_survivor_by_links(rows, link_counts)
        losers = sorted((e for e in rows if e.id != survivor.id), key=lambda e: str(e.id))
        group = EditionMergeGroup(
            survivor_id=survivor.id, work_id=work_id, fmt=fmt or None, loser_ids=[loser.id for loser in losers]
        )

        survivor_dates_by_user: dict[UUID, set] = defaultdict(set)
        for rh in session.query(ReadingHistory).filter_by(edition_id=survivor.id).order_by(ReadingHistory.id).all():
            survivor_dates_by_user[rh.user_id].add(rh.date_completed)

        survivor_narrator_ids = {
            row.narrator_id
            for row in session.execute(
                select(edition_narrators.c.narrator_id)
                .where(edition_narrators.c.edition_id == survivor.id)
                .order_by(edition_narrators.c.narrator_id)
            ).all()
        }

        for loser in losers:
            for rh in session.query(ReadingHistory).filter_by(edition_id=loser.id).order_by(ReadingHistory.id).all():
                if rh.date_completed in survivor_dates_by_user.get(rh.user_id, set()):
                    group.delete_reading_history.append(rh.id)
                else:
                    group.repoint_reading_history.append(rh.id)
                    survivor_dates_by_user[rh.user_id].add(rh.date_completed)
            for row in session.execute(
                select(edition_narrators.c.narrator_id)
                .where(edition_narrators.c.edition_id == loser.id)
                .order_by(edition_narrators.c.narrator_id)
            ).all():
                nid = row.narrator_id
                if nid in survivor_narrator_ids:
                    group.delete_narrators.append((loser.id, nid))
                else:
                    group.repoint_narrators.append((loser.id, nid))
                    survivor_narrator_ids.add(nid)
        out.append(group)
    return out


def _apply_edition_group(session: Session, group: EditionMergeGroup) -> dict[str, int]:
    stats = {"merged": 0, "skipped_stale": 0, "skipped_unsafe": 0}
    if session.get(Edition, group.survivor_id) is None:
        stats["skipped_stale"] += 1
        return stats

    for rh_id in group.repoint_reading_history:
        rh = session.get(ReadingHistory, rh_id)
        if rh is None:
            stats["skipped_stale"] += 1
            continue
        rh.edition_id = group.survivor_id
    for rh_id in group.delete_reading_history:
        rh = session.get(ReadingHistory, rh_id)
        if rh is None:
            stats["skipped_stale"] += 1
            continue
        session.delete(rh)
    session.flush()

    for edition_id, narrator_id in group.repoint_narrators:
        exists = session.execute(
            select(edition_narrators.c.edition_id).where(
                edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
            )
        ).first()
        if exists is None:
            stats["skipped_stale"] += 1
            continue
        session.execute(
            delete(edition_narrators).where(
                edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
            )
        )
        session.execute(edition_narrators.insert().values(edition_id=group.survivor_id, narrator_id=narrator_id))
    for edition_id, narrator_id in group.delete_narrators:
        session.execute(
            delete(edition_narrators).where(
                edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
            )
        )
    session.flush()

    for loser_id in group.loser_ids:
        e = session.get(Edition, loser_id)
        if e is None:
            stats["skipped_stale"] += 1
            continue
        # Belt-and-braces (final-review Critical): by this point every edition_narrators row this
        # GROUP's plan named for `loser_id` has already been repointed or deleted above. If any
        # row for `loser_id` still exists now, it is UNPLANNED for this group — deleting the
        # edition would cascade it away via Edition.narrators' `secondary=` relationship, exactly
        # the narrator x edition composition loss the plan-time defer (see
        # _defer_intersecting_groups) is meant to prevent. Mirrors the existing orphan-author
        # re-verify-at-apply-time pattern: refuse and count separately from skipped_stale, since
        # this isn't "the row vanished" — it's "an unaccounted-for row is still here."
        unplanned = session.execute(
            select(edition_narrators.c.narrator_id).where(edition_narrators.c.edition_id == loser_id)
        ).first()
        if unplanned is not None:
            stats["skipped_unsafe"] += 1
            continue
        style_tag_merge.apply_merges(session, Entity.EDITION, group.survivor_id, [loser_id], group.style_tag_ops)
        session.delete(e)
    session.flush()
    stats["merged"] = 1
    return stats


# --------------------------------------------------------------------------------------------
# Class 4: duplicate_reading_history (exact (user_id, edition_id, date_completed) groups)
# --------------------------------------------------------------------------------------------


def _plan_reading_history(session: Session) -> list[KeepDeleteGroup]:
    # Minor 3 (final review): order_by + sorted losers — see _plan_authors's comment. Survivor
    # selection here is already order-independent (min by str(id)); ordering keeps loser_ids
    # (and therefore the plan report / plan_id_set tokens) stable across re-plans too.
    rows = session.query(ReadingHistory).order_by(ReadingHistory.id).all()
    groups: dict[tuple, list[ReadingHistory]] = defaultdict(list)
    for rh in rows:
        groups[(rh.user_id, rh.edition_id, rh.date_completed)].append(rh)
    out: list[KeepDeleteGroup] = []
    for key, dup_rows in groups.items():
        if len(dup_rows) < 2:
            continue
        survivor = min(dup_rows, key=lambda r: str(r.id))
        losers = sorted((r for r in dup_rows if r.id != survivor.id), key=lambda r: str(r.id))
        out.append(KeepDeleteGroup(survivor_id=survivor.id, loser_ids=[loser.id for loser in losers], detail=str(key)))
    return out


# --------------------------------------------------------------------------------------------
# Class 5: duplicate_suggestions (per (user_id, work_id) WHERE status='Suggested')
# --------------------------------------------------------------------------------------------


def _plan_suggestions(session: Session) -> list[KeepDeleteGroup]:
    # Minor 3 (final review): order_by + sorted losers — see _plan_authors's comment. Survivor
    # selection here is already order-independent (min by (suggested_at, str(id))); ordering
    # keeps loser_ids stable across re-plans too.
    rows = (
        session.query(Suggestions)
        .options(_SUGGESTION_PRE_STATE)
        .filter_by(status="Suggested")
        .order_by(Suggestions.id)
        .all()
    )
    groups: dict[tuple[UUID, UUID], list[Suggestions]] = defaultdict(list)
    for s in rows:
        groups[(s.user_id, s.work_id)].append(s)
    out: list[KeepDeleteGroup] = []
    for key, dup_rows in groups.items():
        if len(dup_rows) < 2:
            continue
        survivor = min(dup_rows, key=lambda r: (r.suggested_at, str(r.id)))
        losers = sorted((s for s in dup_rows if s.id != survivor.id), key=lambda s: str(s.id))
        out.append(KeepDeleteGroup(survivor_id=survivor.id, loser_ids=[loser.id for loser in losers], detail=str(key)))
    return out


def _apply_keep_delete(session: Session, model, group: KeepDeleteGroup, *, options=()) -> dict[str, int]:
    stats = {"deleted": 0, "skipped_stale": 0}
    for loser_id in group.loser_ids:
        row = session.get(model, loser_id, options=list(options))
        if row is None:
            stats["skipped_stale"] += 1
            continue
        session.delete(row)
        stats["deleted"] += 1
    session.flush()
    return stats


# --------------------------------------------------------------------------------------------
# Class 6: orphan_authors (zero work_contributors)
# --------------------------------------------------------------------------------------------


def _plan_orphan_authors(session: Session) -> list[UUID]:
    """Computed against CURRENT state — NOT simulated against class-1 merges. An author
    orphaned BY this run's own author-merge is caught only on a re-plan/re-apply; this is
    deliberate (documented here and echoed in the CLI output), not an oversight: simulating
    ahead of a not-yet-applied plan would make apply's ids depend on apply's own outcome,
    breaking the "apply exactly what plan showed" discipline.

    An author with no work is an orphan whatever style rows it holds: its style tags go
    with it (`orphan_author_style_ops`), and a live legacy style row refuses the apply."""
    linked = {row.author_id for row in session.query(WorkContributor.author_id).all()}
    return [a.id for a in session.query(Author).all() if a.id not in linked]


def _apply_orphan_authors(session: Session, ids: list[UUID]) -> dict[str, int]:
    stats = {"deleted": 0, "skipped_stale": 0}
    for aid in ids:
        a = session.get(Author, aid)
        if a is None:
            stats["skipped_stale"] += 1
            continue
        # re-verify structurally at apply time too — never delete a row that gained a link
        # between plan and apply (still id-scoped to the plan; this is a safety re-check, not
        # a re-derivation of WHICH ids are orphans)
        if session.query(WorkContributor).filter_by(author_id=aid).first() is not None:
            stats["skipped_stale"] += 1
            continue
        # GH #72: an author with no book has no use for a scouted profile; drop it with the row.
        style_tag_merge.apply_deletes(session, Entity.AUTHOR, [aid])
        session.delete(a)
        stats["deleted"] += 1
    session.flush()
    return stats


# --------------------------------------------------------------------------------------------
# Class 7: duplicate_works_report_only (normalized title+author; NEVER applied)
# --------------------------------------------------------------------------------------------


def _plan_duplicate_works(session: Session) -> list[WorkDupReport]:
    rows = (
        session.query(Work.id, Work.title, Author.name)
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .join(Author, Author.id == WorkContributor.author_id)
        .filter(WorkContributor.role == "Author")
        .all()
    )
    groups: dict[str, list[tuple[UUID, str]]] = defaultdict(list)
    for work_id, title, author_name in rows:
        key = f"{_normalize(title)}|{_normalize(author_name)}"
        groups[key].append((work_id, title))
    out: list[WorkDupReport] = []
    for key, entries in groups.items():
        seen_ids = {wid for wid, _ in entries}
        if len(seen_ids) < 2:
            continue
        out.append(WorkDupReport(work_ids=[wid for wid, _ in entries], titles=[t for _, t in entries], norm_key=key))
    return out


# --------------------------------------------------------------------------------------------
# Works-merge detection (PR-2 part 1, Spec 2026-07-14: docs/superpowers/specs/
# 2026-07-14-works-merge-tool-design.md). PLANNING/DETECTION ONLY — plan_works_merge is
# read-only, same as plan_dedup; there is no apply_works_merge here (that is a follow-up task,
# H2, which builds the merge COMPOSITION on top of this module's plan output).
#
# Deliberately independent of DedupPlan / plan_dedup / apply_dedup / PLAN_ID_SET_CLASSES above:
# those exist for the #95 pre-constraint-migration gate (a narrower, already-shipped tool with
# its own pinned tests — duplicate_works_report_only/_plan_duplicate_works/WorkDupReport are
# untouched by this section). The works-merge tool is a separate, later-stage cleanup with its
# own detection classes, its own survivor-selection rule, and its own eventual apply gate; it
# lives in the SAME FILE (per the design spec: "extend etl/dedup_backfill.py... do NOT build a
# parallel tool") but does not thread through the constraint-gate's plan/apply machinery.
#
# Detection classes, evidence-strongest first — each produces UNORDERED work-pair groupings (a
# work id pair is a 2-tuple but is always compared/deduped as a frozenset so (A, B) and (B, A)
# collapse to the same pair). FOUR are applyable; SIX are report-only forever:
#   1. works_same_isbn        — APPLYABLE. Two works sharing a non-null editions.isbn_13 AND
#                                agreeing folded titles (fold(title_a) == fold(title_b)). A prod
#                                dry-run (2026-07-15) found isbn_13 pollution in this catalog:
#                                distinct books share an ISBN (chained 14 different novels into
#                                one bogus cluster) and a sequel can carry its predecessor's ISBN
#                                (Beware of Chicken 2 sharing book 1's ISBN) — "shared ISBN" alone
#                                is no longer strong enough evidence to apply on its own.
#   1b. works_same_isbn_title_mismatch — REPORT ONLY. The other half of an ISBN group: two works
#                                sharing an ISBN whose folded titles DISAGREE. Never promoted to
#                                applyable by this tool — operator triage only (a real typo pair
#                                like 'Exit Stategy'/'Exit Strategy' the operator can promote by
#                                hand, vs. the pollution/sequel shapes above that must never
#                                merge). Structurally separate field, same treatment as fuzzy.
#   2. works_same_identity    — APPLYABLE. fold(title) equal AND author-token overlap >= 1 full
#                                token, with the series guard blocking sequel titles from matching.
#   2b. works_lookup_rule     — APPLYABLE (GH #285). Two works that are one book under the
#                                catalog lookup's RULE: an Author credit on each with the same
#                                name under the lookup's author fold, and titles that are one
#                                title under its title rule (`two_phase.title_match`: equal under
#                                `fold_title`, or one, in full, is the other without its trailing
#                                series label: "Fourth Wing" / "Fourth Wing (The Empyrean, #1)").
#                                The rule is the lookup's own functions, not a copy. It is not
#                                the lookup's answers: the lookup takes a credit in any role and
#                                returns one best match; this class takes Author credits and
#                                every pair (`lookup_rule_pairs`). Only the two parts of the
#                                rule named in `APPLYABLE_LOOKUP_KINDS` are merged on. Each pair
#                                carries the part that matched and the titles and author
#                                spellings it matched on.
#   2c. works_lookup_rule_conflict — REPORT ONLY. The lookup's rule is not transitive: a bare
#                                "X" is one book with "X (S, #1)" and with "X (S, #2)", and the
#                                two volumes are different books. A group of works connected by
#                                lookup pairs in which some two works are NOT a pair is listed
#                                here whole (every work, every pair, and which two works are
#                                different books), whatever else joins its works, and its
#                                lookup pairs are not applyable edges.
#   2d. works_lookup_rule_other_label — REPORT ONLY. Pairs matched by a part of the lookup's
#                                rule that is not in `APPLYABLE_LOOKUP_KINDS`. Today that is the
#                                kind-of-book label: "X" beside "X: A Novel"
#                                (`two_phase.WITHOUT_KIND_LABEL`). The label can as well name
#                                another book ("X: Stories", "X: A Memoir"), so the pair is
#                                listed with the kind and the dropped text and never merged on
#                                the lookup's word. An operator's promotion of the pair merges
#                                it; so does other evidence that joins the two through a third
#                                work (the cluster then carries a NOTE naming the label). A
#                                part added to the rule later lands here too until this tool
#                                names it (PR #306 review).
#   2e. works_conflict_blocked — REPORT ONLY. A cluster the four applyable classes built that
#                                must not be merged (`_why_not_applyable`, decided on the
#                                cluster's works, never on which survives): it holds two works
#                                of a lookup conflict that are different books (two feed rows
#                                joining a bare title to both volumes); or two of its works
#                                carry different series labels of one title; or a feed row no
#                                operator promoted joins two works of one conflict; or such a
#                                row directly joins two works whose titles differ only by a
#                                label this tool does not merge on ("X" / "X: A Novel"). Listed
#                                with how it was joined and why it is not applied (PR #303 review).
#   3. works_detected_duplicates — APPLYABLE. Rows from the #141/#143 detected_duplicates feed,
#                                deduped as unordered pairs (the table's composite PK is
#                                (work_id_a, work_id_b), NOT order-normalized — both rows of one
#                                cluster can exist; see DetectedDuplicate's docstring in
#                                db/models.py).
#   3b. works_same_series_position — REPORT ONLY (GH #300, ADR-120). Two works that share an
#                                Author-credited author (the lookup's author fold), are linked to
#                                the same series row at the same main volume, and are apart in no
#                                series they share (`same_position_pairs`):
#                                one book under two titles ("Rivers of London" / "Midnight Riot"),
#                                or a wrong position at the source. A person tells which; the
#                                pairs that are right are merged through `--promote-pair`. Its
#                                pairs are never taken out of another class's list.
#   4. works_fuzzy_report_only — REPORT ONLY. Token-set similarity on folded titles above a
#                                threshold, minus pairs already caught by a stronger class above
#                                (now including works_same_isbn_title_mismatch — a differing-title
#                                ISBN pair should not ALSO show up as a fuzzy pair). REPORT ONLY
#                                FOREVER: never promoted to an applyable class by this tool (the
#                                design spec: "operator promotes pairs by hand if real").
#
# A cluster is filed ONCE, under the strongest applyable class that joined a pair of it
# (works_same_isbn > works_same_identity > works_lookup_rule > works_detected_duplicates; a feed
# row says a pair was promoted or redirected, not why the two are one book, so a cluster with a
# stated rule is filed under the rule). Applyable pairs are unioned into transitive clusters
# (A~B, B~C -> one {A, B, C} cluster) via ONE union-find over just those four classes.
# `WorksMergeCluster.reasons` has one line per pair AND class that found it, and
# `evidence_classes` every class involved: a cluster joined by more than one is printed as
# MIXED EVIDENCE (PR #303 review: a lookup pair that was also a feed row looked like a pure
# lookup cluster).
#
# RESIDUALS, for the reader of the report to judge; nothing here decides them:
# - Classes chain through that one union-find. A lookup pair {A, B} and a feed row {B, C} are
#   one cluster {A, B, C} although A and C match under no rule. It is blocked only when A and C
#   are two different books of a lookup conflict; otherwise the MIXED EVIDENCE mark and the
#   per-pair reasons are what shows it.
# - Two different authors whose names fold alike ("Ali Smith" / "A. Li Smith") and two titles
#   that fold alike ("The Stand" / "Stand", "C++ Primer" / "C Primer") are lookup pairs.
# - Two works alone, "X" and "X (S, #2)", are an applyable pair when "X" has no series link:
#   nothing knows whether the bare copy is volume two or volume one. (With volume one also stored
#   it is a conflict; linked to S at another place, the pair is blocked.)
# - The dry run and the apply must be run from the same version of this code. The token
#   block's marker is versioned for that (`PLAN_TOKENS_START`): either mismatch refuses.
# - A deep pass in flight on a survivor that takes a title comes back with the bare one, and
#   persist then finds the work by the lookup's rule (`persist._find_work`). One in flight on a
#   LOSER with another title creates that work again: the runbook applies with the enrichment
#   queue idle and runs the dry run again afterwards.
#
# CONTRACT REVERSAL (2026-07-15, the same prod dry-run): the report-only classes
# works_same_isbn_title_mismatch, works_fuzzy_report_only and (since GH #300)
# works_same_series_position are NEVER part of that union-find —
# each clusters in its OWN INDEPENDENT union-find, entirely separate from the applyable one and
# from each other. The old contract ("a fuzzy-only edge pulled into a same_isbn cluster is
# reported under same_isbn") is REVERSED: a report-only edge can never grow, shrink, or relabel
# an applyable cluster — it is structurally incapable of adding a work to an applyable merge, not
# just excluded by convention. (Previously, ONE union-find ran over every class's pairs together,
# so a single report-only edge touching an applyable cluster silently added its other endpoint to
# that applyable merge — the exact amplification the prod dry-run caught.) A pair of THOSE THREE
# classes whose both endpoints already sit together in one applyable cluster is dropped entirely
# (nothing left to triage, it's merging anyway); a pair spanning two different applyable
# clusters, or reaching a work outside any applyable cluster, is kept for operator-facing
# display. The lookup's report-only classes are never dropped that way (PR #303 review).
# --------------------------------------------------------------------------------------------

_SERIES_TOKEN_WORDS = {"book", "volume", "vol", "part", "no"}


def _fold(title: str) -> str:
    """fold() per the works-merge design spec: the existing _normalize (lowercase, strip,
    collapse whitespace) PLUS punctuation folding so title variants that differ only by
    punctuation choice compare equal — catches the real 'We Are Legion (We Are Bob)' vs
    'We are Legion; We are Bob' pair. Punctuation class matches the spec exactly:
    [;:()\\[\\]&.,!?'"-] -> space, then whitespace collapse (re-run through _normalize so a
    punctuation char abutting a word doesn't leave a double space)."""
    folded = re.sub(r"""[;:()\[\]&.,!?'"-]""", " ", title or "")
    return _normalize(folded)


def _roman_numeral_token(token: str) -> bool:
    """True if `token` is a (non-empty) run of valid roman-numeral letters. Deliberately loose
    (does not validate strict subtractive-notation ordering, e.g. accepts 'IIII') — this is a
    series-guard heuristic over real-world sequel titles, not a roman-numeral parser; the cost
    of a false positive (blocking a legitimate non-sequel match) is low and no observed catalog
    title needs the stricter form."""
    return bool(token) and all(ch in "ivxlcdm" for ch in token)


def _strip_trailing_volume_token(folded_title: str) -> tuple[str, bool]:
    """Given an already-`_fold`ed title, strip a trailing volume/sequel token if present:
    a bare number ('2'), a roman numeral ('ii'), a '#' + number (folded to '# 2' since '#' is
    not in the punctuation-fold set... but '#' IS punctuation-like; see note below), or a
    series word ('book'/'volume'/'vol'/'part'/'no') immediately followed by a number. Returns
    (title_with_token_removed, True) if a token was found, else (folded_title, False).

    Note: '#' is not in the fold-punctuation set (spec's list is `[;:()\\[\\]&.,!?'"-]`), so
    '#2' survives folding as a single token '#2' — handled directly below alongside the
    bare-number and roman-numeral cases."""
    tokens = folded_title.split(" ")
    if not tokens or tokens[-1] == "":
        return folded_title, False

    last = tokens[-1]
    # Series-word + number ('... book 2', '... volume ii') checked BEFORE the bare
    # number/roman-numeral case below, so 'beware of chicken volume 2' strips BOTH trailing
    # tokens ('volume' and '2') down to 'beware of chicken', not just the trailing '2' down to
    # the wrong 'beware of chicken volume'.
    if len(tokens) >= 2 and tokens[-2] in _SERIES_TOKEN_WORDS and (last.isdigit() or _roman_numeral_token(last)):
        return " ".join(tokens[:-2]).strip(), True
    if last.isdigit() or _roman_numeral_token(last):
        return " ".join(tokens[:-1]).strip(), True
    if last.startswith("#") and last[1:].isdigit():
        return " ".join(tokens[:-1]).strip(), True
    return folded_title, False


def _series_guard_blocks(title_a: str, title_b: str) -> bool:
    """True if `title_a`/`title_b` are different entries of one series — i.e. they differ
    ONLY by trailing volume/sequel tokens. Two shapes (Gemini review, PR #144):
      base vs volume:   'Beware of Chicken' vs 'Beware of Chicken 2' -> blocked;
      volume vs volume: 'Beware of Chicken 2' vs 'Beware of Chicken 3' -> blocked
                        (both carry volume tokens and share the stripped base).
    NOT blocked: identical folds ('Beware of Chicken 2' vs itself — a true same-volume
    duplicate must stay mergeable), and titles with no trailing volume token on either side
    ('We Are Legion (We Are Bob)' vs 'We are Legion; We are Bob' — the punctuation-fold
    case fold() already handles). Symmetric in its two arguments by construction."""
    fa, fb = _fold(title_a), _fold(title_b)
    if fa == fb:
        return False
    stripped_a, had_a = _strip_trailing_volume_token(fa)
    stripped_b, had_b = _strip_trailing_volume_token(fb)
    if had_a and stripped_a == fb:
        return True
    if had_b and stripped_b == fa:
        return True
    return bool(had_a and had_b and stripped_a == stripped_b)


def fuzzy_similarity(title_a: str, title_b: str) -> float:
    """Token-set (Jaccard) similarity on folded titles: |intersection| / |union| of each
    title's fold()ed word set. Dependency-free (no rapidfuzz in this project) — the spec calls
    for "trigram or token-set ratio"; token-set is chosen since it needs no new dependency and
    is order-insensitive, which suits title variants that reorder words."""
    tokens_a = set(_fold(title_a).split())
    tokens_b = set(_fold(title_b).split())
    if not tokens_a or not tokens_b:
        return 0.0
    return len(tokens_a & tokens_b) / len(tokens_a | tokens_b)


FUZZY_SIMILARITY_THRESHOLD = 0.5


@dataclass
class WorkStats:
    """Per-work data survivor selection needs, gathered once per plan_works_merge run and
    passed around as a plain dict[UUID, WorkStats] so the pure clustering/survivor core
    (plan_works_merge_clusters, pick_survivor) never touches a Session."""

    work_id: UUID
    title: str
    justified_trope_links: int
    deep_enriched_at: datetime | None
    edition_count: int
    # Shown in the report so a duplicate can be told from another book of the same title
    # (PR #303 review); not used to pick the survivor.
    original_publication_year: int | None = None
    editions: list[str] = field(default_factory=list)  # "<format> isbn=<isbn>" per edition
    # GH #300: the series the work is linked to, {series id: (name, place)}; empty before the
    # series tables exist. Shown in the report, and what blocks a cluster whose works sit at
    # different positions of one series (`_why_not_applyable`). Not used to pick the survivor.
    series: dict[UUID, tuple[str, LinkPlace]] = field(default_factory=dict)
    # Every folded name of those series, its key first and the old names after (`series.match_key`, `alias_keys`):
    # a label names a series by any of them (ADR-129). Empty before the series tables exist.
    series_keys: dict[UUID, tuple[str, ...]] = field(default_factory=dict)


def pick_survivor(candidates: list[WorkStats]) -> WorkStats:
    """Deterministic survivor selection (spec order): most justified trope links -> newest
    deep_enriched_at (NULLs sort LAST, i.e. a work that was never deep-enriched never wins this
    tiebreak over one that was) -> most editions -> lowest UUID string (final determinism).
    Pure function over WorkStats; no DB access."""

    def sort_key(w: WorkStats):
        # NULLs-last on a DESCENDING sort: pair (has_timestamp, timestamp) both negated-ish via
        # a tuple that puts "no timestamp" after "has timestamp" once the whole key is sorted
        # ascending on its negation — simplest correct form: sort ascending on
        # (-trope_links, null_last_date_key, -edition_count, str(id)).
        # NULLs sort after any real timestamp.
        date_key = (1, None) if w.deep_enriched_at is None else (0, -w.deep_enriched_at.timestamp())
        return (-w.justified_trope_links, date_key, -w.edition_count, str(w.work_id))

    return sorted(candidates, key=sort_key)[0]


@dataclass
class WorksMergeCluster:
    """One merge unit: every work id folded into this cluster (transitively, via unioned pairs
    across however many class edges connected them), the survivor plan_works_merge picked for
    it, and the per-work stats used for that selection (so the report/CLI can show its work)."""

    class_name: str  # one of _APPLYABLE_CLASS_ORDER (applyable) / _REPORT_ONLY_CLASSES (report only)
    work_ids: list[UUID]
    titles: list[str]
    survivor_id: UUID
    stats_by_work: dict[UUID, WorkStats] = field(default_factory=dict)
    # Why each pair of this cluster was joined: one "<id> + <id>: <class> (<detail>)" line per
    # pair AND class that found it, sorted. Empty for the classes whose section title is the
    # whole reason (ISBN title mismatch, fuzzy). Shown in the plan and the report; not part of
    # the apply gate's tokens.
    reasons: list[str] = field(default_factory=list)
    # Every applyable class that joined a pair of this cluster, strongest first. More than one
    # is mixed evidence, and the plan says so.
    evidence_classes: list[str] = field(default_factory=list)
    # Why the cluster is not applied (works_lookup_rule_conflict, works_conflict_blocked).
    conflicts: list[str] = field(default_factory=list)
    # What the reader should check. Display only.
    notes: list[str] = field(default_factory=list)
    # How each lookup pair among this cluster's works matched (`two_phase.title_match`).
    title_matches: dict[frozenset, two_phase.TitleMatch] = field(default_factory=dict)


@dataclass
class WorksMergeClusters:
    """The detection classes' output, evidence-strongest first. Only same_isbn / same_identity /
    lookup_rule / detected_duplicates are ever eligible for the apply step
    (`applyable_works_merge_clusters`). The report-only classes are STRUCTURALLY separate
    fields, so apply_works_merge cannot reach them by construction, not just by convention:
    same_isbn_title_mismatch, same_series_position and fuzzy_report_only are clustered in their
    OWN independent union-finds and can never grow an applyable cluster; lookup_rule_conflict and
    lookup_rule_other_label are built from the lookup's own pairs; conflict_blocked holds the
    clusters the applyable classes built that must not be merged."""

    same_isbn: list[WorksMergeCluster] = field(default_factory=list)
    same_identity: list[WorksMergeCluster] = field(default_factory=list)
    # GH #285: one book under the catalog lookup's rule (see `lookup_rule_pairs`).
    lookup_rule: list[WorksMergeCluster] = field(default_factory=list)
    # REPORT ONLY: each lookup group that holds two works that are not a pair, whole.
    lookup_rule_conflict: list[WorksMergeCluster] = field(default_factory=list)
    # REPORT ONLY: pairs matched by a part of the lookup's rule this tool does not merge on.
    lookup_rule_other_label: list[WorksMergeCluster] = field(default_factory=list)
    # REPORT ONLY: clusters of the applyable classes that hold two different books by the
    # lookup's rule, or whose survivor could take two different series labels, or that a feed
    # row no operator promoted joins where only an operator can judge (`_why_not_applyable`).
    conflict_blocked: list[WorksMergeCluster] = field(default_factory=list)
    detected_duplicates: list[WorksMergeCluster] = field(default_factory=list)
    # REPORT ONLY (2026-07-15 hardening): an ISBN group whose members' folded titles disagree —
    # shared-ISBN pollution or a sequel carrying its predecessor's ISBN, never applyable.
    same_isbn_title_mismatch: list[WorksMergeCluster] = field(default_factory=list)
    # REPORT ONLY (GH #300): works of one author at the same main volume of one series.
    same_series_position: list[WorksMergeCluster] = field(default_factory=list)
    fuzzy_report_only: list[WorksMergeCluster] = field(default_factory=list)
    # Self-referential detected_duplicates feed rows (work_id_a == work_id_b) skipped at
    # ingestion — see _dedupe_detected_duplicate_rows. Surfaced here (not just logged) so a bad
    # feed row is visible to the operator reading the plan/report, never silent.
    ignored_self_detections: int = 0

    def summary(self) -> dict[str, int]:
        return {
            "works_same_isbn": len(self.same_isbn),
            "works_same_isbn_title_mismatch": len(self.same_isbn_title_mismatch),
            "works_same_identity": len(self.same_identity),
            "works_lookup_rule": len(self.lookup_rule),
            "works_lookup_rule_conflict": len(self.lookup_rule_conflict),
            "works_lookup_rule_other_label": len(self.lookup_rule_other_label),
            "works_conflict_blocked": len(self.conflict_blocked),
            "works_detected_duplicates": len(self.detected_duplicates),
            "works_same_series_position": len(self.same_series_position),
            "works_fuzzy_report_only": len(self.fuzzy_report_only),
            "ignored_self_detections": self.ignored_self_detections,
        }


# Applyable class strength order, strongest first — index is used as the precedence rank (lower
# wins) among the FOUR classes eligible for a future apply step. Report-only classes are never
# ranked here (see _REPORT_ONLY_CLASSES) — each clusters independently, never joining this order.
_APPLYABLE_CLASS_ORDER = (
    "works_same_isbn",
    "works_same_identity",
    "works_lookup_rule",
    "works_detected_duplicates",
)

# Report-only classes, each clustered in its own independent union-find (see
# plan_works_merge_clusters) — never ranked against each other or against _APPLYABLE_CLASS_ORDER.
_REPORT_ONLY_CLASSES = (
    "works_same_isbn_title_mismatch",
    "works_lookup_rule_conflict",
    "works_lookup_rule_other_label",
    "works_conflict_blocked",
    "works_same_series_position",
    "works_fuzzy_report_only",
)

# Display ordering only (e.g. a future report iterating "every class in evidence-strength order")
# — NOT used for precedence ranking; see _APPLYABLE_CLASS_ORDER for that.
_WORKS_MERGE_CLASS_ORDER = _APPLYABLE_CLASS_ORDER + _REPORT_ONLY_CLASSES


class _UnionFind:
    """Minimal union-find (path compression, no union-by-rank — cluster sizes here are tiny)
    over arbitrary hashable ids, used to collapse transitive pairs (A~B, B~C) into one cluster
    without pulling in a dependency."""

    def __init__(self):
        self._parent: dict[UUID, UUID] = {}

    def find(self, x: UUID) -> UUID:
        self._parent.setdefault(x, x)
        while self._parent[x] != x:
            self._parent[x] = self._parent[self._parent[x]]
            x = self._parent[x]
        return x

    def union(self, a: UUID, b: UUID) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[ra] = rb


def _build_cluster(
    class_name: str,
    members: set[UUID],
    stats_by_work: dict[UUID, WorkStats],
    reasons: Iterable[str] = (),
) -> WorksMergeCluster:
    ordered = sorted(members, key=str)
    candidates = [stats_by_work[wid] for wid in ordered]
    survivor = pick_survivor(candidates)
    return WorksMergeCluster(
        class_name=class_name,
        work_ids=ordered,
        titles=[stats_by_work[wid].title for wid in ordered],
        survivor_id=survivor.work_id,
        stats_by_work={wid: stats_by_work[wid] for wid in ordered},
        reasons=sorted(reasons),
    )


def _pair_reason(pair: frozenset, class_name: str, details: Mapping[str, Mapping[frozenset, str]]) -> str:
    """One line saying why a pair was joined: its class and, where the class records one, the
    detail (the part of the lookup's rule that matched; a feed row's source and titles)."""
    a, b = sorted(pair, key=str)
    detail = details.get(class_name, {}).get(pair)
    return f"{a} + {b}: {class_name}" + (f" ({detail})" if detail else "")


def _different_books_line(a: UUID, b: UUID, stats_by_work: Mapping[UUID, WorkStats]) -> str:
    return (
        f"{a} and {b} are two different books by the lookup's rule: "
        f"{stats_by_work[a].title!r} / {stats_by_work[b].title!r}"
    )


def _loser_ids(cluster: WorksMergeCluster) -> list[UUID]:
    return [work_id for work_id in cluster.work_ids if work_id != cluster.survivor_id]


def _label_taken_from(cluster: WorksMergeCluster, loser_id: UUID) -> str | None:
    """The series label the survivor takes from `loser_id`, or None.

    Only when the two are themselves a pair by the lookup's rule, of the kind "one is the other
    without its series label", with the survivor the bare side (PR #303 review, final round: a
    title-only test gave Ali Smith's "Hollow Tide" the series title of Zadie Smith's, reached
    through a works_same_identity edge). The label is the text the match dropped, up to its
    closing bracket."""
    match = cluster.title_matches.get(frozenset((cluster.survivor_id, loser_id)))
    titles = dict(zip(cluster.work_ids, cluster.titles, strict=True))
    if match is None or match.kind != two_phase.WITHOUT_SERIES_LABEL or match.whole != titles[cluster.survivor_id]:
        return None
    dropped = match.dropped or ""
    return dropped[: dropped.rindex(")") + 1] if ")" in dropped else None


def survivor_title_plan(cluster: WorksMergeCluster, links: Sequence[LinkRow] = ()) -> tuple[str, str | None]:
    """The survivor's title as it is, and the title it takes in the merge (None: it keeps its own).

    The survivor is picked by enrichment, never by title. When its title has no series label
    and a loser is its labelled copy (`_label_taken_from`), the survivor takes that label, UNLESS the
    series links it has after the merge carry all that the label says (ADR-129): a stored title does
    not repeat them, and the links keep the survivor apart from another volume (reason 5 of
    `_why_not_applyable`). Where they do not, the label is the only record of the series, and without
    it the next plan pairs the bare survivor with ANOTHER volume (PR #303 review).

    Args:
        cluster: An applyable cluster.
        links: The survivor's series links as the merge leaves them (`_links_after_merge`).

    The new title is the survivor's OWN title with the label appended, not the loser's string:
    "The Stand" beside "Stand (Castle Rock, #1)" becomes "The Stand (Castle Rock, #1)", and an
    accent or a symbol the loser's spelling lacks is kept.

    Two losers with different labels never get here: such a cluster is not applyable
    (`_why_not_applyable`).
    """
    titles = dict(zip(cluster.work_ids, cluster.titles, strict=True))
    current = titles[cluster.survivor_id]
    if two_phase._title_keys(current).unlabelled is not None:
        return current, None
    taken: dict[str, str] = {}
    for loser_id in _loser_ids(cluster):
        label = _label_taken_from(cluster, loser_id)
        if label is not None:
            new_title = f"{current.rstrip()} {label}"
            if bare_title(new_title, links) is not None:
                continue
            taken.setdefault(two_phase._title_keys(new_title).full, new_title)
    return current, next(iter(taken.values())) if len(taken) == 1 else None


def _links_after_merge(
    session: Session, survivor_id: UUID, loser_ids: Sequence[UUID], operations: Iterable[SeriesLinkOp]
) -> list[LinkRow]:
    """READ ONLY. The survivor's series links as the merge's own operations leave them. A drop can keep a link
    that has no place over one that has it, so what the losers were linked to is not enough. None on a
    schema from before the owner's rulings, which this tool must run on: the survivor then takes the label."""
    if not links_can_be_read(session):
        return []
    rows = {
        work_id: {link.series_id: link for link in links}
        for work_id, links in read_links(session, [survivor_id, *loser_ids]).items()
    }
    held = dict(rows[survivor_id])
    for op in operations:
        # A link to a series ruled "not a series" is moved like any other and is no link of a title's.
        if op.operation in (series_link_merge.MOVE, series_link_merge.REPLACE) and op.series_id in rows[op.loser_id]:
            held[op.series_id] = rows[op.loser_id][op.series_id]
    return list(held.values())


def _label_names_another_volume(labelled: WorkStats, bare: WorkStats) -> bool:
    """Whether the label of one work's title places it elsewhere in a series the other work is linked to and the
    first is not. (A series both are linked to is decided by the two links, `series_link_merge.position_conflicts`.)
    Series are compared by name, without their other names."""
    if two_phase._title_keys(bare.title).unlabelled is not None:
        return False
    links = [
        LinkRow(
            bare.work_id,
            series_id,
            name,
            match_key=bare.series_keys.get(series_id, (series_key(name),))[0],
            alias_keys=bare.series_keys.get(series_id, ())[1:],
            main_books=None,
            position=place.position,
            position_end=place.position_end,
            is_compilation=place.is_compilation,
        )
        for series_id, (name, place) in bare.series.items()
        if series_id not in labelled.series
    ]
    return label_says_another_volume(labelled.title, links)


def _why_not_applyable(
    cluster: WorksMergeCluster,
    *,
    different_books: set[frozenset],
    conflict_groups: list[set[UUID]],
    feed_pairs: Iterable[frozenset],
    feed_sources: Mapping[frozenset, Iterable[str]],
    stats_by_work: Mapping[UUID, WorkStats],
) -> list[str]:
    """Why a cluster the applyable classes built is not applied, one line per reason; empty
    when it is applyable. Decided on the cluster's works, never on which of them survives
    (PR #303 review, final round: decided from the survivor's title, the same three works
    were blocked or merged depending on which copy was best enriched).

    1. Two of its works are different books of a lookup conflict.
    2. Two of its works carry different series labels of one title (their titles without the
       label fold alike, their whole titles do not): two volumes, or one book under two label
       spellings. Only the operator can say which, so the one exemption is a cluster of
       exactly two works that is itself an operator-promoted pair.
    3. Two of its works stand in one lookup conflict and are joined by a feed row that no
       operator promoted. A redirect row is written when persist's exact title-and-author
       match lands on another row: it says nothing about which volume a bare copy is, and
       inside a conflict it can only be stale. `"operator" in sources` is an allow-list: a
       source added to the feed later does not resolve conflicts either.
    4. A feed row that no operator promoted DIRECTLY joins two works whose titles are one title
       only by a part of the rule this tool does not merge on (`APPLYABLE_LOOKUP_KINDS`; today the
       kind-of-book label, "X" beside "X: A Novel"). The redirect row was written for two
       works with the same title string (reason 3), and no code gives a title a kind label,
       so one of the two was edited since: the row is stale, the label can name another book
       ("X: Stories"), and no person has judged it. Decided on the two titles alone, whoever
       is credited: the question is what the label means. Neither works_same_isbn nor
       works_same_identity can join such a pair (`_fold` keeps the label's words), so the
       feed row is all that joins them directly. Two titles the rule does not pair at all are
       not caught here: a redirect row between them is applied, as it always was.

       Residual: only the row's own two works are tested, not every pair of the cluster. A
       kind-label pair joined through a third work stays applyable: "X" pairs with "X (S, #1)"
       by the rule and a redirect row joins "X (S, #1)" to "X: A Novel"; or two redirect rows
       join each of the two to a work titled otherwise. No row there has a kind-label pair as
       its own two titles, so none is judged stale. The plan shows how each pair was joined
       and the NOTE naming the label; the reader of the report is the check.
    5. Two of its works are linked to one series at different positions (GH #300; both links
       with a position), or one as a compilation and the other as a single volume
       (`series_link_merge.position_conflicts`): two volumes are two books, whatever class
       paired them and whoever promoted the pair. A link with no position contradicts no
       link of its own kind. Residual: a WRONG link blocks a merge that is right, until the
       link is corrected.
    6. The series label of one work's title names another volume than the series links of a
       bare one do (ADR-129): "Omnibus (Series, #4-6)", which is linked to nothing, beside the
       "Omnibus" that is linked to Series as 1-3. Until its title lost its label the second
       said so itself (reason 2), and the same exemption holds.
    """
    lines = series_link_merge.position_conflicts(
        {work_id: stats_by_work[work_id].series for work_id in cluster.work_ids}, cluster.work_ids
    )
    members = cluster.work_ids
    pairs = [frozenset((a, b)) for index, a in enumerate(members) for b in members[index + 1 :]]
    operator_pairs = {pair for pair, sources in feed_sources.items() if "operator" in sources}
    keys = {work_id: two_phase._title_keys(stats_by_work[work_id].title) for work_id in members}
    for pair in pairs:
        a, b = sorted(pair, key=str)
        if pair in different_books:
            lines.append(_different_books_line(a, b, stats_by_work))
        elif (
            keys[a].unlabelled is not None
            and keys[a].unlabelled == keys[b].unlabelled
            and keys[a].full != keys[b].full
            and not (len(members) == 2 and pair in operator_pairs)
        ):
            lines.append(
                f"{a} and {b} carry different series labels of one title: "
                f"{stats_by_work[a].title!r} / {stats_by_work[b].title!r}"
            )
        elif not (len(members) == 2 and pair in operator_pairs):
            for labelled, bare in ((stats_by_work[a], stats_by_work[b]), (stats_by_work[b], stats_by_work[a])):
                if _label_names_another_volume(labelled, bare):
                    lines.append(
                        f"the series label of {labelled.work_id} {labelled.title!r} names another volume than "
                        f"{bare.work_id} {bare.title!r} is linked to"
                    )
    for pair in sorted(feed_pairs, key=lambda p: sorted(str(work_id) for work_id in p)):
        if pair in operator_pairs:
            continue
        a, b = sorted(pair, key=str)
        sources = sorted(feed_sources.get(pair, ()))
        if any(pair <= group for group in conflict_groups):
            lines.append(
                f"{a} + {b} are joined inside a works_lookup_rule_conflict group by a feed row from "
                f"{sources} only: an operator-promoted pair (--promote-pair) is what resolves a conflict"
            )
        match = two_phase.title_match(stats_by_work[a].title, stats_by_work[b].title)
        if match is not None and match.kind not in APPLYABLE_LOOKUP_KINDS:
            lines.append(
                f"{a} + {b} are joined by a feed row from {sources} only, and their titles are one title only "
                f"without {match.dropped!r} ({match.kind}): the label can name another book and no operator has "
                "judged it; an operator-promoted pair (--promote-pair) is what merges them"
            )
    return lines


def _year_notes(cluster: WorksMergeCluster) -> list[str]:
    years = sorted(
        {stats.original_publication_year for stats in cluster.stats_by_work.values()} - {None}  # type: ignore[type-var]
    )
    if len(years) < 2:
        return []
    return [
        f"the works disagree on the first-publication year ({', '.join(str(year) for year in years)}): "
        "check they are the same book (the survivor's year is the one kept)"
    ]


_PART = re.compile(
    r"\b(?:part|pt)\b\.?\s*(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|[ivx]+)\b"
    r"|\b\d+\s+of\s+\d+\b",
    re.IGNORECASE,
)


def _names_a_part(title: str) -> bool:
    """Whether a title says it is a part of a book ("The Way of Kings, Part 1", "... (3 of 5)"). A long
    novel sold in two parts in one market can have both filed at its own number. English words
    only: "Teil 2" is not seen."""
    return _PART.search(title) is not None


def _same_position_notes(cluster: WorksMergeCluster) -> list[str]:
    """What to check on a works_same_series_position cluster. Display only: never a token."""
    parts = [title for title in cluster.titles if _names_a_part(title)]
    return _year_notes(cluster) + [
        f"{title!r} names a part of a book: a long book sold in two parts can have both at its number, and a "
        "part is not the whole book"
        for title in parts[:1]
    ]


def _cluster_notes(cluster: WorksMergeCluster, in_a_conflict: set[UUID]) -> list[str]:
    """What the reader of the plan should check on this cluster. Display only: never a token."""
    notes = _year_notes(cluster)
    titles = dict(zip(cluster.work_ids, cluster.titles, strict=True))
    for title in cluster.titles:
        positions = series_label_positions(title)
        if any(not position.isdigit() for position in positions):
            notes.append(
                f"the series position in {title!r} is not a single whole number: check these are the same volume"
            )
    current = titles[cluster.survivor_id]
    # Pairs the lookup's rule matches by a part this tool does not merge on. Such a pair gets
    # ONE note, below: it IS a pair by the rule, so the "not a pair" note would be false for
    # it (PR #306 review: both were printed, one contradicting the other).
    other_kind = {
        pair: match for pair, match in cluster.title_matches.items() if match.kind not in APPLYABLE_LOOKUP_KINDS
    }
    label_not_taken: dict[frozenset, str] = {}
    if two_phase._title_keys(current).unlabelled is None:
        for loser_id in _loser_ids(cluster):
            labelled = two_phase._title_keys(titles[loser_id]).unlabelled is not None
            if labelled and _label_taken_from(cluster, loser_id) is None:
                pair = frozenset((cluster.survivor_id, loser_id))
                if pair in other_kind:
                    label_not_taken[pair] = titles[loser_id]
                    continue
                notes.append(
                    f"the survivor keeps its title {current!r}: {titles[loser_id]!r} carries a series label, but "
                    "that work and the survivor are not a pair by the lookup's rule (another author or another "
                    "title), so the label is not taken"
                )
    for pair in sorted(other_kind, key=lambda p: sorted(str(work_id) for work_id in p)):
        match = other_kind[pair]
        # Joined by another class (a feed row, an ISBN): that class's evidence, not the label's.
        a, b = sorted(pair, key=str)
        note = (
            f"{a} + {b} are one title to the lookup only without {match.dropped!r} ({match.kind}), which this "
            "tool does not merge on: check that the label does not name another book (a collection, a memoir)"
        )
        if pair in label_not_taken:
            note += (
                f"; the survivor keeps its title {current!r}, so the series label of "
                f"{label_not_taken[pair]!r} is not taken"
            )
        notes.append(note)
    for work_id in cluster.work_ids:
        if work_id in in_a_conflict:
            notes.append(
                f"{work_id} is also in a works_lookup_rule_conflict group (see that section): "
                "check which volume this copy is"
            )
    return notes


def plan_works_merge_clusters(
    *,
    same_isbn_pairs: list[tuple[UUID, UUID]],
    same_identity_pairs: list[tuple[UUID, UUID]],
    detected_duplicate_pairs: list[tuple[UUID, UUID]],
    fuzzy_pairs: list[tuple[UUID, UUID]],
    stats_by_work: dict[UUID, WorkStats],
    same_isbn_mismatch_pairs: list[tuple[UUID, UUID]] = (),
    lookup_rule_pairs: list[tuple[UUID, UUID]] = (),
    lookup_conflicts: Iterable[LookupConflict] = (),
    lookup_other_label_pairs: list[tuple[UUID, UUID]] = (),
    same_position_pairs: list[tuple[UUID, UUID]] = (),
    lookup_matches: Mapping[frozenset, two_phase.TitleMatch] | None = None,
    feed_sources: Mapping[frozenset, Iterable[str]] | None = None,
    pair_details: Mapping[str, Mapping[frozenset, str]] | None = None,
) -> WorksMergeClusters:
    """Pure composition core (no DB access): given each class's already-detected pairs (as
    plain (id, id) 2-tuples — order does not matter, they are deduped as unordered pairs
    below), collapse transitive clusters via union-find, file each cluster under the strongest
    class that joined a pair of it, and pick each cluster's survivor.

    1. APPLYABLE union-find over ONLY same_isbn_pairs + same_identity_pairs +
       lookup_rule_pairs + detected_duplicate_pairs. A cluster's reported class is the
       STRONGEST of these four classes among the edges that built it; `evidence_classes`
       lists every class that joined a pair of it and `reasons` one line per pair and class,
       so a cluster built from mixed evidence says so (PR #303 review). This is what
       test_fuzzy_edge_contagion_regression pins: a fuzzy-only edge touching an applyable
       cluster can never add its other endpoint to that applyable cluster.
    2. A cluster built that way is NOT applyable, and is filed under works_conflict_blocked,
       when it holds two works the lookup's rule says are different books (`lookup_conflicts`:
       a bare title beside two volumes of it), whatever class joined them; when two of its
       works carry different series labels of one title; or when a feed row no operator
       promoted joins two works of one conflict, or two works whose titles differ by a label
       this tool does not merge on ("X" / "X: A Novel") (`_why_not_applyable`). PR #303 review: two
       feed rows merged a bare title with both volumes.
    3. Every lookup conflict is listed whole under works_lookup_rule_conflict: all its works,
       all its pairs, and which two works are different books. It is never dropped or
       shortened because another class already joins some of its works (PR #303 review: it
       was, and what was left read as a clean pair).
    4. lookup_other_label_pairs (matched by a part of the lookup's rule this tool does not
       merge on) are listed under works_lookup_rule_other_label, in a union-find of their own,
       and never dropped either.
    5. REPORT-ONLY clustering: same_isbn_mismatch_pairs, same_position_pairs and fuzzy_pairs each
       get their OWN independent union-find (never each other's, never the applyable one). A pair
       of these three classes whose both endpoints already sit together in one applyable cluster is
       dropped (nothing left to triage — it's merging anyway); any other is kept for display.

    `pair_details` maps a class name to the detail of each of its pairs (`_pair_reason`).
    `lookup_matches` is how each lookup pair matched (`LookupRulePairs.matches`): a cluster
    keeps the matches among its own works, which decide whether its survivor takes a label.
    `feed_sources` is where each feed pair's rows came from; a pair with none given is taken
    as not promoted by an operator."""
    details = pair_details or {}
    matches = lookup_matches or {}
    sources_of = feed_sources or {}
    lookup_conflicts = list(lookup_conflicts)
    applyable_pairs_by_class: dict[str, list[frozenset]] = {
        "works_same_isbn": [frozenset(p) for p in same_isbn_pairs],
        "works_same_identity": [frozenset(p) for p in same_identity_pairs],
        "works_lookup_rule": [frozenset(p) for p in lookup_rule_pairs],
        "works_detected_duplicates": [frozenset(p) for p in detected_duplicate_pairs],
    }

    # Every applyable class that found a pair, strongest first. The cluster is filed under the
    # strongest; each class still gets its own `why:` line.
    classes_for_pair: dict[frozenset, list[str]] = defaultdict(list)
    for class_name in _APPLYABLE_CLASS_ORDER:
        for pair in dict.fromkeys(applyable_pairs_by_class[class_name]):
            classes_for_pair[pair].append(class_name)

    uf = _UnionFind()
    for pair in classes_for_pair:
        a, b = tuple(pair)
        uf.union(a, b)

    cluster_members: dict[UUID, set[UUID]] = defaultdict(set)
    cluster_classes: dict[UUID, set[str]] = defaultdict(set)
    cluster_reasons: dict[UUID, list[str]] = defaultdict(list)
    for pair, classes in classes_for_pair.items():
        a, b = tuple(pair)
        root = uf.find(a)
        cluster_members[root].update((a, b))
        cluster_classes[root].update(classes)
        cluster_reasons[root].extend(_pair_reason(pair, class_name, details) for class_name in classes)

    different_books = {frozenset(pair) for conflict in lookup_conflicts for pair in conflict.different_books}
    conflict_groups = [set(conflict.work_ids) for conflict in lookup_conflicts]
    in_a_conflict = {work_id for conflict in lookup_conflicts for work_id in conflict.work_ids}

    out = WorksMergeClusters()
    dest_by_class_name = {
        "works_same_isbn": out.same_isbn,
        "works_same_identity": out.same_identity,
        "works_lookup_rule": out.lookup_rule,
        "works_detected_duplicates": out.detected_duplicates,
    }
    # applyable_root_by_work: which applyable cluster (by root id) each work currently sits in,
    # used below to drop report-only pairs that are entirely subsumed by one applyable cluster.
    # A blocked cluster merges nothing, so its works are not in it.
    applyable_root_by_work: dict[UUID, UUID] = {}
    # Deterministic ordering: iterate roots sorted by string so plan output (and therefore any
    # future report/token emission) is stable across re-plans of unchanged data.
    for root in sorted(cluster_members, key=str):
        members = cluster_members[root]
        evidence = [class_name for class_name in _APPLYABLE_CLASS_ORDER if class_name in cluster_classes[root]]
        cluster = _build_cluster(evidence[0], members, stats_by_work, cluster_reasons[root])
        cluster.evidence_classes = evidence
        cluster.title_matches = {pair: match for pair, match in matches.items() if pair <= members}
        cluster.conflicts = _why_not_applyable(
            cluster,
            different_books=different_books,
            conflict_groups=conflict_groups,
            feed_pairs=[
                pair
                for pair, classes in classes_for_pair.items()
                if pair <= members and "works_detected_duplicates" in classes
            ],
            feed_sources=sources_of,
            stats_by_work=stats_by_work,
        )
        cluster.notes = _cluster_notes(cluster, in_a_conflict)
        if cluster.conflicts:
            cluster.class_name = "works_conflict_blocked"
            out.conflict_blocked.append(cluster)
            continue
        dest_by_class_name[cluster.class_name].append(cluster)
        for wid in members:
            applyable_root_by_work[wid] = root

    for conflict in sorted(lookup_conflicts, key=lambda c: [str(work_id) for work_id in c.work_ids]):
        cluster = _build_cluster(
            "works_lookup_rule_conflict",
            set(conflict.work_ids),
            stats_by_work,
            (_pair_reason(frozenset(pair), "works_lookup_rule_conflict", details) for pair in conflict.pairs),
        )
        cluster.conflicts = [_different_books_line(a, b, stats_by_work) for a, b in conflict.different_books]
        cluster.notes = _cluster_notes(cluster, set())
        out.lookup_rule_conflict.append(cluster)

    def _cluster_report_only(
        class_name: str, pairs: list[tuple[UUID, UUID]], *, keep_all: bool = False
    ) -> list[WorksMergeCluster]:
        """Independent union-find for ONE report-only class — never shares a union-find with any
        other class, applyable or report-only (see this function's docstring). `keep_all`: no
        pair is dropped for sitting inside an applyable cluster."""
        uf_report = _UnionFind()
        kept_pairs: set[frozenset] = set()
        for a, b in pairs:
            pair = frozenset((a, b))
            if pair in kept_pairs:
                continue
            root_a = applyable_root_by_work.get(a)
            root_b = applyable_root_by_work.get(b)
            if not keep_all and root_a is not None and root_a == root_b:
                continue  # both endpoints already merging in the SAME applyable cluster
            kept_pairs.add(pair)
            uf_report.union(a, b)

        members_by_root: dict[UUID, set[UUID]] = defaultdict(set)
        reasons_by_root: dict[UUID, list[str]] = defaultdict(list)
        for pair in kept_pairs:
            a, b = tuple(pair)
            root = uf_report.find(a)
            members_by_root[root].update((a, b))
            if class_name in details:
                reasons_by_root[root].append(_pair_reason(pair, class_name, details))

        return [
            _build_cluster(class_name, members_by_root[root], stats_by_work, reasons_by_root[root])
            for root in sorted(members_by_root, key=str)
        ]

    out.same_isbn_title_mismatch = _cluster_report_only("works_same_isbn_title_mismatch", same_isbn_mismatch_pairs)
    out.lookup_rule_other_label = _cluster_report_only(
        "works_lookup_rule_other_label", lookup_other_label_pairs, keep_all=True
    )
    out.same_series_position = _cluster_report_only("works_same_series_position", same_position_pairs)
    for cluster in out.same_series_position:
        cluster.notes = _same_position_notes(cluster)
    out.fuzzy_report_only = _cluster_report_only("works_fuzzy_report_only", fuzzy_pairs)
    return out


def _classify_isbn_group_pairs(
    work_ids: list[UUID], fold_by_work: dict[UUID, str]
) -> tuple[list[tuple[UUID, UUID]], list[tuple[UUID, UUID]]]:
    """Pure (no session): given ONE ISBN group's work ids, classify every pairwise combination
    (full O(n^2) — groups are tiny in practice, see the module comment's Fix-1 note) by folded-
    title agreement into (applyable_pairs, mismatch_pairs). Star-pairing (only ordered[0] vs the
    rest) is NOT enough here even though the union-find would still transitively close the
    applyable side: the mismatch side needs every member compared against every OTHER member so
    a mismatching outlier (e.g. a sequel carrying its predecessor's ISBN) is visible against
    every equal-fold member it was grouped with, not just the group's first id."""
    ordered = sorted(work_ids, key=str)
    applyable: list[tuple[UUID, UUID]] = []
    mismatch: list[tuple[UUID, UUID]] = []
    for i, wa in enumerate(ordered):
        for wb in ordered[i + 1 :]:
            # Direct indexing on purpose (Gemini review, #146): callers guarantee every id is
            # in fold_by_work (unknown ids are dropped at the edition scan). A .get() here
            # once let two UNTRACKED ids match None == None into an APPLYABLE pair — the
            # wrong failure direction for a destructive tool; a KeyError is the honest one.
            if fold_by_work[wa] == fold_by_work[wb]:
                applyable.append((wa, wb))
            else:
                mismatch.append((wa, wb))
    return applyable, mismatch


def _detect_same_isbn_pairs(
    session: Session, fold_by_work: dict[UUID, str]
) -> tuple[list[tuple[UUID, UUID]], list[tuple[UUID, UUID]]]:
    """works_same_isbn (+ its report-only sibling works_same_isbn_title_mismatch): two+ works
    sharing a non-null editions.isbn_13. Column-explicit (no Work entity load) — matches the
    house convention elsewhere in this module, though this query does not touch
    deep_enriched_at itself (the caller gathers WorkStats separately).

    2026-07-15 hardening: shared ISBN alone is no longer applyable evidence — this prod catalog
    has ISBN pollution (distinct books sharing an isbn_13, a sequel carrying its predecessor's)
    that chained 14 unrelated books into one bogus applyable cluster in a real dry-run. A pair
    is applyable ONLY if its members' folded titles also agree; otherwise it is reported under
    works_same_isbn_title_mismatch (operator triage only, never applied by this tool). Returns
    (applyable_pairs, mismatch_pairs)."""
    rows = session.query(Edition.work_id, Edition.isbn_13).filter(Edition.isbn_13.isnot(None)).all()
    groups: dict[str, set[UUID]] = defaultdict(set)
    for work_id, isbn in rows:
        # Gemini review (#146): a work created between the caller's works scan and this
        # edition scan has no fold/stats entry — skip it (next plan run sees it) instead of
        # letting unknown ids match None == None into an applyable pair or KeyError at
        # cluster build.
        if work_id in fold_by_work:
            groups[isbn].add(work_id)
    applyable: list[tuple[UUID, UUID]] = []
    mismatch: list[tuple[UUID, UUID]] = []
    for work_ids in groups.values():
        if len(work_ids) < 2:
            continue
        group_applyable, group_mismatch = _classify_isbn_group_pairs(list(work_ids), fold_by_work)
        applyable.extend(group_applyable)
        mismatch.extend(group_mismatch)
    return applyable, mismatch


def _author_tokens(name: str) -> set[str]:
    return set(_fold(name).split())


def _detect_same_identity_pairs(session: Session) -> list[tuple[UUID, UUID]]:
    """works_same_identity: fold(title) equal AND author-token-set overlap >= 1 full token,
    with the series guard blocking sequel titles. O(n^2) within each fold(title) bucket (buckets
    are small in practice — exact-title collisions), never across the whole catalog."""
    rows = (
        session.query(Work.id, Work.title, Author.name)
        .join(WorkContributor, WorkContributor.work_id == Work.id)
        .join(Author, Author.id == WorkContributor.author_id)
        .filter(WorkContributor.role == "Author")
        .order_by(Work.id)
        .all()
    )
    authors_by_work: dict[UUID, set[str]] = defaultdict(set)
    title_by_work: dict[UUID, str] = {}
    for work_id, title, author_name in rows:
        authors_by_work[work_id] |= _author_tokens(author_name)
        title_by_work[work_id] = title

    fold_buckets: dict[str, list[UUID]] = defaultdict(list)
    for work_id, title in title_by_work.items():
        fold_buckets[_fold(title)].append(work_id)

    pairs: list[tuple[UUID, UUID]] = []
    for work_ids in fold_buckets.values():
        ordered = sorted(work_ids, key=str)
        for i, wa in enumerate(ordered):
            for wb in ordered[i + 1 :]:
                if authors_by_work[wa] & authors_by_work[wb]:
                    pairs.append((wa, wb))
    return pairs


LOOKUP_SAME_TITLE = "same_title"
LOOKUP_TITLE_WITHOUT_LABEL = "title_without_label"
# The parts of the lookup's title rule this tool MERGES on, and what it calls them in a
# `why:` line. `two_phase.title_match` names the part that matched; a part it gains later is
# not in this map, so its pairs are listed under works_lookup_rule_other_label and never
# applied until someone decides here that they should be (PR #306 review).
APPLYABLE_LOOKUP_KINDS = {
    two_phase.SAME_TITLE: LOOKUP_SAME_TITLE,
    two_phase.WITHOUT_SERIES_LABEL: LOOKUP_TITLE_WITHOUT_LABEL,
}


@dataclass
class LookupConflict:
    """A group of works connected by lookup pairs in which some two works are NOT a pair.

    Attributes:
        work_ids: Every work of the group, sorted.
        pairs: The lookup pairs inside it.
        different_books: Each two works of the group that are not a pair: by the lookup's
            rule they are different books (the two volumes beside a bare title).
    """

    work_ids: list[UUID]
    pairs: list[tuple[UUID, UUID]]
    different_books: list[tuple[UUID, UUID]]


@dataclass
class LookupRulePairs:
    """The pairs of works that are one book under the catalog lookup's rule (GH #285).

    Attributes:
        applyable: Pairs whose whole group agrees: every two works of the group are a pair.
        conflict_groups: The groups in which some two works are not a pair. Report only.
        other_label: Pairs matched by a part of the rule this tool does not merge on
            (`APPLYABLE_LOOKUP_KINDS`). Report only; they take no part in the grouping.
        details: For every pair of the three, the part of the rule that matched, the two
            titles (for an `other_label` pair also the text that was dropped) and the author
            spellings it matched on, as one line for the report.
        matches: For every pair of the three, how its titles matched.
    """

    applyable: list[tuple[UUID, UUID]] = field(default_factory=list)
    conflict_groups: list[LookupConflict] = field(default_factory=list)
    other_label: list[tuple[UUID, UUID]] = field(default_factory=list)
    details: dict[frozenset, str] = field(default_factory=dict)
    matches: dict[frozenset, two_phase.TitleMatch] = field(default_factory=dict)

    @property
    def conflicts(self) -> list[tuple[UUID, UUID]]:
        """The pairs of every conflict group."""
        return [pair for group in self.conflict_groups for pair in group.pairs]


def author_credit_titles_select() -> Select:
    """(work id, work title, author name) for every Author credit, one row per credit.

    Column-explicit: neither Work nor Author is entity-loaded (CLAUDE.md rule 11).
    """
    return (
        select(Work.id, Work.title, Author.name)
        .select_from(WorkContributor)
        .join(Work, Work.id == WorkContributor.work_id)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.role == "Author")
        .order_by(Work.id, Author.id)
    )


def _lookup_detail(title_a: str, title_b: str, match: two_phase.TitleMatch, names: set[str]) -> str:
    author = " / ".join(repr(name) for name in sorted(names))
    if match.kind == two_phase.SAME_TITLE:
        return f"{LOOKUP_SAME_TITLE}: {title_a!r} and {title_b!r} fold to one title; author {author}"
    other = title_b if match.whole == title_a else title_a
    if match.kind == two_phase.WITHOUT_SERIES_LABEL:
        return f"{LOOKUP_TITLE_WITHOUT_LABEL}: {match.whole!r} is {other!r} without its trailing label; author {author}"
    return f"{match.kind}: {match.whole!r} is {other!r} without {match.dropped!r}; author {author}"


def lookup_rule_pairs(rows: Iterable[tuple[UUID, str, str]]) -> LookupRulePairs:
    """The pairs among `rows` that the catalog lookup's rule makes one book (GH #285).

    Two works are a pair when an Author credit on each has the same name under the lookup's
    author fold (`two_phase._author_key`) and their titles are one title under its title rule
    (`two_phase.title_match`, which also says which part of the rule matched). Those functions
    are called, not copied, so a change to the lookup's rule reaches this class; but only the
    parts of the rule named in `APPLYABLE_LOOKUP_KINDS` are merged on. A pair matched by any
    other part is an `other_label` pair: listed, never applied, never grouped.

    It is the lookup's RULE, not the lookup's answers: the lookup (`find_existing_work`)
    takes a credit in any role and returns its one best match, while this class takes Author
    credits only and every pair. So a pair here is two works a request for either title, by
    that author, could be attached to; a work credited to the name only as a translator or
    narrator is a lookup match and no pair.

    The rule is not transitive, and the merge tool joins pairs transitively. So the pairs
    are grouped first (works connected by pairs), and a group's pairs are applyable only when
    every two of its works are a pair; otherwise the group is a `LookupConflict`.

    Residuals, the lookup's own: two different authors whose names fold alike ("Ali Smith" /
    "A. Li Smith") and two titles that fold alike ("The Stand" / "Stand"; "C++ Primer" / "C
    Primer": the fold drops a leading article and symbols) are pairs. And two works alone, "X"
    and "X (S, #2)", are an applyable pair: nothing here knows whether the bare copy is volume
    two or volume one. Only the reader of the report can judge those.

    Args:
        rows: (work id, work title, author name), as `author_credit_titles_select` returns
            them. A blank author name is skipped, as the lookup refuses a blank author.

    Returns:
        The pairs, each as (lower id, higher id) by string and sorted, with their details.
    """
    title_by_work: dict[UUID, str] = {}
    names_by_key: dict[str, dict[UUID, set[str]]] = defaultdict(lambda: defaultdict(set))
    for work_id, title, name in rows:
        if not (name or "").strip():
            continue
        title_by_work[work_id] = title
        names_by_key[two_phase._author_key(name)][work_id].add(name)
    matches: dict[frozenset, two_phase.TitleMatch] = {}
    names_by_pair: dict[frozenset, set[str]] = defaultdict(set)
    for credited in names_by_key.values():
        ordered = sorted(credited, key=str)
        for index, first in enumerate(ordered):
            for second in ordered[index + 1 :]:
                match = two_phase.title_match(title_by_work[first], title_by_work[second])
                if match is not None:
                    matches[frozenset((first, second))] = match
                    names_by_pair[frozenset((first, second))] |= credited[first] | credited[second]

    groups = _UnionFind()
    members: dict[UUID, set[UUID]] = defaultdict(set)
    pairs_of: dict[UUID, list[tuple[UUID, UUID]]] = defaultdict(list)
    out = LookupRulePairs(matches=matches)
    merged_on = {pair for pair, match in matches.items() if match.kind in APPLYABLE_LOOKUP_KINDS}
    for pair in merged_on:
        groups.union(*pair)
    for pair in sorted(matches, key=lambda p: sorted(str(work_id) for work_id in p)):
        first, second = sorted(pair, key=str)
        out.details[pair] = _lookup_detail(
            title_by_work[first], title_by_work[second], matches[pair], names_by_pair[pair]
        )
        if pair not in merged_on:
            out.other_label.append((first, second))
            continue
        root = groups.find(first)
        members[root] |= pair
        pairs_of[root].append((first, second))

    for root in sorted(members, key=lambda r: sorted(str(work_id) for work_id in members[r])):
        work_ids = sorted(members[root], key=str)
        not_pairs = [
            (first, second)
            for index, first in enumerate(work_ids)
            for second in work_ids[index + 1 :]
            if frozenset((first, second)) not in merged_on
        ]
        if not_pairs:
            out.conflict_groups.append(LookupConflict(work_ids, pairs_of[root], not_pairs))
        else:
            out.applyable.extend(pairs_of[root])
    out.applyable.sort(key=lambda pair: [str(work_id) for work_id in pair])
    return out


def _detect_lookup_rule_pairs(session: Session, known_work_ids: Iterable[UUID]) -> LookupRulePairs:
    """works_lookup_rule and works_lookup_rule_conflict: see `lookup_rule_pairs`. A work created
    after the caller's works scan has no stats entry and is left for the next plan run, as in
    `_detect_same_isbn_pairs`."""
    known = set(known_work_ids)
    rows = session.execute(author_credit_titles_select()).all()
    return lookup_rule_pairs((work_id, title, name) for work_id, title, name in rows if work_id in known)


def _same_main_volumes(first: Mapping[UUID, LinkPlace], second: Mapping[UUID, LinkPlace]) -> list[UUID]:
    """The series rows in which two works sit at the same main volume (a whole position of 1 or more,
    one book, no range or compilation); empty when they are apart in any row they share.

    Args:
        first: One work's links, by series row. It has at most one link to a row: the key of
            `work_series` is the pair, and a series merge refuses a work at two contradicting places.
        second: The other work's. Positions are compared inside one row only: two numberings of
            the same books are two rows at Hardcover, and so are a series and its sub-series.

    Residual: "apart" rests on the rows we keep. Only the publication order of the Enderverse (#1 and
    #13) told those two books apart, and a ruling that dismisses such a row removes its links.
    """
    shared = first.keys() & second.keys()
    if any(first[series_id].contradicts(second[series_id]) for series_id in shared):
        return []
    # Equal places: position, end and kind of volume (`LinkPlace`).
    return sorted((key for key in shared if _main_volume(first[key]) and first[key] == second[key]), key=str)


def same_position_pairs(
    rows: Iterable[tuple[UUID, str, str]], stats_by_work: Mapping[UUID, WorkStats]
) -> dict[frozenset, str]:
    """works_same_series_position (GH #300, "Slice (a): identity"; ADR-120): every two works that
    share an Author-credited author and sit at the same main volume of one series row, and at
    different places in no series they share (`_same_main_volumes`). Pure.

    Report only, whatever the titles say: THE PLACE IS NOT PROOF. A person has to tell one book
    under two titles from a wrong position at the source (Hardcover files "Ender's Game" and
    "Earth Unaware" both as "The Enderverse" #1), from a set, a play or half a volume stored under
    the single book's place, and from two numberings of one series (a title's label and Hardcover
    can number it differently; the detail says where each link came from).

    The links backfill lists such works for its own reviewer (`series_backfill.
    _same_position_candidates`). The main volume is its definition (`_main_volume`). The two lists
    differ twice: that one reads the catalog as its plan would leave it, not as it is stored; and it
    calls two works apart only when both have a position in another series, where this one also
    counts a compilation beside a single volume. The merge refuses such a pair (reason 5 of
    `_why_not_applyable`), so listing it for a promotion would lead nowhere.

    Args:
        rows: (work id, work title, author name), as `author_credit_titles_select` returns them.
        stats_by_work: The works as planned, with their series. A work not in it was added after
            they were read, and is left for the next plan.

    Returns:
        The detail of each pair, for its `why:` line.
    """
    credited: dict[UUID, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for work_id, _title, name in rows:
        if (name or "").strip() and work_id in stats_by_work:
            credited[work_id][two_phase._author_key(name)].add(name)
    places = {
        work_id: {series_id: place for series_id, (_name, place) in stats_by_work[work_id].series.items()}
        for work_id in credited
    }
    held: dict[tuple, list[UUID]] = defaultdict(list)
    for work_id in sorted(credited, key=str):
        for series_id, place in places[work_id].items():
            if _main_volume(place):
                held[series_id, place.position].append(work_id)
    details: dict[frozenset, str] = {}
    for works in held.values():
        for index, first in enumerate(works):
            for second in works[index + 1 :]:
                authors = credited[first].keys() & credited[second].keys()
                shared = _same_main_volumes(places[first], places[second])
                if not authors or not shared:
                    continue
                spelled = sorted({name for key in authors for name in credited[first][key] | credited[second][key]})
                details[frozenset((first, second))] = (
                    "both "
                    + " and ".join(
                        f"{places[first][key].describe()} of {stats_by_work[first].series[key][0]!r} "
                        f"[{places[first][key].provenance()} / {places[second][key].provenance()}]"
                        for key in shared
                    )
                    + f"; author {' / '.join(repr(name) for name in spelled)}"
                )
    return details


def _dedupe_detected_duplicate_rows(rows: list[tuple[UUID, UUID]]) -> tuple[list[tuple[UUID, UUID]], int]:
    """Pure (no session): dedupe raw detected_duplicates feed rows as UNORDERED pairs — both
    (A, B) and (B, A) rows can exist for the same cluster (composite PK is (work_id_a,
    work_id_b), not order-normalized; see DetectedDuplicate's docstring) — and SKIP any
    self-referential row (work_id_a == work_id_b). A work is never its own duplicate; a
    self-pair is a bad feed row, not a real detection. Left in, `frozenset((A, A))` collapses to
    size 1 and crashes plan_works_merge_clusters' union-find unpack (`a, b = tuple(pair)`) —
    skipping it here, at the feed-ingestion boundary, keeps the crash from ever reaching that
    pure composition core. Returns (pairs, ignored_self_count) so the caller can surface the
    count in the plan summary — a bad feed row should be VISIBLE to the operator, not silently
    dropped."""
    seen: set[frozenset] = set()
    pairs: list[tuple[UUID, UUID]] = []
    ignored_self = 0
    for a, b in rows:
        if a == b:
            ignored_self += 1
            continue
        pair = frozenset((a, b))
        if pair in seen:
            continue
        seen.add(pair)
        pairs.append(tuple(sorted((a, b), key=str)))
    return pairs, ignored_self


def _detect_detected_duplicate_pairs(session: Session) -> tuple[list[tuple[UUID, UUID]], int]:
    """works_detected_duplicates: rows from the #141/#143 detected_duplicates feed. See
    _dedupe_detected_duplicate_rows (kept session-free for a fast, deterministic unit-test
    surface) for the actual dedup/self-pair-skip logic. Returns (pairs, ignored_self_count)."""
    rows = session.query(DetectedDuplicate.work_id_a, DetectedDuplicate.work_id_b).all()
    return _dedupe_detected_duplicate_rows(rows)


def _detected_duplicate_sources(session: Session) -> dict[frozenset, list[str]]:
    """Where each feed pair came from (`operator`: promoted by hand; `deep_pass_redirect`: the
    deep pass landed on the other work), sorted; both when the pair has a row of each."""
    sources: dict[frozenset, set[str]] = defaultdict(set)
    for a, b, source in session.query(
        DetectedDuplicate.work_id_a, DetectedDuplicate.work_id_b, DetectedDuplicate.source
    ).all():
        if a != b:
            sources[frozenset((a, b))].add(source)
    return {pair: sorted(found) for pair, found in sources.items()}


def _detect_fuzzy_pairs(
    title_by_work: dict[UUID, str], already_paired: set[frozenset], threshold: float = FUZZY_SIMILARITY_THRESHOLD
) -> list[tuple[UUID, UUID]]:
    """works_fuzzy_report_only: token-set similarity on folded titles above `threshold`, MINUS
    pairs already caught by a stronger class (`already_paired`, as a set of frozensets) and
    minus pairs the series guard blocks (a fuzzy-similar sequel title is not a duplicate).
    O(n^2) over every work — acceptable at catalog scale (hundreds, not millions) per the
    design spec's "retroactive global fuzzy dedup... stays report-only" framing; this is a
    detail-list class, not a hot path."""
    ids = sorted(title_by_work, key=str)
    # Gemini review (#144): fold each title ONCE — refolding inside the O(n^2) loop was
    # redundant CPU per pair. Jaccard is computed on the precomputed token sets; the series
    # guard still gets the raw titles (it needs fold-internal volume-token structure).
    tokens_by_work = {wid: set(_fold(title_by_work[wid]).split()) for wid in ids}
    pairs: list[tuple[UUID, UUID]] = []
    for i, wa in enumerate(ids):
        tokens_a = tokens_by_work[wa]
        for wb in ids[i + 1 :]:
            pair = frozenset((wa, wb))
            if pair in already_paired:
                continue
            tokens_b = tokens_by_work[wb]
            if not tokens_a or not tokens_b:
                continue
            if len(tokens_a & tokens_b) / len(tokens_a | tokens_b) < threshold:
                continue
            if _series_guard_blocks(title_by_work[wa], title_by_work[wb]):
                continue
            pairs.append((wa, wb))
    return pairs


def _gather_work_stats(session: Session) -> dict[UUID, WorkStats]:
    """One pass gathering everything pick_survivor needs, and what the report shows of each
    work, keyed by work id. Reads Work.deep_enriched_at — safe here (unlike plan_dedup's
    classes) because the works-merge tool is a later-stage PR-2 cleanup that runs well after
    migration 48e3762d6c0c (which added deep_enriched_at) and f871fd59415e (which added
    detected_duplicates) have both landed; see this module's top docstring for the invariant
    that DOES still apply to plan_dedup's own pre-#95-migration classes, which this function
    does not touch."""
    trope_link_counts = Counter(
        row.work_id for row in session.query(WorkTrope.work_id).filter(WorkTrope.justification.isnot(None)).all()
    )
    editions: dict[UUID, list[str]] = defaultdict(list)
    for work_id, fmt, isbn in (
        session.query(Edition.work_id, Edition.format, Edition.isbn_13)
        .order_by(Edition.work_id, Edition.format, Edition.id)
        .all()
    ):
        editions[work_id].append(f"{fmt} isbn={isbn}")
    # GH #300: empty before migration e1f2a3b4c5d6 (the tables are not read until they exist).
    series = series_link_merge.catalog_series(session)
    keys = series_link_merge.series_keys(session, {series_id for held in series.values() for series_id in held})
    out: dict[UUID, WorkStats] = {}
    # Column-explicit (Gemini review, #144): only the columns needed — full entity hydration
    # was pure overhead in a whole-catalog scan.
    for work_id, title, deep_enriched_at, year in (
        session.query(Work.id, Work.title, Work.deep_enriched_at, Work.original_publication_year)
        .order_by(Work.id)
        .all()
    ):
        out[work_id] = WorkStats(
            work_id=work_id,
            title=title,
            justified_trope_links=trope_link_counts.get(work_id, 0),
            deep_enriched_at=deep_enriched_at,
            edition_count=len(editions.get(work_id, ())),
            original_publication_year=year,
            editions=editions.get(work_id, []),
            series=series.get(work_id, {}),
            series_keys={series_id: keys[series_id] for series_id in series.get(work_id, {}) if series_id in keys},
        )
    return out


def plan_works_merge(session: Session) -> WorksMergeClusters:
    """READ ONLY. Top-level works-merge detection entry point (PR-2 part 1) — gathers each
    class's pairs from the DB, gathers per-work stats, and delegates to the pure
    plan_works_merge_clusters for transitive collapse, survivor selection and the decision
    which clusters are applyable. `compose_cluster_merge` builds the merge composition on top
    of this plan's applyable clusters."""
    stats_by_work = _gather_work_stats(session)
    title_by_work = {wid: s.title for wid, s in stats_by_work.items()}
    fold_by_work = {wid: _fold(title) for wid, title in title_by_work.items()}

    same_isbn_pairs, same_isbn_mismatch_pairs = _detect_same_isbn_pairs(session, fold_by_work)
    same_identity_pairs = [
        (a, b)
        for a, b in _detect_same_identity_pairs(session)
        if not _series_guard_blocks(title_by_work[a], title_by_work[b])
    ]
    lookup = _detect_lookup_rule_pairs(session, stats_by_work)
    detected_duplicate_pairs, ignored_self_detections = _detect_detected_duplicate_pairs(session)
    feed_sources = _detected_duplicate_sources(session)
    feed_details = {
        pair: f"source={'+'.join(sources)}; "
        + " + ".join(repr(title_by_work.get(work_id)) for work_id in sorted(pair, key=str))
        for pair, sources in feed_sources.items()
    }

    # already_paired also includes same_isbn_mismatch_pairs (Fix 2's note): a differing-title
    # ISBN pair is already visible under works_same_isbn_title_mismatch and should not ALSO show
    # up as a fuzzy pair. The same holds for every lookup pair, whichever class lists it.
    already_paired = {
        frozenset(p)
        for p in same_isbn_pairs
        + same_isbn_mismatch_pairs
        + same_identity_pairs
        + lookup.applyable
        + lookup.conflicts
        + lookup.other_label
        + detected_duplicate_pairs
    }
    fuzzy_pairs = _detect_fuzzy_pairs(title_by_work, already_paired)
    # Not in `already_paired`: the class is listed beside the others and takes no pair from them.
    same_position = same_position_pairs(session.execute(author_credit_titles_select()).all(), stats_by_work)

    clusters = plan_works_merge_clusters(
        same_isbn_pairs=same_isbn_pairs,
        same_isbn_mismatch_pairs=same_isbn_mismatch_pairs,
        same_identity_pairs=same_identity_pairs,
        lookup_rule_pairs=lookup.applyable,
        lookup_conflicts=lookup.conflict_groups,
        lookup_other_label_pairs=lookup.other_label,
        lookup_matches=lookup.matches,
        same_position_pairs=[tuple(sorted(pair, key=str)) for pair in same_position],
        feed_sources=feed_sources,
        pair_details={
            "works_lookup_rule": lookup.details,
            "works_lookup_rule_conflict": lookup.details,
            "works_lookup_rule_other_label": lookup.details,
            "works_detected_duplicates": feed_details,
            "works_same_series_position": same_position,
        },
        detected_duplicate_pairs=detected_duplicate_pairs,
        fuzzy_pairs=fuzzy_pairs,
        stats_by_work=stats_by_work,
    )
    clusters.ignored_self_detections = ignored_self_detections
    return clusters


# What a merge keeps and drops of the works themselves, stated once at the top of the report
# (PR #303 review: it was nowhere).
KEPT_FROM_THE_SURVIVOR = (
    "kept from the survivor: its title, first-publication year, description, genres and moods, as they are; "
    "the losers' are dropped with their rows. The one exception is listed per cluster as 'survivor takes "
    "title': a survivor whose title has no series label takes the label of its labelled copy, when its series "
    "links do not carry what the label says. What goes stale: "
    "a pitch's reason (suggestions.because_title) stores a catalog title and is matched to the reader's books by "
    "the lookup's title rule, so one that names a title the surviving work's title will not match stops showing "
    "(no wrong book is named). A reason that names a bare title still matches its series-labelled copy; a cluster "
    "that holds another title says how many reasons name it (an estimate, not a bound)."
)


def cluster_lines(cluster: WorksMergeCluster) -> list[str]:
    """One cluster as the plan and the report show it: its works (title, first-publication
    year, justified tropes, deep-pass time, editions with format and ISBN; the survivor
    marked), then why each pair was joined, why it is not applied, and what to check."""
    lines = [f"  cluster: {cluster.work_ids}"]
    if len(cluster.evidence_classes) > 1:
        lines.append(f"    MIXED EVIDENCE: {' + '.join(cluster.evidence_classes)}")
    for wid in cluster.work_ids:
        stats = cluster.stats_by_work[wid]
        marker = " <- survivor" if wid == cluster.survivor_id and not cluster.conflicts else ""
        lines.append(
            f"    {wid}  {stats.title!r}  "
            f"year={stats.original_publication_year} "
            f"justified_tropes={stats.justified_trope_links} "
            f"deep_enriched_at={stats.deep_enriched_at} "
            f"editions={stats.edition_count} [{', '.join(stats.editions)}]{marker}"
        )
        if (series_line := series_link_merge.series_line(wid, stats.series)) is not None:
            lines.append(series_line)
    lines.extend(f"    why: {reason}" for reason in cluster.reasons)
    lines.extend(f"    CONFLICT: {conflict}" for conflict in cluster.conflicts)
    lines.extend(f"    NOTE: {note}" for note in cluster.notes)
    return lines


# Every class in the order the plan and the report list it: (summary key, attribute of
# WorksMergeClusters, never applied).
WORKS_MERGE_SECTIONS = (
    ("works_same_isbn", "same_isbn", False),
    ("works_same_isbn_title_mismatch", "same_isbn_title_mismatch", True),
    ("works_same_identity", "same_identity", False),
    ("works_lookup_rule", "lookup_rule", False),
    ("works_lookup_rule_conflict", "lookup_rule_conflict", True),
    ("works_lookup_rule_other_label", "lookup_rule_other_label", True),
    ("works_conflict_blocked", "conflict_blocked", True),
    ("works_detected_duplicates", "detected_duplicates", False),
    ("works_same_series_position", "same_series_position", True),
    ("works_fuzzy_report_only", "fuzzy_report_only", True),
)
NEVER_APPLIED_SUFFIX = "  (NEVER APPLIED — operator triage only)"


def render_works_merge_report(clusters: WorksMergeClusters, *, db_target: str | None = None) -> str:
    """Human-readable report text, consistent with this module's existing report format
    (dedup's `_write_dedup_report` in scripts/clean_catalog.py / fallback_repair's
    write_report): a summary block, then per-class cluster sections (`cluster_lines`). The
    token block is appended by `render_works_merge_apply_report`. Every report-only class is
    called out explicitly as NEVER APPLIED so an operator reading a persisted copy of this
    text (not just the live CLI output) sees the same warning."""
    lines: list[str] = ["Works-merge plan report", "=" * 60, ""]
    if db_target is not None:
        lines.append(f"db target: {db_target}")
        lines.append("")
    lines.append(KEPT_FROM_THE_SURVIVOR)
    lines.append("")

    summary = clusters.summary()
    lines.append("summary:")
    for key, count in summary.items():
        lines.append(f"  {key:32} {count}")
    lines.append("")

    for title, attribute, never_applied in WORKS_MERGE_SECTIONS:
        class_clusters = getattr(clusters, attribute)
        lines.append(f"=== {title} ({len(class_clusters)}){NEVER_APPLIED_SUFFIX if never_applied else ''} ===")
        for cluster in class_clusters:
            lines.extend(cluster_lines(cluster))
        lines.append("")

    return "\n".join(lines)


# --------------------------------------------------------------------------------------------
# Cross-class intersection deferral (final-review Critical, GH #95 follow-up)
#
# Two of the seven classes are computed independently but share rows in a way that makes their
# COMPOSITION lossy when both are applied from the same plan snapshot:
#
# (a) narrator-merge x edition-merge: narrator-merge REWRITES an edition_narrators row's
#     narrator_id (delete old pk, insert new) on whatever edition it happens to live on. If that
#     edition is a LOSER in some edition-merge group, the edition group's plan (computed against
#     the SAME pre-apply snapshot) still names the OLD (loser_edition_id, loser_narrator_id) pk
#     in its own repoint_narrators/delete_narrators. By the time edition-merge applies, narrator-
#     merge already ran (apply order: authors, narrators, editions, ...) and that old pk is gone
#     -> edition-merge's repoint/delete for it goes skipped_stale, and the NEW row (same edition,
#     survivor narrator) is never named by the edition group at all. Deleting the loser edition
#     then cascades that unnamed row away via Edition.narrators' `secondary=` relationship — a
#     link the reviewed plan promised to repoint is silently lost.
#
# (b) edition-merge x reading_history-dedup: edition-merge's OWN in-group collision logic can
#     plan "repoint row R (first-seen for a user+date), delete row R2 (collides against R's
#     date)" for an exact-duplicate reading_history pair living on the same loser edition. Class 4
#     (duplicate_reading_history) independently groups the IDENTICAL pair by its own
#     (user_id, edition_id, date_completed) key and may pick the opposite survivor. Applying both
#     from the same snapshot: edition-merge deletes R2 directly, then class 4 (unaware R was
#     already repointed elsewhere — it only does a stale `session.get` lookup, and repointing
#     doesn't remove the row) deletes R too. Both copies of the user's read event are lost.
#
# The fix: compute the intersections at PLAN time and drop the affected groups from the classes
# below, recording them under `deferred_intersections`. This is EXPECTED on intersecting data,
# not an error — the runbook's existing dry-run/apply LOOP re-plans after the intersecting class
# has already applied, so the intersection is gone and the deferred group applies cleanly on the
# next pass (two-pass convergence, proven in test_dedup_backfill.py's intersection tests).
# --------------------------------------------------------------------------------------------


def _defer_intersecting_groups(
    duplicate_narrators: list[ContributorMergeGroup],
    duplicate_editions: list[EditionMergeGroup],
    duplicate_reading_history: list[KeepDeleteGroup],
) -> tuple[list[EditionMergeGroup], list[KeepDeleteGroup], dict[str, list[dict]]]:
    """Returns (filtered_editions, filtered_reading_history, deferred_intersections). Never
    mutates the inputs — builds fresh lists."""
    deferred: dict[str, list[dict]] = {}

    # (a) narrator ids touched by ANY narrator-merge group (survivor + losers) — a loser edition
    # link involving any of these narrator ids may be REWRITTEN by narrator-merge before
    # edition-merge applies.
    narrator_ids_in_play: set[UUID] = set()
    for g in duplicate_narrators:
        narrator_ids_in_play.add(g.survivor_id)
        narrator_ids_in_play.update(g.loser_ids)

    filtered_editions: list[EditionMergeGroup] = []
    for eg in duplicate_editions:
        touched_narrator_ids = {nid for _eid, nid in eg.repoint_narrators} | {nid for _eid, nid in eg.delete_narrators}
        if touched_narrator_ids & narrator_ids_in_play:
            deferred.setdefault("duplicate_editions", []).append(
                {
                    "work_id": eg.work_id,
                    "survivor_id": eg.survivor_id,
                    "loser_ids": eg.loser_ids,
                    "reason": (
                        "narrator-merge touches a narrator id referenced by this edition group's "
                        "narrator repoints/deletes — deferred to avoid the narrator x edition "
                        "cascade-loss composition; re-plan after this apply pass."
                    ),
                }
            )
            continue
        filtered_editions.append(eg)

    # (b) reading_history ids this (already-filtered) set of edition groups will repoint/delete —
    # a class-4 group sharing any of those ids would independently delete a row edition-merge
    # already repointed/deleted from the SAME snapshot.
    rh_ids_touched_by_editions: set[UUID] = set()
    for eg in filtered_editions:
        rh_ids_touched_by_editions.update(eg.repoint_reading_history)
        rh_ids_touched_by_editions.update(eg.delete_reading_history)

    filtered_reading_history: list[KeepDeleteGroup] = []
    for rg in duplicate_reading_history:
        group_ids = {rg.survivor_id, *rg.loser_ids}
        if group_ids & rh_ids_touched_by_editions:
            deferred.setdefault("duplicate_reading_history", []).append(
                {
                    "survivor_id": rg.survivor_id,
                    "loser_ids": rg.loser_ids,
                    "detail": rg.detail,
                    "reason": (
                        "an edition-merge group's own reading_history repoint/delete already "
                        "covers a row in this group — deferred to avoid the edition x "
                        "reading_history double-delete composition; re-plan after this apply pass."
                    ),
                }
            )
            continue
        filtered_reading_history.append(rg)

    return filtered_editions, filtered_reading_history, deferred


# --------------------------------------------------------------------------------------------
# Top-level plan / apply
# --------------------------------------------------------------------------------------------


def plan_dedup(session: Session) -> DedupPlan:
    """READ ONLY. Computes every class against the CURRENT db state. See _plan_orphan_authors
    for why orphans are not simulated against not-yet-applied author merges.

    See _defer_intersecting_groups for why duplicate_editions and duplicate_reading_history are
    filtered against each other (and duplicate_narrators) before the plan is returned — two
    deterministic lossy compositions (narrator x edition cascade; edition x reading_history
    double-delete) are caught here and deferred rather than applied."""
    duplicate_narrators = _plan_narrators(session)
    duplicate_editions = _plan_editions(session)
    duplicate_reading_history = _plan_reading_history(session)

    duplicate_editions, duplicate_reading_history, deferred_intersections = _defer_intersecting_groups(
        duplicate_narrators, duplicate_editions, duplicate_reading_history
    )

    plan = DedupPlan(
        duplicate_authors=_plan_authors(session),
        duplicate_narrators=duplicate_narrators,
        duplicate_editions=duplicate_editions,
        duplicate_reading_history=duplicate_reading_history,
        duplicate_suggestions=_plan_suggestions(session),
        orphan_authors=_plan_orphan_authors(session),
        duplicate_works_report_only=_plan_duplicate_works(session),
        deferred_intersections=deferred_intersections,
    )
    # GH #72: style-tag operations for every row this plan deletes (empty before a7b8c9d0e1f2).
    for group in plan.duplicate_authors:
        group.style_tag_ops = style_tag_merge.plan_merges(session, Entity.AUTHOR, group.survivor_id, group.loser_ids)
    for group in plan.duplicate_narrators:
        group.style_tag_ops = style_tag_merge.plan_merges(session, Entity.NARRATOR, group.survivor_id, group.loser_ids)
    for group in plan.duplicate_editions:
        group.style_tag_ops = style_tag_merge.plan_merges(session, Entity.EDITION, group.survivor_id, group.loser_ids)
    plan.orphan_author_style_ops = style_tag_merge.plan_deletes(session, Entity.AUTHOR, plan.orphan_authors)
    return plan


def apply_dedup(session: Session, plan: DedupPlan) -> dict[str, int]:
    """Applies EXACTLY plan's ids — no re-derivation. Order: authors, narrators, editions,
    reading_history, suggestions, orphans. duplicate_works_report_only is NEVER applied.
    Rows that vanished between plan and apply are skipped and counted under skipped_stale.
    Rows that survived but weren't accounted for by the group's own plan (the
    _apply_edition_group / _apply_contributor_group belt-and-braces re-verify — see their
    docstrings) are counted separately under skipped_unsafe, distinct from skipped_stale.

    Raises:
        legacy_styles.LegacyStyleRowsError: Before anything is written, when a live legacy
            style row still references an author or narrator this plan deletes (see the
            module docstring).
    """
    legacy_styles.refuse_if_referenced(
        session,
        author_ids=[*(lid for g in plan.duplicate_authors for lid in g.loser_ids), *plan.orphan_authors],
        narrator_ids=[lid for g in plan.duplicate_narrators for lid in g.loser_ids],
    )
    result = {
        "duplicate_authors": 0,
        "duplicate_narrators": 0,
        "duplicate_editions": 0,
        "duplicate_reading_history": 0,
        "duplicate_suggestions": 0,
        "orphan_authors": 0,
        "skipped_stale": 0,
        "skipped_unsafe": 0,
    }

    for group in plan.duplicate_authors:
        stats = _apply_contributor_group(session, group, kind="author")
        result["duplicate_authors"] += stats["merged"]
        result["skipped_stale"] += stats["skipped_stale"]
        result["skipped_unsafe"] += stats["skipped_unsafe"]

    for group in plan.duplicate_narrators:
        stats = _apply_contributor_group(session, group, kind="narrator")
        result["duplicate_narrators"] += stats["merged"]
        result["skipped_stale"] += stats["skipped_stale"]
        result["skipped_unsafe"] += stats["skipped_unsafe"]

    for group in plan.duplicate_editions:
        stats = _apply_edition_group(session, group)
        result["duplicate_editions"] += stats["merged"]
        result["skipped_stale"] += stats["skipped_stale"]
        result["skipped_unsafe"] += stats["skipped_unsafe"]

    for group in plan.duplicate_reading_history:
        stats = _apply_keep_delete(session, ReadingHistory, group)
        result["duplicate_reading_history"] += stats["deleted"]
        result["skipped_stale"] += stats["skipped_stale"]

    for group in plan.duplicate_suggestions:
        stats = _apply_keep_delete(session, Suggestions, group, options=(_SUGGESTION_PRE_STATE,))
        result["duplicate_suggestions"] += stats["deleted"]
        result["skipped_stale"] += stats["skipped_stale"]

    orphan_stats = _apply_orphan_authors(session, plan.orphan_authors)
    result["orphan_authors"] += orphan_stats["deleted"]
    result["skipped_stale"] += orphan_stats["skipped_stale"]

    return result


# --------------------------------------------------------------------------------------------
# Apply-gate cross-check (#95 follow-up, Spec 2026-07-12): --apply must re-plan from scratch
# (live traffic may have created new duplicates since the operator's reviewed dry-run report),
# so apply cross-checks the FRESH plan's id set against the REVIEWED report's id set and
# refuses on any addition. plan_id_set/plan_delta are the pure (DB-free) half of that gate;
# scripts/clean_catalog.py owns parsing the report file and the refuse/re-report flow.
# --------------------------------------------------------------------------------------------

# The per-class keys used by both plan_id_set and the report's "== PLAN IDS ==" section — one
# source of truth so the report format and the gate's classes never drift apart.
PLAN_ID_SET_CLASSES = (
    "duplicate_authors",
    "duplicate_narrators",
    "duplicate_editions",
    "duplicate_reading_history",
    "duplicate_suggestions",
    "orphan_authors",
    "duplicate_works_report_only",
)


def plan_id_set(plan: DedupPlan) -> dict[str, set[str]]:
    """Every id the plan is 'about', per class, stringified AND TAGGED with the operation it
    belongs to — `merge:` for survivor+losers group identity, `repoint:` for a link/row being
    re-pointed onto a survivor, `delete:` for a link/row/id being deleted outright, `report:`
    for the never-applied duplicate_works_report_only class. The prefix is load-bearing, not
    cosmetic: without it, the SAME id appearing under a different operation (e.g. a row X that
    was `repoint:X` in the reviewed plan comes back as `delete:X` in the fresh plan — a
    concurrent write flipped which case applied) would diff as "unchanged" under a bare id
    comparison, because set-difference only sees the id, not what's about to happen to it. With
    the tag riding along as part of the token, a flip removes the old tagged token and adds a
    new one, so it surfaces as an addition in plan_delta and the existing refuse-on-addition
    policy catches it.

    Composite identifiers (e.g. a repoint's (loser_id, pk) pair) are stringified as
    `<op>:<tuple-repr>` rather than decomposed, so a link moving between two otherwise-unchanged
    ids still shows up as a new token in the delta. duplicate_works_report_only is included for
    a complete, honest diff even though apply_dedup never touches it.

    This is the DB-free half of the apply gate (Spec 2026-07-12 follow-up to #95): the CLI
    parses this same shape back out of a previously-written report and calls plan_delta to
    cross-check a fresh re-plan against what the operator actually reviewed. Tokens are opaque
    strings on both the write and read side — the report writer/parser never interprets the
    prefix, only carries it through unchanged."""
    out: dict[str, set[str]] = {name: set() for name in PLAN_ID_SET_CLASSES}

    for g in plan.duplicate_authors:
        s = out["duplicate_authors"]
        s.add(f"merge:{g.survivor_id}")
        s.update(f"merge:{lid}" for lid in g.loser_ids)
        s.update(f"repoint:{item}" for item in g.repoint_links)
        s.update(f"delete:{item}" for item in g.delete_links)
        s.update(op.token for op in g.style_tag_ops)

    for g in plan.duplicate_narrators:
        s = out["duplicate_narrators"]
        s.add(f"merge:{g.survivor_id}")
        s.update(f"merge:{lid}" for lid in g.loser_ids)
        s.update(f"repoint:{item}" for item in g.repoint_links)
        s.update(f"delete:{item}" for item in g.delete_links)
        s.update(op.token for op in g.style_tag_ops)

    for g in plan.duplicate_editions:
        s = out["duplicate_editions"]
        s.add(f"merge:{g.survivor_id}")
        s.update(f"merge:{lid}" for lid in g.loser_ids)
        s.update(f"repoint:{rh_id}" for rh_id in g.repoint_reading_history)
        s.update(f"delete:{rh_id}" for rh_id in g.delete_reading_history)
        s.update(f"repoint:{item}" for item in g.repoint_narrators)
        s.update(f"delete:{item}" for item in g.delete_narrators)
        s.update(op.token for op in g.style_tag_ops)

    for g in plan.duplicate_reading_history:
        s = out["duplicate_reading_history"]
        s.add(f"merge:{g.survivor_id}")
        s.update(f"delete:{lid}" for lid in g.loser_ids)

    for g in plan.duplicate_suggestions:
        s = out["duplicate_suggestions"]
        s.add(f"merge:{g.survivor_id}")
        s.update(f"delete:{lid}" for lid in g.loser_ids)

    out["orphan_authors"].update(f"delete:{aid}" for aid in plan.orphan_authors)
    out["orphan_authors"].update(op.token for op in plan.orphan_author_style_ops)

    for w in plan.duplicate_works_report_only:
        out["duplicate_works_report_only"].update(f"report:{wid}" for wid in w.work_ids)

    return out


def plan_delta(reviewed: dict[str, set[str]], fresh: DedupPlan) -> dict[str, set[str]]:
    """Per-class ids present in the FRESH plan but NOT in the REVIEWED id set (from the
    operator's approved report). Empty everywhere means fresh's id set is a subset of
    reviewed's — i.e. nothing new appeared since the operator looked at the report, and it is
    safe to apply the fresh plan (stale reviewed ids that vanished from fresh are fine; that's
    ordinary `skipped_stale` territory at apply time, not a plan drift)."""
    fresh_ids = plan_id_set(fresh)
    return {name: fresh_ids.get(name, set()) - reviewed.get(name, set()) for name in PLAN_ID_SET_CLASSES}


# A legacy author_styles / narrator_styles repoint or delete token, as the code before the
# retirement wrote it: `<op>:(loser_id, (loser_id, style_id, attribute_type))`. Structural, not
# a guess: a work_contributors pk is (work_id, author_id, role), so its FIRST element is a work
# id and never the loser; an edition_narrators pk is a pair, not a triple.
_UUID_REPR = r"UUID\('([0-9a-f-]{36})'\)"
_LEGACY_STYLE_TOKEN = re.compile(
    rf"^(?:repoint|delete):\({_UUID_REPR}, \({_UUID_REPR}, {_UUID_REPR}, (?:'.*'|\".*\")\)\)$"
)


def legacy_style_tokens(reviewed: dict[str, set[str]]) -> set[str]:
    """The legacy-style tokens in a reviewed id set, i.e. a report written before the legacy
    style tables were retired. A fresh plan never produces them, so plan_delta alone would
    accept such a report as "fresh ⊆ reviewed" while the reviewed plan promised to move or
    delete style rows the current code leaves alone; the CLI refuses the report instead."""
    found: set[str] = set()
    for class_name in ("duplicate_authors", "duplicate_narrators"):
        for token in reviewed.get(class_name, set()):
            match = _LEGACY_STYLE_TOKEN.match(token)
            if match and match.group(1) == match.group(2):
                found.add(token)
    return found


# --------------------------------------------------------------------------------------------
# Works-merge APPLY (H2, Spec 2026-07-14 "Merge composition" / "Gate" / item 6). Builds the
# actual merge composition on top of plan_works_merge's clusters (same module, same file, per
# the design spec — "extend etl/dedup_backfill.py... do NOT build a parallel tool").
#
# ONLY same_isbn / same_identity / lookup_rule / detected_duplicates clusters are ever composed.
# The report-only classes are STRUCTURALLY unreachable here: compose_cluster_merge and
# apply_works_merge only ever iterate WorksMergeClusters.same_isbn/.same_identity/.lookup_rule/
# .detected_duplicates (see applyable_works_merge_clusters below), never .fuzzy_report_only,
# .same_isbn_title_mismatch, .lookup_rule_conflict, .lookup_rule_other_label or
# .conflict_blocked. There is no code path that could reach them — the fields simply aren't in
# the iteration. A cluster the applyable classes built is moved OUT of those four fields, into
# .conflict_blocked, when it must not be merged (`plan_works_merge_clusters`).
#
# Deliverable 5 (spec item 5, stated here so nobody "fixes" it later): the availability cache
# (availability/overdrive.py's `availability_cache` table) and `user_libraries` are keyed by
# TITLE/AUTHOR STRINGS, not work ids — they have no FK to Work at all. A works-merge is
# deliberately silent about both: there is nothing to repoint, nothing to union, no row that
# could dangle. A survivor that keeps its title is looked up under the strings it had before.
# A survivor that TAKES a title (`survivor_title_plan`) is looked up under the new string from
# then on: the cache rows under its old title are simply not found again and expire (hours).
#
# The other thing keyed by a catalog title string: `suggestions.because_title`, a pitch's
# "because you loved X". It is matched to the reader's history by the lookup's title rule
# (`pitches.history_titles`), so a reason naming a title that the surviving work's final
# title does not match stops showing (no wrong book is named); one that differs from it only
# by what the rule sets aside (a series label, a kind label, an article, punctuation) keeps
# showing. Not rewritten here; each composition counts the former (`stale_pitch_reasons`),
# for its own titles only: an estimate, not a bound (`count_stale_pitch_reasons`).
#
# DISJOINTNESS PROOF (deliverable 2 — the deferred-intersections discipline, reasoned through
# rather than found empirically): after plan_works_merge_clusters' union-find, every cluster is a
# disjoint SET OF WORK IDS — no work id appears in two clusters (union-find guarantees this by
# construction: any pair that shares a work id gets unioned into the SAME cluster). Every row this
# composition touches via a SINGLE NOT-NULL foreign key (Edition.work_id, ReadingHistory.edition_id
# -> Edition.work_id transitively, Suggestions.work_id, WorkTrope.work_id,
# WorkContributor.work_id) hangs off exactly one work id, so it can only ever be "in play" for the
# ONE cluster containing that id.
#
# detected_duplicates is the one exception worth stating precisely rather than folding into the
# above: each row carries TWO work ids (work_id_a, work_id_b), not one — so "hangs off exactly one
# work id" does not literally hold for it. The argument for detected_duplicates is the EDGE
# argument instead: every detected_duplicates row (after self-pair filtering, see
# _dedupe_detected_duplicate_rows) becomes a union-find edge in plan_works_merge_clusters — ALL of
# it, not just the pairs reported under works_detected_duplicates (a pair's CLASS LABEL is only its
# strongest matching class for display purposes; the UNION still runs on every pair from every
# class, see the union-find loop above). So if a detected_duplicates row names (X, Y), X and Y are
# ALWAYS unioned into the SAME cluster by construction — its two endpoints necessarily co-cluster.
# There is no detected_duplicates row whose two work ids could land in two DIFFERENT clusters of
# the same plan; therefore a detected_duplicates row is still "owned" by exactly one cluster, just
# via an edge argument rather than a single-FK argument. (compose_cluster_merge's own detected_
# duplicates deletion step, further below, is intentionally MORE permissive than this proof
# requires — it deletes any row naming a loser on EITHER side even against a work id outside the
# row's own cluster, e.g. a stale detection — apply's session.get() null-check on an
# already-deleted row from a different cluster's pass makes that safe too, via skipped_stale.)
#
# Since work_ids sets are disjoint across clusters in one plan, a row belonging to work W (or, for
# detected_duplicates, a row whose edge co-clusters with W) can only ever be named by the ONE
# cluster that contains W — never by two different clusters in the same plan. This rules out the
# dedup_backfill 6.3 hazard (a row touched by two independently-computed classes from the same
# snapshot) BY CONSTRUCTION, not by scanning for overlaps after the fact.
#
# The one genuine cross-cluster collision surface the spec calls out is a UNIQUENESS constraint
# spanning rows from DIFFERENT works: uq_suggestions_active is (user_id, work_id) WHERE
# status='Suggested' — repointing a loser's suggestion onto ITS OWN cluster's survivor can collide
# with that survivor's own pre-existing active suggestion (handled in-cluster, below, as
# drop_duplicate_suggestion). That collision is always WITHIN one cluster (the loser and survivor
# are members of the same cluster, by definition of the repoint) — never across two clusters,
# because the colliding row (survivor's own suggestion) only becomes "in play" for whichever
# cluster its OWN work id belongs to. A genuine cross-cluster version of this (same user, active
# suggestion on the survivors of TWO DIFFERENT clusters, where those two survivor works are
# somehow the same book split into two separate clusters) cannot arise: if two works were the same
# book, detection would have paired them and union-find would have merged them into ONE cluster.
# So there is nothing to defer here — the deferred_intersections mechanism dedup_backfill needed
# (two INDEPENDENTLY-classed groups touching the same row) has no analogue in this composition,
# and this section documents that rather than building unused deferral plumbing. If a future
# detection class ever produces overlapping (non-disjoint) clusters, this proof breaks and a
# deferral mechanism would need to be added then — not before.
# --------------------------------------------------------------------------------------------


@dataclass
class WorkMergeComposition:
    """Every op one cluster's merge composition performs, in apply order. Built by
    compose_cluster_merge against CURRENT session state (read-only) — apply_works_merge executes
    exactly what this names, same "apply what was shown" discipline as apply_dedup."""

    cluster: WorksMergeCluster
    survivor_id: UUID
    loser_ids: list[UUID]

    # 1. Editions: whole-edition repoints (no format collision) vs merges (loser edition dropped,
    # its reading_history/edition_narrators repointed onto the survivor's same-format edition).
    repoint_edition_ids: list[UUID] = field(default_factory=list)
    merge_editions: list[EditionMergeGroup] = field(default_factory=list)
    dropped_duplicate_reads: int = 0

    # 2. Suggestions.
    repoint_suggestion_ids: list[UUID] = field(default_factory=list)
    drop_duplicate_suggestion_ids: list[UUID] = field(default_factory=list)

    # 2b. To Read entries (GH #160) — same rule as suggestions, on uq_to_read_active. All three
    # stay empty when the table does not exist yet. relink = (to_read id, suggestion id): an
    # entry that survives but points at a suggestion this merge drops is moved onto the
    # suggestion that is kept for that reader, so the FK never dangles.
    repoint_to_read_ids: list[UUID] = field(default_factory=list)
    drop_duplicate_to_read_ids: list[UUID] = field(default_factory=list)
    relink_to_read: list[tuple[UUID, UUID]] = field(default_factory=list)
    # Report-only subset of drop_duplicate_to_read_ids: dropped entries that were in 'reading'.
    # Dropping one discards the reader's format and start date (the survivor's entry wins as
    # it is), so the dry-run names them for the operator to weigh before approving.
    dropped_reading_to_read_ids: list[UUID] = field(default_factory=list)

    # 3. Trope links: union onto the survivor.
    copy_trope_links: list[tuple[UUID, UUID, float, str | None]] = field(default_factory=list)
    drop_trope_links: list[tuple[UUID, UUID]] = field(default_factory=list)

    # 4. Contributors: union by (author_id, role).
    copy_contributors: list[tuple[UUID, str]] = field(default_factory=list)
    drop_contributors: list[tuple[UUID, UUID, str]] = field(default_factory=list)
    malformed_author_candidates: list[UUID] = field(default_factory=list)

    # 5. detected_duplicates rows referencing ANY loser on either side — deleted before the losers.
    delete_detection_pairs: list[tuple[UUID, UUID]] = field(default_factory=list)

    # 5b. Style tags (GH #72): what happens to each loser work's tags and scout record (the
    # merged editions' are on their EditionMergeGroup), and the authors whose blended
    # profile is recomputed once the losers are gone. All empty before a7b8c9d0e1f2.
    style_tag_ops: list[StyleMergeOp] = field(default_factory=list)
    recompute_author_ids: list[UUID] = field(default_factory=list)

    # 5c. Series links (GH #300): each loser's link to a series moves to the survivor, is
    # dropped (the survivor has the series at that place), or replaces the survivor's link
    # that has no position. Empty before e1f2a3b4c5d6.
    series_link_ops: list[SeriesLinkOp] = field(default_factory=list)

    # 6. Loser Work rows, deleted last.
    delete_work_ids: list[UUID] = field(default_factory=list)

    # 7. The survivor's title (PR #303 review; `survivor_title_plan`): as it is, and the
    # labelled title it takes from a loser, or None when it keeps its own. Both are tokens.
    survivor_title: str | None = None
    retitle: str | None = None

    # Display only, never a token: how many pitches give as their reason ("because you loved
    # X", `suggestions.because_title`) a title of this cluster that the survivor's final title
    # does not match (`count_stale_pitch_reasons`). An estimate of the reasons that stop
    # showing, not a bound in either direction.
    stale_pitch_reasons: int = 0


def titles_leaving(cluster: WorksMergeCluster, final_title: str) -> list[str]:
    """The titles of the cluster's works that a pitch's reason can no longer be matched to a
    book by after the merge: those the survivor's final title is not, under the lookup's title
    rule (`two_phase.title_match`, the decision `pitches.history_titles` matches a reason to
    the reader's history with). Each once (case and whitespace aside), in the order of the
    works. A bare title and its series-labelled copy match, so that merge leaves none."""
    leaving: dict[str, str] = {}
    for title in cluster.titles:
        if _normalize(title) != _normalize(final_title) and two_phase.title_match(title, final_title) is None:
            leaving.setdefault(_normalize(title), title)
    return list(leaving.values())


def stale_pitch_reasons_select(titles: Iterable[str]) -> Select:
    """How many pitches name one of `titles` as their reason (`suggestions.because_title`,
    compared as the readers of that column compare it: case and whitespace aside). A count
    only: no reader, no pitch id."""
    wanted = sorted({_normalize(title) for title in titles})
    return (
        select(func.count())
        .select_from(Suggestions)
        .where(two_phase._normalized_col(Suggestions.because_title).in_(wanted))
    )


def count_stale_pitch_reasons(session: Session, cluster: WorksMergeCluster, final_title: str) -> int:
    """How many pitches give as their reason a title of `cluster` that its survivor's final
    title does not match (`titles_leaving`); no query when there is no such title.

    An estimate of the reasons that stop showing, not the number and not a bound (PR #306
    review: it was called an upper bound). Too high: it counts stored reasons by title across
    all readers and reads no reader's history; a reason was showing only for a reader who has
    that book, and it keeps showing for a reader who has another book its title matches. Too
    low: it looks at this cluster's titles only, and the title rule is not transitive. A
    reason "X: A Novel" that shows through a reader's bare "X" stops showing once "X" is
    merged into "X (S, #1)", and is not counted. No cross-cluster count is built for that.
    """
    leaving = titles_leaving(cluster, final_title)
    return (session.execute(stale_pitch_reasons_select(leaving)).scalar() or 0) if leaving else 0


def stale_pitch_reasons_line(count: int) -> str:
    """The plan's line for `WorkMergeComposition.stale_pitch_reasons`, the same in the terminal
    and in the report. It says what the number is and claims no bound
    (`count_stale_pitch_reasons`)."""
    return (
        f"pitch reasons (because_title) naming a title the surviving work's title will not match: {count} "
        "(an estimate of how many stop showing, not a bound: counted by title across all readers, and only for "
        "this cluster's titles)"
    )


def compose_cluster_merge(session: Session, cluster: WorksMergeCluster) -> WorkMergeComposition:
    """READ ONLY. Composes one cluster's merge — every op needed to fold cluster.work_ids onto
    cluster.survivor_id — against CURRENT session state. See the module-level disjointness proof
    above for why composing clusters independently (no cross-cluster deferral) is safe.

    Ordered exactly per the design spec: editions -> suggestions -> trope links ->
    contributors -> detected_duplicates -> Work rows -> the survivor's title. apply_works_merge
    executes in this order.

    Of the works themselves the survivor's columns are kept and the losers' dropped, with ONE
    exception (PR #303 review): a survivor whose title has no series label takes the one
    labelled title among the losers, unless its series links say it (`survivor_title_plan`). Nothing
    else of a loser's row is carried over."""
    survivor_id = cluster.survivor_id
    loser_ids = sorted((wid for wid in cluster.work_ids if wid != survivor_id), key=str)
    comp = WorkMergeComposition(cluster=cluster, survivor_id=survivor_id, loser_ids=loser_ids)
    # Series links (GH #300): step 5c of the apply, decided first because the title depends on them. The
    # survivor ends up in every series any of the cluster's works is in. A cluster whose works sit
    # at different positions of one series never gets here (`_why_not_applyable`).
    comp.series_link_ops = series_link_merge.plan_merges(session, survivor_id, loser_ids)
    links = _links_after_merge(session, survivor_id, loser_ids, comp.series_link_ops)
    comp.survivor_title, comp.retitle = survivor_title_plan(cluster, links)
    # `because_title` came with the same revision as `to_read` (e5f6a7b8c9d0): not read before it.
    if _has_to_read(session):
        comp.stale_pitch_reasons = count_stale_pitch_reasons(session, cluster, comp.retitle or comp.survivor_title)

    # --- 1. Editions -------------------------------------------------------------------------
    survivor_editions_by_fmt: dict[str, Edition] = {
        (e.format or ""): e for e in session.query(Edition).filter_by(work_id=survivor_id).order_by(Edition.id).all()
    }
    survivor_dates_by_edition_user: dict[UUID, dict[UUID, set]] = defaultdict(lambda: defaultdict(set))
    for survivor_edition in survivor_editions_by_fmt.values():
        for rh in (
            session.query(ReadingHistory).filter_by(edition_id=survivor_edition.id).order_by(ReadingHistory.id).all()
        ):
            survivor_dates_by_edition_user[survivor_edition.id][rh.user_id].add(rh.date_completed)
    survivor_narrators_by_edition: dict[UUID, set[UUID]] = {}
    for survivor_edition in survivor_editions_by_fmt.values():
        survivor_narrators_by_edition[survivor_edition.id] = {
            row.narrator_id
            for row in session.execute(
                select(edition_narrators.c.narrator_id)
                .where(edition_narrators.c.edition_id == survivor_edition.id)
                .order_by(edition_narrators.c.narrator_id)
            ).all()
        }

    for loser_id in loser_ids:
        for loser_edition in session.query(Edition).filter_by(work_id=loser_id).order_by(Edition.id).all():
            fmt_key = loser_edition.format or ""
            collision = survivor_editions_by_fmt.get(fmt_key)
            if collision is None:
                # No same-format edition on the survivor yet -> whole-edition repoint. Register
                # it as the survivor's edition for this format so a SECOND loser edition of the
                # same format (rare but possible across a 3+-work cluster) merges into THIS one
                # rather than repointing independently, per the module's collision handling.
                comp.repoint_edition_ids.append(loser_edition.id)
                survivor_editions_by_fmt[fmt_key] = loser_edition
                dates_by_user: dict[UUID, set] = defaultdict(set)
                for rh in session.query(ReadingHistory).filter_by(edition_id=loser_edition.id).all():
                    dates_by_user[rh.user_id].add(rh.date_completed)
                survivor_dates_by_edition_user[loser_edition.id] = dates_by_user
                survivor_narrators_by_edition[loser_edition.id] = {
                    row.narrator_id
                    for row in session.execute(
                        select(edition_narrators.c.narrator_id).where(
                            edition_narrators.c.edition_id == loser_edition.id
                        )
                    ).all()
                }
                continue

            # uq_editions_work_format collision: keep the survivor's (or the first-registered)
            # edition, merge the loser edition's reading_history + edition_narrators onto it.
            merge_group = next((mg for mg in comp.merge_editions if mg.survivor_id == collision.id), None)
            if merge_group is None:
                merge_group = EditionMergeGroup(
                    survivor_id=collision.id, work_id=survivor_id, fmt=fmt_key or None, loser_ids=[]
                )
                comp.merge_editions.append(merge_group)
            merge_group.loser_ids.append(loser_edition.id)

            dates_by_user = survivor_dates_by_edition_user[collision.id]
            for rh in (
                session.query(ReadingHistory).filter_by(edition_id=loser_edition.id).order_by(ReadingHistory.id).all()
            ):
                if rh.date_completed in dates_by_user.get(rh.user_id, set()):
                    merge_group.delete_reading_history.append(rh.id)
                    comp.dropped_duplicate_reads += 1
                else:
                    merge_group.repoint_reading_history.append(rh.id)
                    dates_by_user.setdefault(rh.user_id, set()).add(rh.date_completed)

            narrator_ids = survivor_narrators_by_edition.setdefault(collision.id, set())
            for row in session.execute(
                select(edition_narrators.c.narrator_id)
                .where(edition_narrators.c.edition_id == loser_edition.id)
                .order_by(edition_narrators.c.narrator_id)
            ).all():
                nid = row.narrator_id
                if nid in narrator_ids:
                    merge_group.delete_narrators.append((loser_edition.id, nid))
                else:
                    merge_group.repoint_narrators.append((loser_edition.id, nid))
                    narrator_ids.add(nid)

    # --- 2. Suggestions ------------------------------------------------------------------------
    # user -> the active suggestion that ends up on the survivor for them (the survivor's own,
    # or the first loser suggestion repointed onto it).
    kept_active_suggestion: dict[UUID, UUID] = {
        s.user_id: s.id
        for s in session.query(Suggestions)
        .options(_SUGGESTION_PRE_STATE)
        .filter_by(work_id=survivor_id, status="Suggested")
        .order_by(Suggestions.id)
        .all()
    }
    dropped_suggestion_user: dict[UUID, UUID] = {}
    for loser_id in loser_ids:
        for s in (
            session.query(Suggestions)
            .options(_SUGGESTION_PRE_STATE)
            .filter_by(work_id=loser_id, status="Suggested")
            .order_by(Suggestions.id)
            .all()
        ):
            if s.user_id in kept_active_suggestion:
                comp.drop_duplicate_suggestion_ids.append(s.id)
                dropped_suggestion_user[s.id] = s.user_id
            else:
                comp.repoint_suggestion_ids.append(s.id)
                kept_active_suggestion[s.user_id] = s.id
        # Non-'Suggested' (Accepted/Rejected/etc.) suggestions carry no active-uniqueness
        # constraint — always repoint, never drop.
        for s in (
            session.query(Suggestions)
            .options(_SUGGESTION_PRE_STATE)
            .filter(Suggestions.work_id == loser_id, Suggestions.status != "Suggested")
            .order_by(Suggestions.id)
            .all()
        ):
            comp.repoint_suggestion_ids.append(s.id)

    # --- 2b. To Read entries (GH #160) ---------------------------------------------------------
    # Mirrors the suggestions rule on uq_to_read_active ((user_id, work_id) WHERE state IN
    # ('saved','reading')): a loser's ACTIVE entry is dropped when that reader already has an
    # active entry on the survivor, otherwise repointed; resolved entries ('finished',
    # 'removed') carry no uniqueness and are always repointed. State is a NOT NULL column
    # under a CHECK constraint — a structural distinguisher, not a sometimes-populated one.
    if _has_to_read(session):
        users_active_on_survivor = set(
            session.execute(
                select(_TO_READ.c.user_id)
                .where(_TO_READ.c.work_id == survivor_id, _TO_READ.c.state.in_(_TO_READ_ACTIVE))
                .order_by(_TO_READ.c.id)
            ).scalars()
        )
        for loser_id in loser_ids:
            for entry_id, user_id, state in session.execute(
                select(_TO_READ.c.id, _TO_READ.c.user_id, _TO_READ.c.state)
                .where(_TO_READ.c.work_id == loser_id)
                .order_by(_TO_READ.c.id)
            ).all():
                if state in _TO_READ_ACTIVE and user_id in users_active_on_survivor:
                    comp.drop_duplicate_to_read_ids.append(entry_id)
                    if state == "reading":
                        comp.dropped_reading_to_read_ids.append(entry_id)
                    continue
                comp.repoint_to_read_ids.append(entry_id)
                if state in _TO_READ_ACTIVE:
                    users_active_on_survivor.add(user_id)
        if dropped_suggestion_user:
            dropped_entries = set(comp.drop_duplicate_to_read_ids)
            for entry_id, suggestion_id in session.execute(
                select(_TO_READ.c.id, _TO_READ.c.suggestion_id)
                .where(_TO_READ.c.suggestion_id.in_(list(dropped_suggestion_user)))
                .order_by(_TO_READ.c.id)
            ).all():
                if entry_id not in dropped_entries:
                    kept = kept_active_suggestion[dropped_suggestion_user[suggestion_id]]
                    comp.relink_to_read.append((entry_id, kept))

    # --- 3. Trope links: union ------------------------------------------------------------------
    survivor_trope_ids = {
        wt.trope_id for wt in session.query(WorkTrope).filter_by(work_id=survivor_id).order_by(WorkTrope.trope_id).all()
    }
    for loser_id in loser_ids:
        for wt in session.query(WorkTrope).filter_by(work_id=loser_id).order_by(WorkTrope.trope_id).all():
            if wt.trope_id in survivor_trope_ids:
                comp.drop_trope_links.append((loser_id, wt.trope_id))
            else:
                comp.copy_trope_links.append((loser_id, wt.trope_id, wt.relevance_score, wt.justification))
                survivor_trope_ids.add(wt.trope_id)

    # --- 4. Contributors: union by (author_id, role) --------------------------------------------
    # Author names joined in one query per work (Gemini review, #144) — the previous
    # per-contributor session.get(Author, ...) was an N+1.
    survivor_contributors = (
        session.query(WorkContributor.author_id, WorkContributor.role, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .filter(WorkContributor.work_id == survivor_id)
        .order_by(WorkContributor.author_id, WorkContributor.role)
        .all()
    )
    survivor_keys = {(author_id, role) for author_id, role, _name in survivor_contributors}
    survivor_names_by_role: dict[str, set[str]] = defaultdict(set)
    for _author_id, role, name in survivor_contributors:
        survivor_names_by_role[role].add(name.strip().casefold())

    for loser_id in loser_ids:
        for author_id, role, name in (
            session.query(WorkContributor.author_id, WorkContributor.role, Author.name)
            .join(Author, Author.id == WorkContributor.author_id)
            .filter(WorkContributor.work_id == loser_id)
            .order_by(WorkContributor.author_id, WorkContributor.role)
            .all()
        ):
            key = (author_id, role)
            if key in survivor_keys:
                comp.drop_contributors.append((loser_id, author_id, role))
                continue
            name_cf = name.strip().casefold()
            if name_cf in survivor_names_by_role.get(role, set()):
                # A DIFFERENT Author row already on the survivor case-folds equal (the #142
                # malformed-comma-joined-author shape) — report, never mutate an Author here.
                comp.malformed_author_candidates.append(author_id)
                continue
            comp.copy_contributors.append((author_id, role))
            survivor_keys.add(key)
            survivor_names_by_role[role].add(name_cf)

    # --- 5. detected_duplicates: delete every row referencing ANY loser on either side. Not
    # restricted to rows where BOTH sides are cluster members: a loser could in principle be
    # named in a detection row against a work id outside this cluster (e.g. a stale detection
    # from before this cluster's shape settled) — the spec is unconditional ("delete ALL rows
    # referencing any loser on EITHER side"), since the FKs fail loud on a dangling reference
    # once the loser Work row is deleted below, and a dangling detection is never valid to keep.
    loser_id_set = set(loser_ids)
    for row in session.query(DetectedDuplicate.work_id_a, DetectedDuplicate.work_id_b).all():
        a, b = row
        if a in loser_id_set or b in loser_id_set:
            comp.delete_detection_pairs.append((a, b))

    # --- 5b. Style tags (GH #72) -------------------------------------------------------------------
    # The survivor keeps its own tags; with none it takes the first loser's that has some.
    # Same rule per merged edition. A blend depends on the works' tags and on who their
    # authors are, so the authors of every work in a cluster that holds a tag are recomputed.
    comp.style_tag_ops = style_tag_merge.plan_merges(session, Entity.WORK, survivor_id, loser_ids)
    for merge_group in comp.merge_editions:
        merge_group.style_tag_ops = style_tag_merge.plan_merges(
            session, Entity.EDITION, merge_group.survivor_id, merge_group.loser_ids
        )
    if style_tag_merge.works_hold_tags(session, [survivor_id, *loser_ids]):
        comp.recompute_author_ids = style_tag_merge.authors_of_works(session, [survivor_id, *loser_ids])

    # --- 6. Loser Work rows, last -----------------------------------------------------------------
    comp.delete_work_ids = list(loser_ids)

    return comp


def applyable_works_merge_clusters(clusters: WorksMergeClusters) -> list[WorksMergeCluster]:
    """The ONLY clusters compose_cluster_merge/apply_works_merge ever iterate — same_isbn,
    same_identity, lookup_rule, detected_duplicates, in that (evidence-strongest-first) order.
    The six report-only classes (same_isbn_title_mismatch, lookup_rule_conflict,
    lookup_rule_other_label, conflict_blocked, same_series_position, fuzzy_report_only) are NEVER
    included: this is the single choke point that keeps every one of them structurally unreachable by apply (see
    the module comment above compose_cluster_merge) — every caller (plan_works_merge_apply,
    apply_works_merge, the token/report functions below) goes through this function rather than
    reading WorksMergeClusters' fields directly, so "never apply report-only" is enforced in
    exactly one place."""
    return [*clusters.same_isbn, *clusters.same_identity, *clusters.lookup_rule, *clusters.detected_duplicates]


def plan_works_merge_apply(session: Session) -> list[WorkMergeComposition]:
    """READ ONLY. Detects clusters fresh (plan_works_merge) and composes each applyable one
    (applyable_works_merge_clusters) against CURRENT session state. This is what both the
    dry-run report and apply_works_merge's fresh re-plan call — always the same function, so
    "what dry-run showed" and "what a fresh re-plan sees" are computed identically."""
    clusters = plan_works_merge(session)
    return [compose_cluster_merge(session, cluster) for cluster in applyable_works_merge_clusters(clusters)]


# --------------------------------------------------------------------------------------------
# Op-tagged tokens (mirrors plan_id_set / fallback_repair.plan_tokens EXACTLY — see plan_id_set's
# docstring for why the op-tag is load-bearing: an operation FLIP on the same id between the
# reviewed report and a fresh apply-time re-plan must show up as a NEW token, not an unchanged
# bare id, so plan_delta's refuse-on-addition catches it.
# --------------------------------------------------------------------------------------------

WORKS_MERGE_OPS = (
    "repoint_edition",
    "merge_edition",
    "repoint_read",
    "drop_duplicate_read",
    "repoint_narrator",
    "drop_narrator",
    "repoint_suggestion",
    "drop_duplicate_suggestion",
    "repoint_to_read",
    "drop_duplicate_to_read",
    "relink_to_read",
    "copy_link",
    "drop_link",
    "copy_contributor",
    "drop_contributor",
    "delete_detection",
    "move_style_tags",
    "drop_style_tags",
    "recompute_author_profile",
    "move_series_link",
    "drop_series_link",
    "replace_series_link",
    "delete_work",
    "retitle_survivor",
)


def works_merge_tokens(compositions: list[WorkMergeComposition]) -> set[str]:
    """Every op every composition performs, as one flat set of opaque `<op>:<...>` tokens — one
    set (not per-class, unlike plan_id_set/fallback_repair's PLAN_*_CLASSES) since this gate has
    a single applyable action surface, not several independently-reviewable classes. Composite
    identifiers stringify as `<op>:<tuple-repr>`, same convention as plan_id_set."""
    tokens: set[str] = set()
    for comp in compositions:
        tokens.add(f"merge_cluster:{comp.survivor_id}:{sorted(str(x) for x in comp.loser_ids)}")
        tokens.update(f"repoint_edition:{eid}" for eid in comp.repoint_edition_ids)
        for mg in comp.merge_editions:
            tokens.add(f"merge_edition:{(mg.survivor_id, sorted(str(x) for x in mg.loser_ids))}")
            tokens.update(f"repoint_read:{rh_id}" for rh_id in mg.repoint_reading_history)
            tokens.update(f"drop_duplicate_read:{rh_id}" for rh_id in mg.delete_reading_history)
            tokens.update(f"repoint_narrator:{item}" for item in mg.repoint_narrators)
            tokens.update(f"drop_narrator:{item}" for item in mg.delete_narrators)
            tokens.update(op.token for op in mg.style_tag_ops)
        tokens.update(f"repoint_suggestion:{sid}" for sid in comp.repoint_suggestion_ids)
        tokens.update(f"drop_duplicate_suggestion:{sid}" for sid in comp.drop_duplicate_suggestion_ids)
        tokens.update(f"repoint_to_read:{tid}" for tid in comp.repoint_to_read_ids)
        tokens.update(f"drop_duplicate_to_read:{tid}" for tid in comp.drop_duplicate_to_read_ids)
        tokens.update(f"relink_to_read:{item}" for item in comp.relink_to_read)
        tokens.update(f"copy_link:trope:{item}" for item in comp.copy_trope_links)
        tokens.update(f"drop_link:trope:{item}" for item in comp.drop_trope_links)
        tokens.update(f"copy_contributor:{(comp.survivor_id, item)}" for item in comp.copy_contributors)
        tokens.update(f"drop_contributor:{item}" for item in comp.drop_contributors)
        tokens.update(f"delete_detection:{item}" for item in comp.delete_detection_pairs)
        tokens.update(op.token for op in comp.style_tag_ops)
        tokens.update(f"recompute_author_profile:{aid}" for aid in comp.recompute_author_ids)
        tokens.update(op.token for op in comp.series_link_ops)
        tokens.update(f"delete_work:{wid}" for wid in comp.delete_work_ids)
        # The title the survivor ends with is always a token, taken or kept, and carries the
        # title it has now: a title changed between the dry run and the apply (the survivor's,
        # or the loser's it would take) is a token nobody reviewed, whichever way it changed.
        if comp.retitle is not None:
            tokens.add(f"retitle_survivor:{(comp.survivor_id, comp.survivor_title, comp.retitle)}")
        elif comp.survivor_title is not None:
            tokens.add(f"keep_title:{(comp.survivor_id, comp.survivor_title)}")
    return tokens


def works_merge_delta(reviewed: set[str], fresh_compositions: list[WorkMergeComposition]) -> set[str]:
    """Tokens present in the FRESH compositions but NOT in the REVIEWED token set. Empty means
    fresh is a subset of reviewed — safe to apply. Mirrors plan_delta/fallback_repair.plan_delta,
    single flat set instead of per-class since works_merge_tokens is single-set (see its
    docstring)."""
    return works_merge_tokens(fresh_compositions) - reviewed


# --------------------------------------------------------------------------------------------
# Report: human-readable cluster sections (reuses render_works_merge_report's per-cluster
# rendering) + the machine-readable token block + fail-closed END-marker parser. Mirrors
# fallback_repair.write_report/parse_report EXACTLY.
# --------------------------------------------------------------------------------------------


# The token block's markers carry the version of the plan's shape. A report and the code that
# applies it must be the same version (PR #303 review): a plan from other code holds other
# tokens, and an apply from before `retitle_survivor` existed, given a report that holds it,
# would merge without it, because only tokens MISSING from the report refuse. That older apply
# looks for the unversioned marker and refuses a report that does not have it; this code
# refuses a report that has it. Bump the number whenever the set of operations changes.
# v3 (GH #300): the series-link operations. A v2 report plans a merge that would leave a
# loser's series links behind (the delete of the work would then fail on its foreign key).
PLAN_TOKENS_START = "== PLAN TOKENS v3 =="
PLAN_TOKENS_END = "== END PLAN TOKENS v3 =="
_OLDER_PLAN_TOKENS_START = re.compile(r"== PLAN TOKENS(?: v[12])? ==")


def render_works_merge_apply_report(
    clusters: WorksMergeClusters, compositions: list[WorkMergeComposition], *, db_target: str | None = None
) -> str:
    """Human-readable cluster sections (H1's render_works_merge_report) PLUS a per-composition
    op summary PLUS the machine-readable token block (`PLAN_TOKENS_START`) apply_works_merge's drift
    gate cross-checks a fresh re-plan against. fuzzy_report_only is rendered same as before
    (never-applied marker) — it is NEVER part of `compositions` (see
    applyable_works_merge_clusters), so it never appears in the token block."""
    lines: list[str] = [render_works_merge_report(clusters, db_target=db_target), ""]

    lines.append("=== apply composition (per applyable cluster) ===")
    for comp in compositions:
        lines.append(f"  cluster survivor={comp.survivor_id}  losers={comp.loser_ids}")
        if comp.retitle is not None:
            lines.append(f"    survivor takes title {comp.retitle!r} (was {comp.survivor_title!r})")
        elif comp.survivor_title is not None:
            lines.append(f"    survivor keeps title {comp.survivor_title!r}")
        if comp.stale_pitch_reasons:
            lines.append(f"    {stale_pitch_reasons_line(comp.stale_pitch_reasons)}")
        lines.append(
            f"    repoint_editions={comp.repoint_edition_ids}  "
            f"merge_editions={len(comp.merge_editions)}  dropped_duplicate_reads={comp.dropped_duplicate_reads}"
        )
        lines.append(
            f"    repoint_suggestions={comp.repoint_suggestion_ids}  "
            f"drop_duplicate_suggestions={comp.drop_duplicate_suggestion_ids}"
        )
        lines.append(
            f"    repoint_to_read={comp.repoint_to_read_ids}  "
            f"drop_duplicate_to_read={comp.drop_duplicate_to_read_ids}  "
            f"relink_to_read={comp.relink_to_read}"
        )
        if comp.dropped_reading_to_read_ids:
            lines.append(
                f"    NOTE dropped To Read entries that are IN PROGRESS={comp.dropped_reading_to_read_ids}  "
                "(the reader's format and start date go with them; their entry on the survivor is kept as it is)"
            )
        lines.append(
            f"    copy_trope_links={len(comp.copy_trope_links)}  drop_trope_links={len(comp.drop_trope_links)}"
        )
        lines.append(f"    copy_contributors={comp.copy_contributors}  drop_contributors={comp.drop_contributors}")
        if comp.malformed_author_candidates:
            lines.append(
                f"    malformed_author_candidates={comp.malformed_author_candidates}  "
                "(report-only — no author mutation)"
            )
        lines.append(f"    delete_detection_pairs={comp.delete_detection_pairs}")
        style_ops = [*comp.style_tag_ops, *(op for mg in comp.merge_editions for op in mg.style_tag_ops)]
        for op in style_ops:
            lines.append(f"    {op.describe()}")
        if comp.recompute_author_ids:
            lines.append(f"    recompute_author_profiles={comp.recompute_author_ids}")
        for op in comp.series_link_ops:
            lines.append(f"    {op.describe()}")
        lines.append(f"    delete_work_ids={comp.delete_work_ids}")
    lines.append("")

    lines.append(PLAN_TOKENS_START)
    tokens = sorted(works_merge_tokens(compositions))
    lines.append(f"[works_merge] {len(tokens)}")
    lines.extend(tokens)
    lines.append(PLAN_TOKENS_END)
    lines.append("")

    return "\n".join(lines)


def write_works_merge_apply_report(
    clusters: WorksMergeClusters,
    compositions: list[WorkMergeComposition],
    reports_dir: Path | None = None,
    db_target: str | None = None,
) -> Path:
    """Persists render_works_merge_apply_report to data/reports/works-merge-<UTC>.txt —
    SAME filename prefix as H1's planning-only report (_write_works_merge_report in
    scripts/clean_catalog.py), since this supersedes it as the operator-facing artifact once
    apply exists; microsecond timestamp keeps a dry-run's write and an apply's fresh-plan write
    from colliding on the same path (mirrors _write_dedup_report's collision-avoidance
    reasoning)."""
    reports_dir = reports_dir or Path("data/reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    ts = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond:06d}Z"
    path = reports_dir / f"works-merge-{ts}.txt"
    path.write_text(render_works_merge_apply_report(clusters, compositions, db_target=db_target), encoding="utf-8")
    return path


_LEGACY_WORK_STYLE_TOKEN_PREFIXES = ("copy_link:style:", "drop_link:style:")


def parse_works_merge_report(report_text: str) -> set[str]:
    """Parse the token block (`PLAN_TOKENS_START`) back into the flat token set works_merge_tokens
    produces. Fail-closed (mirrors fallback_repair.parse_report EXACTLY): raises ValueError if
    the start marker is missing, if the END marker is missing (truncated report), if a
    class-header-shaped line (`[...]`) doesn't actually parse as one, or if the report carries
    legacy style-link tokens (written before the legacy style tables were retired)."""
    lines = report_text.splitlines()
    try:
        start = lines.index(PLAN_TOKENS_START)
    except ValueError as exc:
        if any(_OLDER_PLAN_TOKENS_START.fullmatch(line) for line in lines):
            raise ValueError(
                "report was written by an older version of this tool: its plan does not hold the operations "
                "this version applies. Run a new --merge-works dry run with this code and review that report."
            ) from exc
        raise ValueError(f"report has no '{PLAN_TOKENS_START}' section — not a works-merge apply report") from exc

    try:
        end = lines.index(PLAN_TOKENS_END, start + 1)
    except ValueError as exc:
        raise ValueError(f"report has no '{PLAN_TOKENS_END}' terminator — truncated or corrupt report") from exc

    out: set[str] = set()
    for line in lines[start + 1 : end]:
        if line.startswith("["):
            if "]" not in line:
                raise ValueError(f"malformed class-header line in PLAN TOKENS block: {line!r}")
            continue
        if line:
            out.add(line)
    # A report from before the legacy style tables were retired promised to copy or drop
    # work_styles rows; the fresh plan never does, so the drift gate alone would let it through.
    legacy = sorted(token for token in out if token.startswith(_LEGACY_WORK_STYLE_TOKEN_PREFIXES))
    if legacy:
        raise ValueError(
            f"report carries {len(legacy)} legacy style-link token(s) (e.g. {legacy[0]}): it was written before "
            "the legacy style tables were retired and plans work it no longer does. Run a new --merge-works "
            "dry run and review that report."
        )
    return out


# --------------------------------------------------------------------------------------------
# Apply — THE USER GATE (mirrors fallback_repair.apply_fallback_repair / apply_dedup exactly)
# --------------------------------------------------------------------------------------------


class WorksMergeDriftError(ValueError):
    """Raised instead of a bare ValueError when apply_works_merge's fresh re-plan drifted from
    the reviewed report — mirrors FallbackRepairDriftError exactly. Carries the offending delta
    TOKENS (not just a count) and the path of a fresh report written from the drifted
    compositions, ready for immediate re-review."""

    def __init__(self, delta: set[str], fresh_report_path: Path):
        self.delta = delta
        self.fresh_report_path = fresh_report_path
        super().__init__(
            f"REFUSING apply_works_merge: fresh plan drifted from the reviewed report (+{len(delta)} new "
            f"token(s)). A fresh report was written to {fresh_report_path} — re-review it before re-applying."
        )


class WorksMergeStaleTitleError(ValueError):
    """A survivor that is to take a title no longer has the title the plan saw. Raised before
    the first write of the apply; were it found later, the merge would be done and the label
    gone."""


def _refuse_stale_titles(session: Session, compositions: list[WorkMergeComposition]) -> None:
    """Read every retitled survivor's title again, in front of the first write."""
    planned = {comp.survivor_id: comp.survivor_title for comp in compositions if comp.retitle is not None}
    if not planned:
        return
    now = dict(session.execute(select(Work.id, Work.title).where(Work.id.in_(list(planned)))).all())
    for survivor_id, title in planned.items():
        if survivor_id in now and now[survivor_id] != title:
            raise WorksMergeStaleTitleError(
                f"REFUSING apply_works_merge: work {survivor_id} was planned to take a series label onto "
                f"{title!r} and is now titled {now[survivor_id]!r}. Nothing was changed. Run a new "
                "--merge-works dry run and review that report."
            )


class LoserHoldsAlternativeTitlesError(ValueError):
    """A work the merge would delete holds alternative titles (GH #373, ADR-136). Its foreign key has no ON DELETE
    action, so the delete would fail; slice 3 moves the titles to the survivor. Until then the merge refuses."""


def refuse_if_losers_hold_alternative_titles(session: Session, compositions: Sequence[WorkMergeComposition]) -> None:
    """Refuse, before anything is written, when a work the merge would delete holds an alternative title. Asks
    nothing before migration b4c5d6e7f8a9 (`alternative_titles.readable`), and reads two named columns: the merge
    runs against databases from before it, and never entity-loads that table.

    Raises:
        LoserHoldsAlternativeTitlesError: Naming each such work and its titles.
    """
    losers = sorted({wid for comp in compositions for wid in comp.delete_work_ids}, key=str)
    if not losers or not alternative_titles.readable(session):
        return
    held: dict[UUID, list[str]] = defaultdict(list)
    for work_id, title in session.execute(alternative_titles.of_works_select(losers)).all():
        held[work_id].append(title)
    if held:
        listed = "; ".join(
            f"work {work_id} ({', '.join(repr(t) for t in sorted(titles))})"
            for work_id, titles in sorted(held.items(), key=lambda i: str(i[0]))
        )
        raise LoserHoldsAlternativeTitlesError(
            f"REFUSING the works merge: a work it would delete holds alternative titles: {listed}. Nothing was "
            "changed. Moving them to the survivor is GH #373 slice 3; until then leave this pair, or undo the report "
            "that added the titles (scripts/retitle_works.py --undo) and run this again."
        )


def apply_works_merge(session: Session, reviewed_report_path: Path) -> dict[str, int]:
    """--merge-works-apply is a SEPARATE invocation from the reviewed --merge-works dry-run.
    Re-plans FRESH (plan_works_merge_apply — same function the dry-run report was built from)
    and REFUSES (raises WorksMergeDriftError, no partial writes — nothing is flushed before the
    drift check completes) if the fresh token set contains ANY token absent from the reviewed
    set — including an operation flip on the same id (op-tagged tokens, see works_merge_tokens).
    fresh ⊆ reviewed is fine (skipped_stale territory, reported not refused).

    Executes ALL applyable clusters' compositions in ONE transaction, in per-cluster order
    (editions -> to_read -> suggestions -> links -> contributors -> detected_duplicates -> Work
    deletes -> the survivor's title),
    matching the design spec's ordered steps. A survivor that is to take a title is checked in
    front of the first write to still have the title the plan saw (`_refuse_stale_titles`).
    The authors' blended profiles are recomputed after the last cluster, each author once, so
    the count returned for them is the number of `recompute_author_profile:` tokens the fresh
    plan holds (less an author whose row is gone, or whose every cluster was skipped as stale).
    Every row lookup re-verifies against the session
    at apply time (session.get) and anything vanished since the fresh plan was composed a moment
    ago is counted under skipped_stale rather than raising — the ordinary "apply what was shown,
    tolerate the sub-second race" discipline every other gated tool in this module follows.

    fuzzy_report_only clusters are never in `fresh_compositions` at all (applyable_works_merge_
    clusters) — the structural exclusion holds through this gate by construction, not by a
    runtime check here."""
    reviewed_tokens = parse_works_merge_report(Path(reviewed_report_path).read_text(encoding="utf-8"))

    fresh_clusters = plan_works_merge(session)
    fresh_compositions = [
        compose_cluster_merge(session, cluster) for cluster in applyable_works_merge_clusters(fresh_clusters)
    ]
    fresh_tokens = works_merge_tokens(fresh_compositions)
    delta = fresh_tokens - reviewed_tokens
    if delta:
        fresh_report_path = write_works_merge_apply_report(fresh_clusters, fresh_compositions)
        raise WorksMergeDriftError(delta, fresh_report_path)

    shrinkage = len(reviewed_tokens - fresh_tokens)
    _refuse_stale_titles(session, fresh_compositions)

    # Before the first write: a live legacy style row on a loser work refuses the whole apply
    # (see the module docstring).
    legacy_styles.refuse_if_referenced(
        session, work_ids=[wid for comp in fresh_compositions for wid in comp.delete_work_ids]
    )
    refuse_if_losers_hold_alternative_titles(session, fresh_compositions)

    # Orphan-author pointer (deliverable 1.6): every author id linked to ANY loser Work in this
    # apply, gathered NOW — before any loser Work row (and its cascaded WorkContributor rows)
    # gets deleted below. Re-checked AFTER the whole apply completes using the SAME structural
    # predicate _plan_orphan_authors uses (zero work_contributors), scoped
    # to just this apply's own candidates rather than a full-catalog scan — this is a POINTER for
    # the operator, not a delete: actual removal stays the existing --dedup-for-constraints
    # dry-run/apply loop's job (never mutate an Author here).
    candidate_author_ids: set[UUID] = set()
    for comp in fresh_compositions:
        if not comp.loser_ids:
            continue
        candidate_author_ids.update(
            row.author_id
            for row in session.query(WorkContributor.author_id)
            .filter(WorkContributor.work_id.in_(comp.loser_ids))
            .all()
        )

    result = {
        "repoint_edition": 0,
        "merge_edition": 0,
        "repoint_read": 0,
        "drop_duplicate_read": 0,
        "repoint_narrator": 0,
        "drop_narrator": 0,
        "repoint_suggestion": 0,
        "drop_duplicate_suggestion": 0,
        "repoint_to_read": 0,
        "drop_duplicate_to_read": 0,
        "relink_to_read": 0,
        "copy_link": 0,
        "drop_link": 0,
        "copy_contributor": 0,
        "drop_contributor": 0,
        "delete_detection": 0,
        "move_style_tags": 0,
        "drop_style_tags": 0,
        "recompute_author_profile": 0,
        "move_series_link": 0,
        "drop_series_link": 0,
        "replace_series_link": 0,
        "delete_work": 0,
        "retitle_survivor": 0,
        "skipped_stale": shrinkage,
        "orphaned_authors_pointer": 0,
    }

    # Authors whose blended profile is recomputed, gathered from each cluster as it is merged
    # and recomputed once each after the last one (below).
    recompute_author_ids: set[UUID] = set()

    for comp in fresh_compositions:
        survivor = session.get(Work, comp.survivor_id)
        if survivor is None:
            result["skipped_stale"] += 1
            continue
        recompute_author_ids.update(comp.recompute_author_ids)

        # 1a. Whole-edition repoints.
        for eid in comp.repoint_edition_ids:
            e = session.get(Edition, eid)
            if e is None:
                result["skipped_stale"] += 1
                continue
            e.work_id = comp.survivor_id
            result["repoint_edition"] += 1
        session.flush()

        # 1b. Edition merges (format collision).
        for mg in comp.merge_editions:
            if session.get(Edition, mg.survivor_id) is None:
                result["skipped_stale"] += 1
                continue
            result["merge_edition"] += 1
            for rh_id in mg.repoint_reading_history:
                rh = session.get(ReadingHistory, rh_id)
                if rh is None:
                    result["skipped_stale"] += 1
                    continue
                rh.edition_id = mg.survivor_id
                result["repoint_read"] += 1
            for rh_id in mg.delete_reading_history:
                rh = session.get(ReadingHistory, rh_id)
                if rh is None:
                    result["skipped_stale"] += 1
                    continue
                session.delete(rh)
                result["drop_duplicate_read"] += 1
            session.flush()

            for edition_id, narrator_id in mg.repoint_narrators:
                exists = session.execute(
                    select(edition_narrators.c.edition_id).where(
                        edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
                    )
                ).first()
                if exists is None:
                    result["skipped_stale"] += 1
                    continue
                session.execute(
                    delete(edition_narrators).where(
                        edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
                    )
                )
                session.execute(edition_narrators.insert().values(edition_id=mg.survivor_id, narrator_id=narrator_id))
                result["repoint_narrator"] += 1
            for edition_id, narrator_id in mg.delete_narrators:
                session.execute(
                    delete(edition_narrators).where(
                        edition_narrators.c.edition_id == edition_id, edition_narrators.c.narrator_id == narrator_id
                    )
                )
                result["drop_narrator"] += 1
            session.flush()

            for loser_edition_id in mg.loser_ids:
                le = session.get(Edition, loser_edition_id)
                if le is None:
                    result["skipped_stale"] += 1
                    continue
                # Belt-and-braces (mirrors _apply_edition_group): refuse if an unplanned
                # edition_narrators row still hangs off this loser edition — deleting it would
                # cascade that unaccounted-for row away. Symmetric guard (Minor 6, final review)
                # for reading_history: unlike edition_narrators (a plain `secondary=` link table
                # that would silently cascade), ReadingHistory.edition_id has NO cascade at all —
                # an unplanned row here would make the delete raise an IntegrityError instead of
                # silently losing anything, but "refuse and count skipped_stale" is still the
                # right behavior (this composition already accounted for every row it saw at
                # compose time; an unplanned survivor here means something changed since).
                unplanned_narrators = session.execute(
                    select(edition_narrators.c.narrator_id).where(edition_narrators.c.edition_id == loser_edition_id)
                ).first()
                unplanned_reading_history = session.query(ReadingHistory).filter_by(edition_id=loser_edition_id).first()
                if unplanned_narrators is not None or unplanned_reading_history is not None:
                    result["skipped_stale"] += 1
                    continue
                # GH #72: carry or drop the loser edition's style tags first, as planned.
                moved = style_tag_merge.apply_merges(
                    session, Entity.EDITION, mg.survivor_id, [loser_edition_id], mg.style_tag_ops
                )
                result["move_style_tags"] += moved["move"]
                result["drop_style_tags"] += moved["drop"]
                session.delete(le)
            session.flush()

        # 2b first. To Read entries, BEFORE the suggestion drops below: to_read.suggestion_id
        # references suggestions, so an entry must be dropped or relinked before the
        # suggestion it points at is deleted. Core statements by id, each guarded by the
        # row's CURRENT work_id / suggestion_id — a row that moved since the plan was
        # composed matches nothing and is counted stale rather than rewritten. These lists
        # are empty when the table does not exist, so nothing here runs pre-migration.
        loser_id_list = list(comp.loser_ids)
        for tid in comp.drop_duplicate_to_read_ids:
            done = session.execute(
                delete(_TO_READ).where(
                    _TO_READ.c.id == tid,
                    _TO_READ.c.work_id.in_(loser_id_list),
                    _TO_READ.c.state.in_(_TO_READ_ACTIVE),
                )
            ).rowcount
            result["drop_duplicate_to_read" if done else "skipped_stale"] += 1
        for tid in comp.repoint_to_read_ids:
            done = session.execute(
                update(_TO_READ)
                .where(_TO_READ.c.id == tid, _TO_READ.c.work_id.in_(loser_id_list))
                .values(work_id=comp.survivor_id)
            ).rowcount
            result["repoint_to_read" if done else "skipped_stale"] += 1
        dropped_suggestion_ids = list(comp.drop_duplicate_suggestion_ids)
        for tid, kept_suggestion_id in comp.relink_to_read:
            done = session.execute(
                update(_TO_READ)
                .where(_TO_READ.c.id == tid, _TO_READ.c.suggestion_id.in_(dropped_suggestion_ids))
                .values(suggestion_id=kept_suggestion_id)
            ).rowcount
            result["relink_to_read" if done else "skipped_stale"] += 1

        # 2. Suggestions.
        for sid in comp.repoint_suggestion_ids:
            s = session.get(Suggestions, sid, options=[_SUGGESTION_PRE_STATE])
            if s is None:
                result["skipped_stale"] += 1
                continue
            s.work_id = comp.survivor_id
            result["repoint_suggestion"] += 1
        for sid in comp.drop_duplicate_suggestion_ids:
            s = session.get(Suggestions, sid, options=[_SUGGESTION_PRE_STATE])
            if s is None:
                result["skipped_stale"] += 1
                continue
            session.delete(s)
            result["drop_duplicate_suggestion"] += 1
        session.flush()

        # 3. Trope link union.
        for loser_work_id, trope_id, relevance, justification in comp.copy_trope_links:
            existing = session.get(WorkTrope, {"work_id": comp.survivor_id, "trope_id": trope_id})
            source = session.get(WorkTrope, {"work_id": loser_work_id, "trope_id": trope_id})
            if source is None:
                result["skipped_stale"] += 1
                continue
            if existing is None:
                session.add(
                    WorkTrope(
                        work_id=comp.survivor_id,
                        trope_id=trope_id,
                        relevance_score=relevance,
                        justification=justification,
                    )
                )
                result["copy_link"] += 1
            session.delete(source)
        for loser_work_id, trope_id in comp.drop_trope_links:
            wt = session.get(WorkTrope, {"work_id": loser_work_id, "trope_id": trope_id})
            if wt is None:
                result["skipped_stale"] += 1
                continue
            session.delete(wt)
            result["drop_link"] += 1
        session.flush()

        # 4. Contributors: union by (author_id, role).
        for author_id, role in comp.copy_contributors:
            pk = {"work_id": comp.survivor_id, "author_id": author_id, "role": role}
            if session.get(WorkContributor, pk) is not None:
                result["skipped_stale"] += 1
                continue
            session.add(WorkContributor(work_id=comp.survivor_id, author_id=author_id, role=role))
            result["copy_contributor"] += 1
        for loser_work_id, author_id, role in comp.drop_contributors:
            wc = session.get(WorkContributor, {"work_id": loser_work_id, "author_id": author_id, "role": role})
            if wc is None:
                result["skipped_stale"] += 1
                continue
            session.delete(wc)
            result["drop_contributor"] += 1
        session.flush()

        # (Loser WorkContributor rows not explicitly copied/dropped above — i.e. any row this
        # composition didn't already account for — are deleted via Work's own
        # cascade="all, delete-orphan" relationship when the loser Work row is deleted, below.
        # copy_contributors + drop_contributors together are exhaustive over the loser's
        # contributor rows AT COMPOSE TIME (compose_cluster_merge iterates every row), so this is
        # belt-and-braces for a row added between compose and this point, not an expected path.)

        # 5. detected_duplicates: deleted BEFORE the Work rows they reference (FKs fail loud
        # otherwise — see the module comment above compose_cluster_merge).
        for a, b in comp.delete_detection_pairs:
            row = session.get(DetectedDuplicate, {"work_id_a": a, "work_id_b": b})
            if row is None:
                result["skipped_stale"] += 1
                continue
            session.delete(row)
            result["delete_detection"] += 1
        session.flush()

        # 6. Loser Work rows, last.
        for wid in comp.delete_work_ids:
            w = session.get(Work, wid)
            if w is None:
                result["skipped_stale"] += 1
                continue
            # GH #72: the loser's style tags and scout record go to the survivor or are
            # dropped, exactly as the plan said; a difference refuses the whole apply.
            moved = style_tag_merge.apply_merges(session, Entity.WORK, comp.survivor_id, [wid], comp.style_tag_ops)
            result["move_style_tags"] += moved["move"]
            result["drop_style_tags"] += moved["drop"]
            # GH #300: the loser's series links go to the survivor or are dropped, exactly as
            # the plan said; a difference refuses the whole apply. work_series has no ON
            # DELETE action, so a link left behind fails the delete below instead of vanishing.
            linked = series_link_merge.apply_merges(session, comp.survivor_id, [wid], comp.series_link_ops)
            result["move_series_link"] += linked["move"]
            result["drop_series_link"] += linked["drop"]
            result["replace_series_link"] += linked["replace"]
            # Deleting a Work makes the ORM load Work.suggestions (to detach the children) —
            # a full Suggestions entity load, which selects columns a pre-e5f6a7b8c9d0
            # database does not have (see the module docstring; found by the pre-migration
            # fixture test). Step 2 already repointed or dropped every loser suggestion the
            # plan saw, so the collection is declared empty instead of loaded. A suggestion
            # that appeared since is NOT silently detached: suggestions.work_id's foreign key
            # fails the flush and the whole apply rolls back.
            set_committed_value(w, "suggestions", [])
            session.delete(w)
            result["delete_work"] += 1
        session.flush()

        # 7. The survivor takes the one labelled title among its losers (PR #303 review), in
        # this same transaction. Only while it still has the title the plan saw.
        if comp.retitle is not None:
            if survivor.title != comp.survivor_title:
                # Checked before the first write as well; here the losers are already deleted,
                # so the caller must roll the transaction back (the CLI does).
                raise WorksMergeStaleTitleError(
                    f"REFUSING apply_works_merge: work {comp.survivor_id} is titled {survivor.title!r}, not "
                    f"{comp.survivor_title!r} as planned. The transaction must be rolled back."
                )
            survivor.title = comp.retitle
            result["retitle_survivor"] += 1
            session.flush()

    # GH #72: with the losers gone and the survivors holding the merged tags and authors,
    # recompute the blended profile of every author the plan named. Once per author, after
    # every cluster: the plan's `recompute_author_profile:` tokens name an author once however
    # many clusters list them, and this count is that number. It was taken per cluster, so an
    # author with books in several clusters was recomputed and counted once for each (prod,
    # 2026-12-24: 16 tokens reviewed, 23 printed). A blend reads only its author's own works,
    # all merged by now, so the profile stored is the one the last per-cluster pass stored.
    if recompute_author_ids:
        result["recompute_author_profile"] = style_tag_merge.recompute_author_profiles(session, recompute_author_ids)

    # Re-check the candidates gathered before the loop: an author now orphaned by THIS apply
    # (its only contributor links lived on losers this apply just deleted) — same predicate as
    # _plan_orphan_authors, applied to the narrower candidate set so the pointer is precise about
    # what THIS merge did, not the whole catalog's pre-existing orphan backlog.
    for author_id in candidate_author_ids:
        if session.query(WorkContributor).filter_by(author_id=author_id).first() is None:
            result["orphaned_authors_pointer"] += 1

    return result


# --------------------------------------------------------------------------------------------
# --promote-pair (H4): operator promotion of a hand-picked duplicate pair into the
# detected_duplicates feed. This is the ONLY way a works_fuzzy_report_only pair (or any pair the
# operator spots by eye, never surfaced by any detection class) becomes applyable — by writing a
# source='operator' row into the SAME feed the #141/#143 deep-pass redirect writes into, so
# plan_works_merge's existing works_detected_duplicates class picks it up on the next
# --merge-works dry-run with zero new planner logic. Unlike two_phase.enrich_deep's insert (ON
# CONFLICT DO NOTHING), a pair that already has a row becomes the operator's
# (`promote_pair_statement` says why); a re-run of the same ordered pair changes nothing.
# --------------------------------------------------------------------------------------------


class UnknownWorkIdsError(ValueError):
    """Raised by promote_detected_duplicate_pair when one or both work ids don't exist."""

    def __init__(self, missing_ids: list[UUID]):
        self.missing_ids = missing_ids
        joined = ", ".join(str(i) for i in missing_ids)
        super().__init__(f"unknown work id(s): {joined}")


@dataclass
class PromoteDuplicatePairResult:
    work_id_a: UUID
    work_id_b: UUID
    title_a: str
    title_b: str
    already_existed: bool  # True when the (work_id_a, work_id_b) row was already present
    # The source that row had, when it was not the operator's: the promotion took it over.
    previous_source: str | None = None


def promote_pair_statement(work_id_a: UUID, work_id_b: UUID):
    """The promotion: insert the pair with source 'operator', or, when the ordered pair already
    has a row, make that row the operator's.

    PR #303 review: with ON CONFLICT DO NOTHING a pair that already had a deep-pass redirect
    row stayed a redirect row, the tool said "already promoted", and the operator's judgement
    was recorded nowhere. Only an operator's row resolves a title conflict
    (`_why_not_applyable`), so the promotion has to leave one."""
    return (
        pg_insert(DetectedDuplicate)
        .values(work_id_a=work_id_a, work_id_b=work_id_b, source="operator")
        .on_conflict_do_update(index_elements=["work_id_a", "work_id_b"], set_={"source": "operator"})
    )


def promote_detected_duplicate_pair(session: Session, work_id_a: UUID, work_id_b: UUID) -> PromoteDuplicatePairResult:
    """The CLI helper function scripts/clean_catalog.py's --promote-pair mode calls per pair
    (after UUID parsing, which is pure string handling done by the caller before any session is
    open). Owns every DB-touching guard: rejects a self-pair (a work is never its own duplicate —
    the SAME structural rule _dedupe_detected_duplicate_rows already enforces on the read side),
    verifies BOTH work ids exist (raises UnknownWorkIdsError naming exactly which one(s) don't —
    never a bare 'not found'), then writes the pair as the operator's (`promote_pair_statement`;
    conflict target = the composite PK), so re-running the exact same ordered pair is
    idempotent — no second row, no error — and a row the deep pass wrote for that ordered pair
    becomes the operator's. already_existed and previous_source are read before the write (not
    from driver-specific rowcount semantics), so they are stable across DB-API drivers."""
    if work_id_a == work_id_b:
        raise ValueError(f"cannot promote {work_id_a} as a duplicate of itself")

    found = dict(session.query(Work.id, Work.title).filter(Work.id.in_([work_id_a, work_id_b])).all())
    missing = [wid for wid in (work_id_a, work_id_b) if wid not in found]
    if missing:
        raise UnknownWorkIdsError(missing)

    existing = session.get(DetectedDuplicate, {"work_id_a": work_id_a, "work_id_b": work_id_b})
    source = getattr(existing, "source", None)
    session.execute(promote_pair_statement(work_id_a, work_id_b))
    session.flush()

    return PromoteDuplicatePairResult(
        work_id_a=work_id_a,
        work_id_b=work_id_b,
        title_a=found[work_id_a],
        title_b=found[work_id_b],
        already_existed=existing is not None,
        previous_source=source if isinstance(source, str) and source != "operator" else None,
    )
