"""Gated fallback-pollution repair backfill (PR-D part 2, GH #70). Deletes prod's inherited
damage from the OLD fallback writer, which called `standardize_trope`'s 0.85-cosine semantic
match for genre/mood slug tags (e.g. mood tag "Dark" landing on the real trope "The Dark Night
of the Soul" — 91 of 105 links on that one attractor). D1 (`TropeManager.get_or_create_fallback_
trope`, scouts/trope_manager.py) fixed the writer going forward; this module repairs what
already landed on prod.

THE DISTINGUISHER (binding, read before touching this file): a link is bogus if it is
NULL-justified AND its trope is a deterministic RECOMPUTE of what the OLD fallback writer would
have produced from THIS WORK's genres/moods — i.e. `bogus_targets(work)` walks
`clean_trope_name(tag)` for every tag in the work's genres∪moods, and for each cleaned name that
does NOT already exist as an exact-name Trope, finds the nearest trope by cosine distance and
marks it bogus if the distance is <= the redirect threshold `standardize_trope` used (0.15,
i.e. 0.85 similarity — see BOGUS_MATCH_THRESHOLD below, which mirrors scouts/trope_manager.py's
default `threshold=0.85` by DELIBERATE COUPLING, not coincidence: this module's whole point is
to find what THAT redirect would have produced). This is a STRUCTURAL distinguisher (the #69
lesson, memory verify-backfill-distinguisher) — NOT `justification IS NULL` alone. Justification
is unreliable on its own (many real scout tropes are NULL-justified "semantic collapse"
attractors, per trope_predicate.py's docstring); it is used here only as a NECESSARY co-condition
(a justified link is NEVER touched, full stop) alongside the structural recompute.

RESIDUAL (name it honestly): a real scout-supplied trope that happens to be NULL-justified AND
whose name coincides with a recomputed semantic-fallback target for THAT SAME work's own
genres/moods will be misclassified as bogus and deleted. This is a real, documented gap in the
distinguisher — a NULL-justified attractor trope that is ALSO close to one of the work's own
tags. It cannot be told apart from the actual pollution using only this work's data. The dry-run
report is the human gate for this residual: the operator reviews every planned delete_link before
approving --apply.

A second, opposite-direction residual (fail-SAFE, name it honestly too): a pollution link whose
old semantic target is no longer the nearest trope TODAY (e.g. the catalog grew a closer trope
since the link was written, or the original nearest trope was itself since renamed/pruned) is
invisible to bogus_targets' recompute — the current nearest-trope lookup simply won't reproduce
that stale target, so the link is never proposed for deletion and stays. This under-deletes rather
than over-deletes, so it is safe by construction, but it means a re-run of this tool is not
guaranteed to converge on removing every historical pollution link in one pass; some residual
junk can persist indefinitely without ever tripping the distinguisher again.

A third residual, operational rather than algorithmic (final whole-branch review finding — name
it honestly too): deploy the fixed writer (D1, TropeManager.get_or_create_fallback_trope) BEFORE
running this repair, not after. If the OLD fallback writer is still serving traffic while
--repair-fallbacks-apply runs (or in the gap between apply and deploy), it can mint a brand-new
bogus semantic-redirect link mid-apply. Once this repair's write_slug phase has ALREADY created
the exact-name slug trope for that same work's tag (the ordinary, correct write_slug outcome),
`_nearest_trope_by_name`'s exact-name-match short-circuit (see its docstring) means every FUTURE
re-plan treats that tag name as a legitimate slug and never calls bogus_targets/get_cached_
embedding for it again — the new bogus link is permanently invisible to this tool's distinguisher
from that point on. This is fail-safe in the same direction as the second residual above (under-
delete, never over-delete: the bogus link just sits there, linked, forever) but it never
converges away on its own, no matter how many times the repair is re-run. The only fix is
ordering: land and deploy the fixed writer FIRST, confirm it is actually serving (not mid-rollout)
THEN run --repair-fallbacks / --repair-fallbacks-apply.

RESET-NO-EVIDENCE (#70 follow-up, owner-approved 2026-07-14): a work whose EVERY trope link is
NULL-justified has no deep-scout evidence at all. The per-link structural distinguisher above
(bogus_targets) only catches links that are a deterministic recompute of THIS work's own
genres/moods — a non-derivable junk residue link (e.g. a stray "Comics Graphic Novels" tag that
isn't a semantic match for anything on the work) survives it, reads as a "real" trope to
has_real_remaining, and therefore permanently blocks write_slug/clear_stamp — leaving the work
stamped, junk-fingerprinted, and invisible to the #97 requeue sweep forever (25 such works found
on prod, e.g. Lessons in Chemistry, several Rivers of London/Expanse volumes). The fix is a
SECOND, work-level trigger, deliberately NOT the #69 trap (classifying an individual link as
real-vs-fallback by justification alone, which the #69 lesson forbids because many real scout
tropes ARE NULL-justified "semantic collapse" attractors — trope_predicate.py's docstring):
the signal here is not per-link but "this work has NO evidence-bearing link at all" — checked
catalog-wide, every deep-scout link that DOES carry justification does so reliably (6247/6247),
so a work with >=1 link and ZERO justified links is a work the deep scout never actually
vouched for anything on. When that holds, EVERY one of the work's (necessarily NULL-just)
NON-SLUG links is planned for deletion regardless of bogus_targets membership, and the
pre-existing deletion-triggered write_slug/clear_stamp classes below fire for it unchanged (a
delete is a delete — same token format whichever trigger planned it). The trigger structurally
cannot touch #67's zero-link works (it requires >=1 link) or a work with even one justified
link — a work with ANY justified link (slug-named or not) NEVER trips this trigger, full stop:
the evidence scan considers EVERY link on the work, not just its non-slug ones (Fix 1,
adjudicated review pass 3 — an earlier draft of this trigger scoped the evidence scan itself to
non-slug links only, which meant a work with one justified slug link and other NULL-justified
non-slug links could still trip the reset and force-delete links a real justified link should
have protected; corrected). The slug carve-out (_is_slug_link, Fix 2 — matched against exactly
what write_slug writes, `_cleaned_tag_names`, not the shared trope_predicate.is_fallback_trope_
name, which only ever checks against a work's RAW uncleaned tags and misses COMBO_MAP splits)
applies ONLY to (i) the "is there at least one non-slug link to force-delete" non-emptiness
check and (ii) which links are actually force-deleted — never to the evidence scan. The
affected work list is always in the dry-run report (see write_report's 'reset (no-evidence)
works' section) for the operator to review before approving --apply, and the operation is
recoverable: the #97 sweep re-enriches any work whose stamp this clears.

STAMP-ONLY CLASS (Fix 3, adjudicated review pass 3): a stamped work with >=1 link, ZERO
justified links anywhere, and where EVERY link is slug-named (_is_slug_link) is a DIFFERENT
shape than the reset-no-evidence trigger above — its fallback representation is already
correct (there is no non-slug link to force-delete, so the (i) non-emptiness check above is
False and reset_no_evidence does not fire), but the work is still carrying the 6.3 migration
backfill's stale deep_enriched_at stamp (that backfill stamped ANY work with >=1 trope row, without regard
to whether those rows were fallback slugs). For this shape, plan clear_stamp ONLY — no
delete_link, no write_slug (there is nothing to delete or restore). This is an ADDITIONAL
clear_stamp trigger, independent of the deletion-triggered eligibility gate (Fix 1, review pass
2) that gates every other write_slug/clear_stamp: there are no deletes to gate on here by
design. #67's zero-link works remain untouched (this trigger also requires >=1 link). These
works appear in the dry-run report's 'reset (no-evidence) works' section too, marked
'stamp-only' (see write_report).

Four action classes, one plan (mirrors etl/dedup_backfill.py's op-tagged token gate EXACTLY —
see plan_id_set's docstring there for why the op-tag is load-bearing, not cosmetic):

  1. delete_link(work_id, trope_id): NULL-justified link whose trope_id is in
     bogus_targets(work).
  2. write_slug(work_id, trope_name): DELETION-TRIGGERED ONLY (adjudicated fix, review pass 2)
     — a work is eligible for write_slug ONLY IF this plan contains >=1 delete_link for that
     work. Among eligible works, plan the missing exact-name slug links for every name in
     clean_trope_name(tag), tag in genres|moods, not already linked, IF after the planned
     deletions the work would have NO real trope left (no remaining/surviving link that
     _is_slug_link(...) is False for — see Fix 2, review pass 3). Applied via D1's get_or_create_fallback_trope
     (exact-name-only — never the semantic redirect that caused this mess). A work with ZERO
     pre-existing trope links (never touched by the old fallback writer at all) is NEVER
     eligible — writing slugs there would re-add fallback tropes the #67 prune deliberately
     removed from fast-pass works. This module repairs works it strips, never works it didn't
     touch.
  3. clear_stamp(work_id): DELETION-TRIGGERED ONLY, same eligibility rule as write_slug (this
     plan contains >=1 delete_link for that work). Among eligible works: work has no real trope
     remaining (post-delete) AND deep_enriched_at IS NOT NULL -> NULL it out. The 6.3 migration
     backfill stamped deep_enriched_at on any work with >=1 trope row; a fallback-only work
     whose fallback links this plan is about to delete is a false positive that must become
     visible to the #97 requeue sweep again. A work this plan does NOT delete anything from
     keeps its stamp — clearing it would erase the sweep's legitimate repeat-cost signal for a
     work that was correctly, honestly confirmed-empty. PLUS a second, independent trigger (Fix
     3, review pass 3 — see STAMP-ONLY CLASS below): a stamped work with >=1 link, zero justified
     links, and EVERY link slug-named plans clear_stamp with NO delete_link at all (nothing to
     delete — the fallback representation is already correct, only the stale stamp is wrong).
  4. prune_trope(trope_id): a trope left with ZERO links after the PLANNED deletes (apply
     recomputes this at apply time — see apply_fallback_repair).

Read-only during planning: bogus_targets NEVER creates a Trope. Per #123 (memory: warm
embeddings before any session), every cleaned genre/mood name this plan might need to embed is
warmed via get_cached_embedding in a SHORT, SEPARATE, dedicated session that closes BEFORE the
warm loop runs, which itself completes BEFORE the work session that opens plan_fallback_repair
(or apply_fallback_repair) is opened — see scripts/clean_catalog.py's --repair-fallbacks /
--repair-fallbacks-apply CLI wiring, which calls warm_fallback_repair_texts against its own
short-lived session first, closes it, warms, and only then opens the work session. This is
honest by construction, not just by convention: warm_fallback_repair_texts already excludes any
name that exact-matches an existing Trope.name (Minor 7), since the planner never calls
get_cached_embedding for those either — see warm_fallback_repair_texts's docstring.

Apply is THE USER GATE (mirrors dedup_backfill/clean_catalog's --dedup-for-constraints exactly):
apply_fallback_repair(session, reviewed_report_path) re-plans FRESH against current DB state,
parses the reviewed report's token set (fail-closed — see parse_report), and REFUSES (raises,
no partial writes) if the fresh plan's token set contains ANY token absent from the reviewed
set. Op-tagged tokens make even an operation flip on the same ids (e.g. a row that was
`delete_link:` in review becomes eligible for a DIFFERENT bogus_target by apply time) a new,
visible token — see plan_tokens's docstring. fresh ⊆ reviewed is fine (skipped_stale is
reported, not refused)."""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy.orm import Session

from agentic_librarian.db.models import Trope, Work, WorkTrope
from agentic_librarian.etl.tag_cleaning import clean_trope_name
from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding
from agentic_librarian.trope_vocab.service import cleanup_held_trope_ids

logger = logging.getLogger(__name__)

# Mirrors scouts/trope_manager.py TropeManager.standardize_trope's default `threshold=0.85`
# (cosine SIMILARITY) BY DELIBERATE COUPLING: this module exists to find exactly what that
# redirect would have matched, so the two constants must move together. cosine DISTANCE is
# (1 - similarity), hence 0.15 here.
BOGUS_MATCH_THRESHOLD = 0.15


# --------------------------------------------------------------------------------------------
# Plan dataclasses
# --------------------------------------------------------------------------------------------


@dataclass
class DeleteLink:
    work_id: UUID
    trope_id: UUID
    trope_name: str


@dataclass
class WriteSlug:
    work_id: UUID
    trope_name: str


@dataclass
class ClearStamp:
    work_id: UUID


@dataclass
class PruneTrope:
    trope_id: UUID
    trope_name: str


@dataclass
class ResetWork:
    """One work caught by the zero-justified-links reset trigger (#70 follow-up) OR the Fix 3
    stamp-only class (review pass 3): informational only, for write_report's human-readable
    section — NOT part of the op-tagged token block (a full-reset work's links are already
    individually represented as delete_link tokens, and a stamp-only work's clear_stamp is
    already represented as a clear_stamp token; this is a derived, report-only view grouping
    them by work for the operator).

    stamp_only=True marks the Fix 3 shape (>=1 link, zero justified links, ALL links slug-named
    — nothing to delete or restore, only the stale migration-backfill stamp to clear);
    stamp_only=False (default) is the original full reset (>=1 non-slug link force-deleted)."""

    work_id: UUID
    title: str
    stamp_only: bool = False


@dataclass
class FallbackRepairPlan:
    delete_links: list[DeleteLink] = field(default_factory=list)
    write_slugs: list[WriteSlug] = field(default_factory=list)
    clear_stamps: list[ClearStamp] = field(default_factory=list)
    prune_tropes: list[PruneTrope] = field(default_factory=list)
    reset_works: list[ResetWork] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        return {
            "delete_links": len(self.delete_links),
            "write_slugs": len(self.write_slugs),
            "clear_stamps": len(self.clear_stamps),
            "prune_tropes": len(self.prune_tropes),
            "reset_works": len(self.reset_works),
        }


# --------------------------------------------------------------------------------------------
# Embedding warm-up (#123: no embed network calls inside a session)
# --------------------------------------------------------------------------------------------


def _cleaned_tag_names(genres: list[str] | None, moods: list[str] | None) -> list[str]:
    """Every name clean_trope_name would produce for this work's genres|moods, de-duped,
    order-stable. Pure — no I/O."""
    names: list[str] = []
    seen: set[str] = set()
    for tag in list(genres or []) + list(moods or []):
        for name in clean_trope_name(tag):
            if name not in seen:
                seen.add(name)
                names.append(name)
    return names


def _is_slug_link(name: str, work_slugs: set[str]) -> bool:
    """Fix 2 (adjudicated, review pass 3): a link is slug-named iff its trope name
    (case-insensitive) is a member of `work_slugs` — the lowercased
    `_cleaned_tag_names(genres, moods)` set for the work in question, EXACTLY the set
    write_slug writes (via get_or_create_fallback_trope, one call per cleaned name). This
    replaces trope_predicate.is_fallback_trope_name for this module's internal slug carve-out
    (that shared predicate stays as-is for its other callers — persist.py/enrichment_sweep.py/
    trope_backfill.py/api/internal.py — this is a LOCAL redefinition, not a change to the shared
    function).

    Perf (Gemini review adoption): callers precompute `work_slugs` ONCE per work (there are up
    to four call sites per work in `_plan_from_data`'s per-work loop) rather than recomputing
    `_cleaned_tag_names` — and re-lowercasing every name in it — on every call.

    Why the shared predicate is wrong for this purpose: is_fallback_trope_name checks the
    cleaned NAME against the work's RAW, uncleaned genres|moods (lowercased) — so it never
    accounts for COMBO_MAP splits. A raw genre tag "Science Fiction Fantasy" cleans (via
    clean_trope_name/_cleaned_tag_names) to ["Science Fiction", "Fantasy"], and write_slug
    writes exactly those two exact-name links — but is_fallback_trope_name("Science Fiction",
    genres=["Science Fiction Fantasy"], moods=[]) is False, because "science fiction" is not a
    literal member of the raw genre set. Without this fix, a freshly-written combo slug is
    misclassified as a 'real' trope on the very next re-plan: has_real_remaining sees it as
    real-remaining evidence (blocking write_slug/clear_stamp forever) and the reset-no-evidence
    scan below counts it as non-slug 'evidence' too, both wrong for a link this tool itself just
    wrote as a plain exact-name slug. Matching against write_slug's own output set closes that
    gap by construction: whatever write_slug writes is always classified as a slug."""
    return name.lower() in work_slugs


def warm_fallback_repair_texts(session: Session) -> list[str]:
    """Every cleaned genre/mood name across every work that would actually need an embedding
    lookup — the full set plan_fallback_repair's bogus_targets scan might call
    get_cached_embedding for. Callers MUST warm these via get_cached_embedding BEFORE
    opening/using the session that will call plan_fallback_repair (#123).

    Minor 7 (combined with Fix 2): excludes any cleaned name that already exact-matches an
    existing Trope.name — _nearest_trope_by_name returns None for those WITHOUT ever calling
    get_cached_embedding (see its docstring), so warming them here would be wasted network
    calls the planner will never make. Read-only: SELECTs Work.genres/moods and Trope.name
    only, never mutates."""
    all_trope_names = {name for (name,) in session.query(Trope.name).all()}
    names: set[str] = set()
    for genres, moods in session.query(Work.genres, Work.moods).all():
        names.update(_cleaned_tag_names(genres, moods))
    return sorted(names - all_trope_names)


# --------------------------------------------------------------------------------------------
# bogus_targets: the structural distinguisher
# --------------------------------------------------------------------------------------------


def _nearest_trope_by_name(
    session: Session,
    all_tropes_by_name: dict[str, Trope],
    name: str,
    cache: dict[str, Trope | None] | None = None,
) -> Trope | None:
    """Exact-name match -> None (legitimate slug, never bogus — skip). Else the nearest trope
    by cosine distance if within BOGUS_MATCH_THRESHOLD, else None (no bogus target for this
    name). Read-only: never creates a Trope. Embeds `name` via the (already-warmed, per #123)
    get_cached_embedding cache.

    Perf (profiled against prod — this was the dominant cost of a repair-plan run: thousands of
    pgvector round-trips for ~200 unique cleaned tag names, since the same handful of names
    recur across many works' genres/moods): this lookup is purely a function of `name` (and the
    DB state captured by `all_tropes_by_name`/the Trope table) within one plan run, so callers
    MAY pass a `cache` dict to memoize it — one query per unique name per plan, instead of one
    per (work, name) pair. `cache` is scoped to a single plan_fallback_repair invocation and
    created fresh by that caller; see plan_fallback_repair for why a module-global cache (e.g.
    functools.lru_cache) is forbidden here instead."""
    if cache is not None and name in cache:
        return cache[name]
    if name in all_tropes_by_name:
        result = None  # an exact-name slug trope already exists for this tag -> legitimate
    else:
        embedding = get_cached_embedding(EMBED_MODEL, name)
        result = (
            session.query(Trope)
            .filter(Trope.embedding.isnot(None))
            .filter(Trope.embedding.cosine_distance(embedding) <= BOGUS_MATCH_THRESHOLD)
            # Fix 3 (deterministic tie-break, house rule from dedup_backfill's Minor-3 order_by
            # discipline): Trope.id as the secondary sort key makes an exact-distance tie
            # resolve identically every time, so a re-plan on unchanged data classifies the SAME
            # nearest trope and can't spuriously trip the apply-gate's drift check on Postgres
            # row-order nondeterminism alone.
            .order_by(Trope.embedding.cosine_distance(embedding), Trope.id)
            .first()
        )
    if cache is not None:
        cache[name] = result
    return result


def bogus_targets(
    session: Session,
    work: Work,
    all_tropes_by_name: dict[str, Trope],
    nearest_trope_cache: dict[str, Trope | None] | None = None,
) -> set[UUID]:
    """The set of trope ids that are a bogus (deterministically re-derivable) semantic-redirect
    target for THIS work's genres|moods. Read-only.

    `nearest_trope_cache`, if given, is forwarded to `_nearest_trope_by_name` unchanged — see
    plan_fallback_repair for the plan-scoped memoization this supports."""
    out: set[UUID] = set()
    for name in _cleaned_tag_names(work.genres, work.moods):
        nearest = _nearest_trope_by_name(session, all_tropes_by_name, name, cache=nearest_trope_cache)
        if nearest is not None:
            out.add(nearest.id)
    return out


# --------------------------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------------------------


@dataclass
class _WorkData:
    """Pure input shape for _plan_from_data — a session-free snapshot of one work's identity,
    genres/moods, and links. Split out from plan_fallback_repair so the classification core
    (which action a link/work falls into) is unit-testable without faking SQLAlchemy's query
    API or a live Postgres cosine_distance operator."""

    work_id: UUID
    genres: list[str] | None
    moods: list[str] | None
    deep_enriched_at: object | None  # only ever compared to None; type left loose for callers
    # (trope_id, trope_name, justification) per link
    links: list[tuple[UUID, str, str | None]]
    title: str = ""


def _plan_from_data(
    works_data: list[_WorkData],
    all_tropes_by_id: dict[UUID, str],  # trope_id -> trope_name, every Trope in the DB
    bogus_targets_by_work: dict[UUID, set[UUID]],  # work_id -> bogus_targets(work) result
    held_trope_ids: frozenset[UUID] | set[UUID] = frozenset(),  # never pruned (GH #204)
) -> FallbackRepairPlan:
    """Pure classification core (no I/O): given every work's links + genres/moods and each
    work's precomputed bogus_targets set, produce the four-class plan. See the module docstring
    for the exact rules; this function is the single place they're encoded, exercised directly
    by test/unit/test_fallback_repair.py and indirectly (via plan_fallback_repair) by the
    db_integration suite."""
    plan = FallbackRepairPlan()
    deleted_link_count_by_trope: dict[UUID, int] = defaultdict(int)
    total_link_count: dict[UUID, int] = defaultdict(int)

    for wd in works_data:
        for trope_id, _name, _justification in wd.links:
            total_link_count[trope_id] += 1

    for wd in works_data:
        targets = bogus_targets_by_work.get(wd.work_id, set())
        # Gemini review adoption: compute this work's slug-name set ONCE and reuse it at every
        # _is_slug_link call site below (there are four), instead of recomputing
        # _cleaned_tag_names (and re-lowercasing it) per call.
        work_slugs = {n.lower() for n in _cleaned_tag_names(wd.genres, wd.moods)}

        # Reset-no-evidence trigger (#70 follow-up, owner-approved 2026-07-14; evidence scan
        # corrected in review pass 3 — Fix 1): a work with >=1 link and ZERO justified links
        # ANYWHERE ON THE WORK has no deep-scout evidence at all — not even one link the
        # original per-link structural distinguisher can vouch for. Catalog-wide, every REAL
        # deep-scout link carries justification (6247/6247, see module docstring), so "no
        # justified link survives on this work" is itself a reliable, work-level signal that
        # everything on it is old-writer pollution — including non-derivable junk residue (e.g.
        # a "Comics Graphic Novels" link) that bogus_targets' per-link recompute cannot touch
        # because it isn't a semantic redirect of THIS work's own tags. This is deliberately NOT
        # the #69 trap (classifying a link real-vs-fallback by justification alone): the signal
        # here is "zero evidence anywhere on the work," not "this particular link lacks
        # justification." The zero-link guard (`wd.links` empty -> loop body below never runs)
        # keeps #67's fast-pass tropeless works untouched, same as always.
        #
        # Fix 1 (adjudicated, review pass 3 — CORRECTS the original design note above, which was
        # wrong): the evidence scan (has_any_justified_link) MUST consider EVERY link of the
        # work, including slug-named ones — a justified slug-named link (e.g. a "Thriller" exact-
        # name link the scout happened to also justify) IS evidence and must block the reset
        # trigger entirely, full stop. The slug exclusion (_is_slug_link, Fix 2) applies ONLY to
        # (a) the "does a non-slug link exist" non-emptiness check below, and (b) which links get
        # force-deleted when the trigger DOES fire. It must never be applied inside the
        # evidence scan itself — that was the bug: scoping has_any_justified_link to non-slug
        # links only meant a justified slug link was silently excluded from "is there evidence,"
        # so a work with ONE justified slug link and other NULL-justified non-slug links could
        # still trip the reset trigger and force-delete links a real justified link should have
        # protected.
        non_slug_links = [
            (trope_id, name, justification)
            for trope_id, name, justification in wd.links
            if not _is_slug_link(name, work_slugs)
        ]
        has_any_justified_link = any(justification is not None for _tid, _name, justification in wd.links)
        reset_no_evidence = bool(non_slug_links) and not has_any_justified_link

        # CONVERGENCE (found via db_integration test, not in the original design note — a real
        # re-plan-after-apply gap, not a hypothetical): write_slug ALWAYS writes its exact-name
        # slug links with justification=None (get_or_create_fallback_trope never sets one), so a
        # work this trigger just reset would, on the VERY NEXT re-plan, still have zero justified
        # links — its brand-new legitimate slugs would look exactly like "no evidence" again and
        # get deleted-and-rewritten forever. A legitimate exact-name fallback slug (_is_slug_link
        # True for this work's own genres/moods, Fix 2) is NOT missing evidence — it doesn't need
        # justification, it's structurally self-evident from the work's own tags. So it is
        # excluded from the "does a non-slug link exist" non-emptiness check above AND from what
        # gets force-deleted when the trigger fires (below): this matches has_real_remaining's
        # existing fallback-name carve-out just below, applied one step earlier so the trigger
        # itself converges instead of only its aftermath.

        planned_deletes: set[UUID] = set()
        for trope_id, name, justification in wd.links:
            is_slug = _is_slug_link(name, work_slugs)
            if (reset_no_evidence and not is_slug) or (justification is None and trope_id in targets):
                plan.delete_links.append(DeleteLink(work_id=wd.work_id, trope_id=trope_id, trope_name=name))
                planned_deletes.add(trope_id)
                deleted_link_count_by_trope[trope_id] += 1

        if reset_no_evidence:
            plan.reset_works.append(ResetWork(work_id=wd.work_id, title=wd.title))

        # Fix 3 (adjudicated, review pass 3): a stamped work with >=1 link, ZERO justified links
        # anywhere, and ALL links slug-named (per Fix 2's _is_slug_link) is a migration-backfill
        # false positive whose fallback representation is ALREADY CORRECT — reset_no_evidence
        # does NOT fire for this shape (bool(non_slug_links) is False: there is no non-slug link
        # to force-delete), so there is nothing to delete and nothing to write; the only
        # actionable state is the stale deep_enriched_at stamp left by the 6.3 migration backfill
        # (which stamped any work with >=1 trope row, without regard to whether those rows were
        # fallback slugs). This is an ADDITIONAL clear_stamp trigger, independent of planned
        # deletes (the deletion-triggered eligibility gate just below intentionally does not
        # cover this case — there are no deletes to gate on). #67's zero-link works remain
        # untouched: this trigger requires `wd.links` non-empty (all_slug_links below is
        # vacuously True on an empty list, but the `bool(wd.links)` guard keeps a zero-link work
        # out of this branch entirely, same rail as the reset-no-evidence trigger above).
        all_slug_links = bool(wd.links) and all(_is_slug_link(name, work_slugs) for _tid, name, _j in wd.links)
        stamp_only = (
            bool(wd.links)
            and not has_any_justified_link
            and all_slug_links
            and not planned_deletes
            and wd.deep_enriched_at is not None
        )
        if stamp_only:
            plan.clear_stamps.append(ClearStamp(work_id=wd.work_id))
            plan.reset_works.append(ResetWork(work_id=wd.work_id, title=wd.title, stamp_only=True))

        # Fix 1 (adjudicated design change, review pass 2): write_slug/clear_stamp are
        # DELETION-TRIGGERED ONLY — a work is eligible for either ONLY if this plan just
        # planned >=1 delete_link for it. Without this gate, a work with ZERO pre-existing
        # trope links (never touched by the old fallback writer) or a work whose tropelessness
        # is legitimate and untouched by this run would also qualify by the old "no real trope
        # survives" test alone — re-adding fallbacks the #67 prune deliberately removed from
        # fast-pass works, and clearing a legitimately-stamped confirmed-empty work's
        # deep_enriched_at (erasing the #97 sweep's repeat-cost signal). This module repairs
        # works it strips, never works it didn't touch. (Fix 3's stamp_only trigger above is the
        # sole, deliberate exception — it plans clear_stamp WITHOUT any delete_link, by design.)
        if not planned_deletes:
            continue

        # A "real" trope survives if it's NOT planned for deletion AND is not itself a
        # slug-name match for this work's own genres/moods (Fix 2: _is_slug_link False).
        has_real_remaining = any(
            trope_id not in planned_deletes and not _is_slug_link(name, work_slugs)
            for trope_id, name, _justification in wd.links
        )

        if not has_real_remaining:
            existing_names = {name for trope_id, name, _j in wd.links if trope_id not in planned_deletes}
            for name in _cleaned_tag_names(wd.genres, wd.moods):
                if name not in existing_names:
                    plan.write_slugs.append(WriteSlug(work_id=wd.work_id, trope_name=name))
            if wd.deep_enriched_at is not None:
                plan.clear_stamps.append(ClearStamp(work_id=wd.work_id))

    # prune_trope: a trope with ZERO links remaining after the planned deletes (recomputed
    # against current total link counts minus planned deletes — apply recomputes fresh again).
    for trope_id, deleted_count in deleted_link_count_by_trope.items():
        if trope_id in held_trope_ids:  # GH #204: under review, or referenced by the decisions log
            continue
        if deleted_count >= total_link_count.get(trope_id, 0):
            trope_name = all_tropes_by_id.get(trope_id)
            if trope_name is not None:
                plan.prune_tropes.append(PruneTrope(trope_id=trope_id, trope_name=trope_name))

    return plan


def plan_fallback_repair(session: Session) -> FallbackRepairPlan:
    """READ ONLY. See the module docstring for the four action classes and the distinguisher.
    Embeddings for any not-yet-embedded cleaned tag name are fetched via get_cached_embedding —
    callers MUST have warmed these (warm_fallback_repair_texts) before opening this session
    (#123)."""
    all_tropes = session.query(Trope).order_by(Trope.id).all()
    all_tropes_by_name = {t.name: t for t in all_tropes}
    all_tropes_by_id = {t.id: t.name for t in all_tropes}

    # work_id -> [(trope_id, name, justification), ...] for every link, ordered for determinism
    # (mirrors dedup_backfill's Minor-3 order_by discipline — see _plan_authors's comment).
    links_by_work: dict[UUID, list[tuple[UUID, str, str | None]]] = defaultdict(list)
    for wt in (
        session.query(WorkTrope.work_id, WorkTrope.trope_id, Trope.name, WorkTrope.justification)
        .join(Trope, Trope.id == WorkTrope.trope_id)
        .order_by(WorkTrope.work_id, WorkTrope.trope_id)
        .all()
    ):
        work_id, trope_id, name, justification = wt
        links_by_work[work_id].append((trope_id, name, justification))

    works = session.query(Work).order_by(Work.id).all()

    works_data = [
        _WorkData(
            work_id=work.id,
            genres=work.genres,
            moods=work.moods,
            deep_enriched_at=work.deep_enriched_at,
            links=links_by_work.get(work.id, []),
            title=work.title,
        )
        for work in works
    ]
    # Perf (profiled against prod, adopted alongside the per-work slug-set fix): memoize
    # _nearest_trope_by_name PER INVOCATION of this function — it is purely a function of `name`
    # within one plan run, and the same handful of cleaned tag names (~200 unique) recur across
    # many hundreds of works, so without this cache every work re-issues a pgvector round-trip
    # for names already resolved by an earlier work in the same run. The cache is created fresh
    # here, lives only as long as this call, and is thrown away when it returns.
    #
    # Deliberately NOT a module-global cache (e.g. functools.lru_cache on
    # _nearest_trope_by_name): this module's whole contract is that plan_fallback_repair always
    # reflects the CURRENT DB state (see the module docstring's "Apply is THE USER GATE" section
    # — apply_fallback_repair re-plans FRESH specifically so drift since review is detected). A
    # process-lifetime cache would silently serve a stale nearest-trope result across separate
    # plan runs — e.g. a trope created or deleted between a dry-run and the apply re-plan, or
    # between two operator invocations in the same process — corrupting exactly the re-plan-
    # fresh guarantee the drift gate depends on. Scoping the cache to one call sidesteps that
    # entirely: it can never outlive the DB state it was computed against.
    nearest_trope_cache: dict[str, Trope | None] = {}
    bogus_targets_by_work = {
        work.id: bogus_targets(session, work, all_tropes_by_name, nearest_trope_cache=nearest_trope_cache)
        for work in works
    }

    return _plan_from_data(works_data, all_tropes_by_id, bogus_targets_by_work, cleanup_held_trope_ids(session))


# --------------------------------------------------------------------------------------------
# Op-tagged tokens (mirrors etl/dedup_backfill.py's plan_id_set/plan_delta EXACTLY — see that
# module's docstring for why the op-tag prefix is load-bearing, not cosmetic: it turns an
# operation flip on the same underlying id into a NEW token, so plan_delta's refuse-on-addition
# policy catches it instead of a bare-id diff seeing "unchanged").
# --------------------------------------------------------------------------------------------

PLAN_TOKEN_CLASSES = ("delete_links", "write_slugs", "clear_stamps", "prune_tropes")


def plan_tokens(plan: FallbackRepairPlan) -> dict[str, set[str]]:
    """Every action the plan is 'about', per class, as an opaque op-tagged token string.
    Composite identifiers are stringified as `<op>:<tuple-repr>` (not decomposed), same
    convention as dedup_backfill.plan_id_set."""
    out: dict[str, set[str]] = {name: set() for name in PLAN_TOKEN_CLASSES}
    out["delete_links"].update(f"delete_link:{(d.work_id, d.trope_id)}" for d in plan.delete_links)
    out["write_slugs"].update(f"write_slug:{(w.work_id, w.trope_name)}" for w in plan.write_slugs)
    out["clear_stamps"].update(f"clear_stamp:{c.work_id}" for c in plan.clear_stamps)
    out["prune_tropes"].update(f"prune_trope:{p.trope_id}" for p in plan.prune_tropes)
    return out


def plan_delta(reviewed: dict[str, set[str]], fresh: FallbackRepairPlan) -> dict[str, set[str]]:
    """Per-class tokens present in the FRESH plan but NOT in the REVIEWED token set. Empty
    everywhere means fresh's tokens are a subset of reviewed's (safe to apply); any non-empty
    class means something new (including an operation flip on the same ids) appeared since the
    operator reviewed the report."""
    fresh_tokens = plan_tokens(fresh)
    return {name: fresh_tokens.get(name, set()) - reviewed.get(name, set()) for name in PLAN_TOKEN_CLASSES}


# --------------------------------------------------------------------------------------------
# Report: human-readable + machine-readable token block, fail-closed parser (mirrors
# scripts/clean_catalog.py's _write_dedup_report / _parse_plan_ids EXACTLY, including the
# explicit END marker and the same three fail-closed ValueError cases).
# --------------------------------------------------------------------------------------------


def write_report(plan: FallbackRepairPlan, reports_dir: Path | None = None, db_target: str | None = None) -> Path:
    """Every token in the plan, always written (dry-run AND apply) — this file is what the
    operator reviews before approving --repair-fallbacks-apply (THE USER GATE). Microsecond
    timestamp resolution, same collision-avoidance reasoning as _write_dedup_report.

    db_target (final whole-branch review fix — DB-target visibility): the same redacted
    `safe` string scripts/clean_catalog.py prints as `DB target: ...` for every other mode,
    passed through so the report FILE also records which database the plan was made against
    — not just the operator's terminal. Written as a plain human-readable header line ABOVE
    the '== PLAN TOKENS ==' block, never inside it: parse_report's fail-closed parser only
    looks at lines between the start/end markers (see below), so this line is invisible to it
    by construction and cannot be mistaken for a token — verified by
    test_token_round_trip_format_parse_equal, which asserts a report carrying this header
    line still round-trips to the exact same token set. Optional (defaults to None / omitted)
    so existing callers that construct a report without a DB context (e.g. unit tests) are
    unaffected."""
    reports_dir = reports_dir or Path("data/reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    ts = now.strftime("%Y%m%dT%H%M%S") + f"{now.microsecond:06d}Z"
    path = reports_dir / f"fallback-repair-{ts}.txt"

    lines: list[str] = [f"Fallback-repair plan report — {ts}", "=" * 60, ""]
    if db_target is not None:
        lines.append(f"db target: {db_target}")
        lines.append("")

    lines.append(f"delete_links: {len(plan.delete_links)} links (NULL-justified, recomputed-bogus)")
    for d in plan.delete_links:
        lines.append(f"  work_id={d.work_id}  trope_id={d.trope_id}  trope_name={d.trope_name!r}")
    lines.append("")

    lines.append(f"write_slugs: {len(plan.write_slugs)} exact-name slug links to restore")
    for w in plan.write_slugs:
        lines.append(f"  work_id={w.work_id}  trope_name={w.trope_name!r}")
    lines.append("")

    lines.append(f"clear_stamps: {len(plan.clear_stamps)} works' deep_enriched_at to NULL")
    for c in plan.clear_stamps:
        lines.append(f"  work_id={c.work_id}")
    lines.append("")

    lines.append(f"prune_tropes: {len(plan.prune_tropes)} tropes left with zero links")
    for p in plan.prune_tropes:
        lines.append(f"  trope_id={p.trope_id}  trope_name={p.trope_name!r}")
    lines.append("")

    # Informational only (#70 follow-up; stamp-only marking added Fix 3, review pass 3) — NOT
    # part of the token block: a full-reset work's links are already individually represented as
    # delete_link tokens above/below, and a stamp-only work's clear_stamp is already represented
    # as a clear_stamp token above; this is just a human-readable grouping so the operator can
    # see, at a glance, which works are getting a FULL reset (every non-slug link gone, exact-
    # name slugs written, stamp cleared) rather than a partial per-link cleanup, and which are
    # merely 'stamp-only' (already-correct fallback representation, only the stale migration
    # stamp cleared — no delete, no slug write). Placed ABOVE '== PLAN TOKENS ==' like every
    # other human-readable section — parse_report's fail-closed parser only looks between the
    # start/end markers, so this section is invisible to it by construction (verified by
    # test_token_round_trip_format_parse_equal's extension for this section).
    lines.append(f"reset (no-evidence) works: {len(plan.reset_works)} works with zero justified links")
    for r in plan.reset_works:
        marker = "  [stamp-only]" if r.stamp_only else ""
        lines.append(f"  work_id={r.work_id}  title={r.title!r}{marker}")
    lines.append("")

    lines.append("== PLAN TOKENS ==")
    tokens = plan_tokens(plan)
    for class_name in PLAN_TOKEN_CLASSES:
        class_tokens = sorted(tokens.get(class_name, set()))
        lines.append(f"[{class_name}] {len(class_tokens)}")
        lines.extend(class_tokens)
    lines.append("== END PLAN TOKENS ==")
    lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def parse_report(report_text: str) -> dict[str, set[str]]:
    """Parse the '== PLAN TOKENS ==' block back into the same per-class token-set shape
    plan_tokens produces. Fail-closed (explicit, tested contract, mirrors
    scripts/clean_catalog.py._parse_plan_ids): raises ValueError if the start marker is
    missing, if the '== END PLAN TOKENS ==' terminator is missing (truncated report), or if a
    line that looks like a class header (starts with '[') doesn't actually parse as one."""
    lines = report_text.splitlines()
    try:
        start = lines.index("== PLAN TOKENS ==")
    except ValueError as exc:
        raise ValueError(
            "report has no '== PLAN TOKENS ==' section — not a fallback-repair report, or an old-format one"
        ) from exc

    try:
        end = lines.index("== END PLAN TOKENS ==", start + 1)
    except ValueError as exc:
        raise ValueError("report has no '== END PLAN TOKENS ==' terminator — truncated or corrupt report") from exc

    out: dict[str, set[str]] = {name: set() for name in PLAN_TOKEN_CLASSES}
    current: str | None = None
    for line in lines[start + 1 : end]:
        if line.startswith("["):
            if "]" not in line:
                raise ValueError(f"malformed class-header line in PLAN TOKENS block: {line!r}")
            current = line[1 : line.index("]")]
            if current not in out:
                out[current] = set()
            continue
        if current is not None and line:
            out[current].add(line)
    return out


# --------------------------------------------------------------------------------------------
# Apply — THE USER GATE
# --------------------------------------------------------------------------------------------


class FallbackRepairDriftError(ValueError):
    """Minor 5 (operator UX, mirrors dedup_backfill/clean_catalog's --dedup-for-constraints
    refusal exactly): raised instead of a bare ValueError when apply_fallback_repair's fresh
    re-plan drifted from the reviewed report. Carries the per-class delta TOKENS (not just
    counts — an operator staring at "write_slugs: +1" has no way to find which row that is) and
    the path of a FRESH report written from the drifted plan, ready for immediate re-review —
    the operator doesn't have to re-run --repair-fallbacks by hand to see what changed."""

    def __init__(self, delta: dict[str, set[str]], fresh_report_path: Path):
        self.delta = delta
        self.fresh_report_path = fresh_report_path
        details = ", ".join(f"{name}: +{len(tokens)}" for name, tokens in delta.items() if tokens)
        super().__init__(
            f"REFUSING apply_fallback_repair: fresh plan drifted from the reviewed report ({details}). "
            f"A fresh report was written to {fresh_report_path} — re-review it before re-applying."
        )


def apply_fallback_repair(session: Session, reviewed_report_path: Path) -> dict[str, int]:
    """--repair-fallbacks-apply is a SEPARATE invocation from the reviewed dry-run. Re-plans
    FRESH against current DB state, parses the reviewed report's token set (fail-closed — see
    parse_report), and REFUSES (raises FallbackRepairDriftError, no partial writes — nothing is
    flushed before the drift check completes) if the fresh plan contains ANY token absent from
    the reviewed set. fresh_tokens ⊆ reviewed_tokens is fine (reported under skipped_stale, not
    refused). Executes delete_link -> write_slug -> clear_stamp -> prune_trope in ONE
    transaction (session.flush() between phases so later phases see earlier ones; the caller
    owns commit/rollback via the session context manager, mirroring every other gated tool in
    this package).

    Minor 4 (skipped_stale semantics, matches dedup_backfill's convention — one TOTAL counter,
    not split per-class): skipped_stale counts EVERY reviewed token that is no longer live by
    the time it would be applied, from both directions —
      (a) reviewed tokens already absent from the FRESH plan (the common case: some reviewed
          rows were already applied, or the underlying data changed enough that this specific
          row is no longer proposed at all — reviewed ⊃ fresh, i.e. plan shrinkage since
          review), counted up front from reviewed_tokens - fresh_tokens, per class; PLUS
      (b) fresh-plan rows that still vanish from the DB between the fresh re-plan above and this
          row's own apply step (the sub-second race dedup_backfill's skipped_stale also covers),
          counted by the per-row session.get() misses below.
    Both are "the operator reviewed/approved this, but it wasn't there to apply" — same bucket,
    same operator-facing meaning, mirroring dedup_backfill's apply_dedup docstring."""
    reviewed_tokens = parse_report(Path(reviewed_report_path).read_text(encoding="utf-8"))

    fresh_plan = plan_fallback_repair(session)
    delta = plan_delta(reviewed_tokens, fresh_plan)
    if any(delta.values()):
        # Minor 5: write the drifted plan out as a fresh report (same shape --repair-fallbacks
        # writes) so the operator has an immediately re-reviewable artifact, not just a count in
        # an error message — mirrors clean_catalog.py's --dedup-for-constraints refusal, which
        # reuses the fresh plan it already wrote rather than making the operator re-run dry-run.
        fresh_report_path = write_report(fresh_plan)
        raise FallbackRepairDriftError(delta, fresh_report_path)

    from agentic_librarian.scouts.trope_manager import TropeManager

    tm = TropeManager(session=session)

    # Minor 4(a): reviewed tokens no longer present in the fresh plan — the shrinkage the
    # operator's reviewed report promised but the fresh re-plan (computed above, already known
    # to be a SUBSET check away from a refusal) doesn't contain. fresh ⊆ reviewed is exactly the
    # non-refusing case reached here, so this is always >= 0 by construction.
    fresh_tokens = plan_tokens(fresh_plan)
    shrinkage = sum(
        len(reviewed_tokens.get(name, set()) - fresh_tokens.get(name, set())) for name in PLAN_TOKEN_CLASSES
    )

    result = {
        "delete_links": 0,
        "write_slugs": 0,
        "clear_stamps": 0,
        "prune_tropes": 0,
        "skipped_stale": shrinkage,
    }

    for d in fresh_plan.delete_links:
        wt = session.get(WorkTrope, {"work_id": d.work_id, "trope_id": d.trope_id})
        if wt is None:
            result["skipped_stale"] += 1
            continue
        session.delete(wt)
        result["delete_links"] += 1
    session.flush()

    for w in fresh_plan.write_slugs:
        if session.get(Work, w.work_id) is None:
            result["skipped_stale"] += 1
            continue
        trope = tm.get_or_create_fallback_trope(w.trope_name)
        existing_link = session.get(WorkTrope, {"work_id": w.work_id, "trope_id": trope.id})
        if existing_link is not None:
            result["skipped_stale"] += 1
            continue
        session.add(WorkTrope(work_id=w.work_id, trope_id=trope.id))
        result["write_slugs"] += 1
    session.flush()

    for c in fresh_plan.clear_stamps:
        work = session.get(Work, c.work_id)
        if work is None or work.deep_enriched_at is None:
            result["skipped_stale"] += 1
            continue
        work.deep_enriched_at = None
        result["clear_stamps"] += 1
    session.flush()

    for p in fresh_plan.prune_tropes:
        trope = session.get(Trope, p.trope_id)
        if trope is None:
            result["skipped_stale"] += 1
            continue
        # Recompute at apply time (the module docstring's contract for class 4): only prune if
        # STILL zero-linked now, after the deletes above actually ran — never trust the plan
        # snapshot's count alone.
        remaining = session.query(WorkTrope).filter_by(trope_id=p.trope_id).count()
        if remaining > 0:
            result["skipped_stale"] += 1
            continue
        session.delete(trope)
        result["prune_tropes"] += 1
    session.flush()

    return result
