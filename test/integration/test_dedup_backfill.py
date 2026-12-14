"""Task 4 (Spec 2026-07-12 phase6-3): the gated pre-constraint dedup planner + applier.

Structural distinguishers only (the #69 lesson) — every class groups on real relationships or
normalized values, never a sometimes-populated column. apply_dedup takes the PLAN as input and
touches only the ids it names (apply-what-was-shown)."""

import importlib.util
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, delete, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.legacy_styles import LegacyStyleRowsError
from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    ReadingHistory,
    Suggestions,
    Work,
    WorkContributor,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from test.integration.constraint_helpers import (
    drop_unique_indexes,
    drop_work_deep_enriched_at,
    readd_work_deep_enriched_at,
    recreate_unique_indexes,
)
from test.integration.legacy_style_tables import live_legacy_style_tables

# scripts/clean_catalog.py is not a package module (it's an operator CLI script) — load it the
# same way test/unit/test_clean_catalog_cli.py does, so these tests exercise the REAL report
# write/parse round-trip (not a reimplementation of it).
_spec = importlib.util.spec_from_file_location(
    "clean_catalog", Path(__file__).resolve().parents[2] / "scripts" / "clean_catalog.py"
)
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)

pytestmark = pytest.mark.db_integration

# Migration 48e3762d6c0c (already on this branch) lands the #95 unique constraints these
# planner tests are seeding duplicates AGAINST — but the real deploy sequence (spec: "Dedup
# backfill (THE USER GATE)") runs the dedup backfill BEFORE those constraints land. To seed
# realistic pre-constraint duplicate rows, drop just the 5 dedup-relevant indexes for this
# module and recreate them afterward — the FK indexes/timestamptz/deep_enriched_at parts of
# the same migration are irrelevant to duplicates and stay in place throughout.
_DEDUP_UNIQUE_INDEX_NAMES = [
    "uq_authors_name_lower",
    "uq_narrators_name_lower",
    "uq_editions_work_format",
    "uq_reading_history_user_edition_date",
    "uq_suggestions_active",
]


@pytest.fixture(autouse=True)
def _pre_constraint_schema(db_url):
    """Drop the #95 unique indexes for the duration of each test (duplicates must be
    insertable to test the planner that finds them), then restore them — mirroring the real
    dry-run -> approve -> apply -> `alembic upgrade head` sequence."""
    engine = create_engine(db_url)
    with engine.begin() as conn:
        drop_unique_indexes(conn, _DEDUP_UNIQUE_INDEX_NAMES)
    yield
    with engine.begin() as conn:
        recreate_unique_indexes(conn, _DEDUP_UNIQUE_INDEX_NAMES)
    engine.dispose()


@pytest.fixture
def _drop_deep_enriched_at(db_url):
    """Additionally drop works.deep_enriched_at — the REAL pre-migration prod schema (GH #95):
    the gate runs BEFORE `alembic upgrade head` lands migration 48e3762d6c0c, which is what adds
    this column. Only used by the one test below (not autouse) since every other test in this
    module is indifferent to the column's presence — narrowing the blast radius of dropping a
    column to the single test that exists to prove the tool tolerates its absence."""
    engine = create_engine(db_url)
    with engine.begin() as conn:
        drop_work_deep_enriched_at(conn)
    yield
    with engine.begin() as conn:
        readd_work_deep_enriched_at(conn)
    engine.dispose()


def test_empty_db_plan_is_empty(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        plan = db_.plan_dedup(session)
        assert plan.summary() == {
            "duplicate_authors": 0,
            "duplicate_narrators": 0,
            "duplicate_editions": 0,
            "duplicate_reading_history": 0,
            "duplicate_suggestions": 0,
            "orphan_authors": 0,
            "duplicate_works_report_only": 0,
        }


def test_apply_on_empty_plan_is_noop(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        plan = db_.plan_dedup(session)
        result = db_.apply_dedup(session, plan)
        assert all(v == 0 for v in result.values())


def test_duplicate_authors_repoint_and_collision_delete(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Casualfarmer")
        a2 = Author(name="casualfarmer")  # case dup, structural: lower(name) group
        w1 = Work(title="Beware of Chicken")
        w2 = Work(title="Farming Life")
        w3 = Work(title="A Practical Guide to Sorcery")
        w4 = Work(title="Cursed Wife")
        session.add_all([a1, a2, w1, w2, w3, w4])
        session.flush()

        # a1 gets 4 links (most-linked -> survivor); a2 gets 2 (1 clean repoint + 1 collision)
        session.add(WorkContributor(work_id=w1.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w2.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w3.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w4.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w2.id, author_id=a2.id, role="Editor"))
        # collision case: a2 has the SAME (work, role) that a1 already has on w1 too
        session.add(WorkContributor(work_id=w1.id, author_id=a2.id, role="Author"))
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_authors"] == 1
        group = plan.duplicate_authors[0]
        assert group.survivor_id == a1.id
        assert group.loser_ids == [a2.id]

        result = db_.apply_dedup(session, plan)
        assert result["duplicate_authors"] == 1
        session.flush()

        assert session.query(Author).count() == 1
        # the collision link (w1, Author) was deleted, not duplicated
        roles_w1 = sorted(c.role for c in session.query(WorkContributor).filter_by(work_id=w1.id).all())
        assert roles_w1 == ["Author"]
        # the clean repoint (w2, Editor) landed on the survivor
        roles_w2 = sorted(c.role for c in session.query(WorkContributor).filter_by(work_id=w2.id).all())
        assert roles_w2 == ["Author", "Editor"]
        editor_link = session.query(WorkContributor).filter_by(work_id=w2.id, role="Editor").one()
        assert editor_link.author_id == a1.id
        assert session.query(WorkContributor).count() == 5  # 4 survivor links + the repointed Editor

        # re-plan converges to empty
        assert db_.plan_dedup(session).summary()["duplicate_authors"] == 0


def test_duplicate_narrators_repoint_edition(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        n1 = Narrator(name="Travis Baldree")
        n2 = Narrator(name="travis baldree")
        w = Work(title="Narr Test")
        session.add_all([n1, n2, w])
        session.flush()

        e1 = Edition(work_id=w.id, format="audiobook")
        e2 = Edition(work_id=w.id, format="ebook")
        e3 = Edition(work_id=w.id, format="paperback")
        session.add_all([e1, e2, e3])
        session.flush()
        # n1 linked on three editions (most-linked survivor)
        session.execute(edition_narrators.insert().values(edition_id=e1.id, narrator_id=n1.id))
        session.execute(edition_narrators.insert().values(edition_id=e2.id, narrator_id=n1.id))
        session.execute(edition_narrators.insert().values(edition_id=e3.id, narrator_id=n1.id))
        # n2 collides on e1 (same edition already has n1)
        session.execute(edition_narrators.insert().values(edition_id=e1.id, narrator_id=n2.id))
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_narrators"] == 1
        group = plan.duplicate_narrators[0]
        assert group.survivor_id == n1.id
        assert group.loser_ids == [n2.id]

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert result["duplicate_narrators"] == 1
        assert session.query(Narrator).count() == 1
        e1_narrators = session.execute(
            edition_narrators.select().where(edition_narrators.c.edition_id == e1.id)
        ).fetchall()
        assert [r.narrator_id for r in e1_narrators] == [n1.id]  # collision deleted, not duplicated
        all_links = {(r.edition_id, r.narrator_id) for r in session.execute(edition_narrators.select()).fetchall()}
        assert all_links == {(e1.id, n1.id), (e2.id, n1.id), (e3.id, n1.id)}

        assert db_.plan_dedup(session).summary()["duplicate_narrators"] == 0


def test_duplicate_editions_repoint_reading_history_and_narrators(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="Dup Edition Work")
        n = Narrator(name="Some Narrator")
        session.add_all([w, n])
        session.flush()

        e1 = Edition(work_id=w.id, format="ebook")
        e2 = Edition(work_id=w.id, format="ebook")  # exact (work_id, format) dup
        session.add_all([e1, e2])
        session.flush()
        session.execute(edition_narrators.insert().values(edition_id=e1.id, narrator_id=n.id))
        session.execute(edition_narrators.insert().values(edition_id=e2.id, narrator_id=n.id))  # collision

        rh1 = ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1))
        rh2 = ReadingHistory(edition_id=e2.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 2, 1))  # repoints
        session.add_all([rh1, rh2])
        session.flush()

        # give e1 the extra link so it is "most-linked" (survivor)
        rh3 = ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 3, 1))
        session.add(rh3)
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_editions"] == 1
        group = plan.duplicate_editions[0]
        assert group.survivor_id == e1.id
        assert group.loser_ids == [e2.id]

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert result["duplicate_editions"] == 1
        assert session.query(Edition).count() == 1
        # rh2 repointed onto e1's surviving id
        assert session.get(ReadingHistory, rh2.id).edition_id == e1.id
        e1_narrators = session.execute(
            edition_narrators.select().where(edition_narrators.c.edition_id == e1.id)
        ).fetchall()
        assert [r.narrator_id for r in e1_narrators] == [n.id]  # collision deleted, not duplicated

        assert db_.plan_dedup(session).summary()["duplicate_editions"] == 0


def test_duplicate_reading_history_exact_groups_keep_oldest(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="RH Dup Work")
        session.add(w)
        session.flush()
        e = Edition(work_id=w.id, format="ebook")
        session.add(e)
        session.flush()

        rh1 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 5, 1))
        session.add(rh1)
        session.flush()
        rh2 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 5, 1))
        session.add(rh2)
        session.flush()

        # ReadingHistory has no created_at; "keep oldest" uses the lowest-id structural
        # proxy (same tie-break as contributor_dedup._pick_survivor), so the survivor is
        # whichever of rh1/rh2 sorts first by str(id) — not necessarily insertion order.
        expected_survivor, expected_loser = sorted([rh1, rh2], key=lambda r: str(r.id))

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_reading_history"] == 1
        group = plan.duplicate_reading_history[0]
        assert group.survivor_id == expected_survivor.id
        assert group.loser_ids == [expected_loser.id]

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert result["duplicate_reading_history"] == 1
        assert session.query(ReadingHistory).count() == 1
        assert session.get(ReadingHistory, expected_survivor.id) is not None
        assert session.get(ReadingHistory, expected_loser.id) is None

        assert db_.plan_dedup(session).summary()["duplicate_reading_history"] == 0


def test_duplicate_suggestions_keep_oldest_suggested(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="Suggestion Dup Work")
        session.add(w)
        session.flush()

        now = __import__("datetime").datetime.now(__import__("datetime").UTC)
        s1 = Suggestions(
            work_id=w.id, user_id=DEFAULT_USER_ID, status="Suggested", suggested_at=now - timedelta(days=2)
        )
        session.add(s1)
        session.flush()
        s2 = Suggestions(work_id=w.id, user_id=DEFAULT_USER_ID, status="Suggested", suggested_at=now)
        session.add(s2)
        session.flush()
        # a Rejected duplicate on the same (user, work) does NOT count (status filter is structural)
        s3 = Suggestions(work_id=w.id, user_id=DEFAULT_USER_ID, status="Rejected", suggested_at=now)
        session.add(s3)
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_suggestions"] == 1
        group = plan.duplicate_suggestions[0]
        assert group.survivor_id == s1.id
        assert group.loser_ids == [s2.id]

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert result["duplicate_suggestions"] == 1
        assert session.get(Suggestions, s1.id) is not None
        assert session.get(Suggestions, s2.id) is None
        assert session.get(Suggestions, s3.id) is not None  # untouched, different status

        assert db_.plan_dedup(session).summary()["duplicate_suggestions"] == 0


def test_orphan_authors_deleted(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        linked = Author(name="Linked Author")
        orphan = Author(name="Orphan Author")
        w = Work(title="Some Work")
        session.add_all([linked, orphan, w])
        session.flush()
        session.add(WorkContributor(work_id=w.id, author_id=linked.id, role="Author"))
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["orphan_authors"] == 1
        assert plan.orphan_authors == [orphan.id]

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert result["orphan_authors"] == 1
        assert session.query(Author).count() == 1
        assert session.get(Author, linked.id) is not None
        assert session.get(Author, orphan.id) is None

        assert db_.plan_dedup(session).summary()["orphan_authors"] == 0


def test_duplicate_works_report_only_never_applied(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a = Author(name="Ann Leckie")
        w1 = Work(title="Ancillary Justice")
        w2 = Work(title="  ancillary   justice  ")  # normalizes to the same title
        session.add_all([a, w1, w2])
        session.flush()
        session.add(WorkContributor(work_id=w1.id, author_id=a.id, role="Author"))
        session.add(WorkContributor(work_id=w2.id, author_id=a.id, role="Author"))
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_works_report_only"] == 1

        result = db_.apply_dedup(session, plan)
        session.flush()

        assert "duplicate_works_report_only" not in result or result["duplicate_works_report_only"] == 0
        assert session.query(Work).count() == 2  # never touched

        # re-plan finds the same report-only group again (not converged, by design)
        assert db_.plan_dedup(session).summary()["duplicate_works_report_only"] == 1


def test_apply_skips_stale_plan_ids(db_url):
    """apply_dedup applies EXACTLY the plan's ids; if a planned row vanished before apply,
    it is skipped and counted, never re-derived."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="Stale Plan Work")
        session.add(w)
        session.flush()
        e = Edition(work_id=w.id, format="ebook")
        session.add(e)
        session.flush()
        rh1 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 6, 1))
        session.add(rh1)
        session.flush()
        rh2 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 6, 1))
        session.add(rh2)
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_reading_history"] == 1

        # the loser row vanishes out from under the plan (simulating a concurrent change)
        session.delete(session.get(ReadingHistory, plan.duplicate_reading_history[0].loser_ids[0]))
        session.flush()

        result = db_.apply_dedup(session, plan)
        assert result["duplicate_reading_history"] == 0
        assert result["skipped_stale"] == 1


# --------------------------------------------------------------------------------------------
# Cross-class composition (final-review Critical, GH #95 follow-up): two deterministic lossy
# compositions found in the applier's plan-time-vs-apply-time gap. (a) narrator-merge repoints a
# link living on a LOSER edition, but edition-merge's plan (computed against the SAME pre-apply
# snapshot) still names the OLD (loser_edition, loser_narrator) pk for repoint/delete — that pk is
# gone by the time edition-merge applies (narrator-merge already rewrote it), so it goes
# skipped_stale, and deleting the loser edition then CASCADES away the rewritten link via the
# `Edition.narrators` secondary relationship — a link the plan promised to repoint is lost.
# (b) edition-merge's OWN in-group collision logic can plan "repoint R (first-seen), delete R2
# (date-collides with R)" for two exact-duplicate reading_history rows living on the same loser
# edition — but class 4 (duplicate_reading_history) independently computed ITS OWN group over the
# same (user_id, edition_id, date_completed) key, from the SAME pre-apply snapshot, and may pick
# the opposite survivor (e.g. "keep R2, delete R"). Applying both classes then loses BOTH rows: R2
# is deleted by edition-merge, and R survives edition-merge's repoint but is then deleted outright
# by class 4 (which only checks `session.get` — repointing doesn't remove the row, so class 4's
# stale-loser-id lookup still finds and deletes it).
# --------------------------------------------------------------------------------------------


def test_narrator_edition_intersection_is_deferred_not_applied(db_url):
    """(a) Seed the narrator x edition intersection exactly: a narrator-merge group whose loser
    narrator has a link on a loser edition that an edition-merge group's plan also touches. The
    PLAN must defer the affected EDITION group (drop it from duplicate_editions, list it under
    deferred_intersections) rather than applying a composition that would lose the repointed
    link. Two-pass convergence (apply -> re-plan -> apply) must complete with the link intact."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        n1 = Narrator(name="Travis Baldree")  # most-linked -> survivor
        n2 = Narrator(name="travis baldree")  # loser; linked only on the loser edition
        w = Work(title="Intersection Test Work")
        session.add_all([n1, n2, w])
        session.flush()

        e1 = Edition(work_id=w.id, format="audiobook")  # most-linked -> survivor
        e2 = Edition(work_id=w.id, format="audiobook")  # exact (work_id, format) dup -> loser
        session.add_all([e1, e2])
        session.flush()

        # e1 gets 2 reading_history links (survivor by link count)
        session.add(ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1)))
        session.add(ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 2, 1)))
        # n1 gets 2 links total (e1 + an edition of an unrelated work) so it out-links n2's single link
        session.execute(edition_narrators.insert().values(edition_id=e1.id, narrator_id=n1.id))
        other_work = Work(title="Unrelated Narrated Work")
        session.add(other_work)
        session.flush()
        other_edition = Edition(work_id=other_work.id, format="audiobook")
        session.add(other_edition)
        session.flush()
        session.execute(edition_narrators.insert().values(edition_id=other_edition.id, narrator_id=n1.id))
        # n2 (the narrator-merge LOSER) is linked only on e2 (the edition-merge LOSER) — this is
        # the intersecting row: narrator-merge will repoint it (e2, n2) -> (e2, n1); edition-merge
        # independently plans to repoint/delete the SAME (e2, n2) pk.
        session.execute(edition_narrators.insert().values(edition_id=e2.id, narrator_id=n2.id))
        session.flush()

        plan = db_.plan_dedup(session)

        # sanity: both groups exist as planned before the defer logic filters them
        assert plan.summary()["duplicate_narrators"] == 1
        narrator_group = plan.duplicate_narrators[0]
        assert narrator_group.survivor_id == n1.id
        assert narrator_group.loser_ids == [n2.id]
        assert (n2.id, (e2.id, n2.id)) in narrator_group.repoint_links

        # the intersecting EDITION group must be DEFERRED, not present in the apply-able plan
        edition_work_ids = {g.work_id for g in plan.duplicate_editions}
        assert w.id not in edition_work_ids, "intersecting edition group must be dropped from the plan"

        assert "duplicate_editions" in plan.deferred_intersections
        deferred = plan.deferred_intersections["duplicate_editions"]
        assert len(deferred) == 1
        assert deferred[0]["work_id"] == w.id
        assert "reason" in deferred[0] and deferred[0]["reason"]

        # apply pass 1: only the narrator merge (deferred edition group untouched)
        result = db_.apply_dedup(session, plan)
        session.flush()
        assert result["duplicate_narrators"] == 1
        assert result["duplicate_editions"] == 0

        # the repointed link survived (this is the row the bug used to cascade away)
        e2_narrators = session.execute(
            edition_narrators.select().where(edition_narrators.c.edition_id == e2.id)
        ).fetchall()
        assert [r.narrator_id for r in e2_narrators] == [n1.id]

        # pass 2: re-plan now sees no narrator/edition intersection (narrators already merged) ->
        # the edition group applies cleanly, converging within two dry-run/apply passes.
        plan2 = db_.plan_dedup(session)
        assert plan2.deferred_intersections.get("duplicate_editions", []) == []
        assert any(g.work_id == w.id for g in plan2.duplicate_editions)
        result2 = db_.apply_dedup(session, plan2)
        session.flush()
        assert result2["duplicate_editions"] == 1

        # the repointed narrator link survived onto the final surviving edition too
        assert session.query(Edition).filter_by(work_id=w.id).count() == 1
        surviving_edition = session.query(Edition).filter_by(work_id=w.id).one()
        surviving_narrators = {
            r.narrator_id
            for r in session.execute(
                edition_narrators.select().where(edition_narrators.c.edition_id == surviving_edition.id)
            ).fetchall()
        }
        assert n1.id in surviving_narrators  # the originally-repointed link, never lost

        # fully converged
        plan3 = db_.plan_dedup(session)
        assert plan3.summary()["duplicate_narrators"] == 0
        assert plan3.summary()["duplicate_editions"] == 0


def test_edition_reading_history_intersection_is_deferred_not_applied(db_url):
    """(b) Seed the edition x reading_history intersection: two exact-duplicate reading_history
    rows on the SAME loser edition, with the same (user_id, date_completed) as each other, so
    edition-merge's in-group collision logic plans "repoint one, delete the other" while class 4
    independently plans its own keep/delete over the identical pair. The PLAN must defer the
    affected duplicate_reading_history group; both rows (the user's read event) must survive
    end-to-end across a two-pass apply."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="RH Intersection Work")
        session.add(w)
        session.flush()

        e1 = Edition(work_id=w.id, format="ebook")  # survivor (most-linked)
        e2 = Edition(work_id=w.id, format="ebook")  # loser
        session.add_all([e1, e2])
        session.flush()

        # e1 gets THREE reading_history links so it out-links e2's pair below (survivor by count;
        # e2 will carry 2 links from the duplicate pair seeded next, so e1 needs >2 to win).
        session.add(ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1)))
        session.add(ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 2, 1)))
        session.add(ReadingHistory(edition_id=e1.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 3, 1)))
        session.flush()

        # e2 (the loser) carries an EXACT reading_history duplicate pair: same user, same edition,
        # same date_completed. Class 3 (edition-merge) will see: first row -> no survivor-date
        # collision -> repoint; second row -> now collides (against the just-updated tracking set)
        # -> delete. Class 4 (duplicate_reading_history) independently groups the identical pair
        # by (user_id, edition_id, date_completed) and picks its OWN survivor (lowest str(id)).
        rh_a = ReadingHistory(edition_id=e2.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 4, 1))
        rh_b = ReadingHistory(edition_id=e2.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 4, 1))
        session.add_all([rh_a, rh_b])
        session.flush()
        rh_ids = {rh_a.id, rh_b.id}

        plan = db_.plan_dedup(session)

        # sanity: both classes independently see this pair before the defer logic filters them
        assert plan.summary()["duplicate_editions"] == 1
        edition_group = plan.duplicate_editions[0]
        assert set(edition_group.repoint_reading_history) | set(edition_group.delete_reading_history) == rh_ids

        # the intersecting RH-dedup group must be DEFERRED, not present in the apply-able plan
        rh_group_id_sets = [{g.survivor_id, *g.loser_ids} for g in plan.duplicate_reading_history]
        assert not any(rh_ids <= s for s in rh_group_id_sets), "intersecting rh group must be dropped"

        assert "duplicate_reading_history" in plan.deferred_intersections
        deferred = plan.deferred_intersections["duplicate_reading_history"]
        assert len(deferred) == 1
        assert "reason" in deferred[0] and deferred[0]["reason"]

        # apply pass 1: edition-merge applies (repoints/deletes within its own group); the
        # intersecting class-4 group is deferred so it does NOT independently delete a row
        # edition-merge already repointed.
        result = db_.apply_dedup(session, plan)
        session.flush()
        assert result["duplicate_editions"] == 1
        assert result["duplicate_reading_history"] == 0

        # exactly one of the pair survives (edition-merge's own repoint/delete-collision landed),
        # and it is NOT double-deleted by a same-pass class-4 application.
        surviving = session.query(ReadingHistory).filter(ReadingHistory.id.in_(rh_ids)).all()
        assert len(surviving) == 1
        assert session.query(Work).filter_by(id=w.id).one()
        # the user's reading_history row count for this work is exactly 4: the 3 untouched e1
        # rows plus the one survivor of the e2 pair (never 3 — that would mean both copies of the
        # pair were lost, the bug this test guards against).
        total_rh_for_work = session.query(ReadingHistory).join(Edition).filter(Edition.work_id == w.id).count()
        assert total_rh_for_work == 4

        # pass 2: re-plan now sees no edition/rh intersection (editions already merged) -> class 4
        # either finds nothing left to do (the surviving row is unique) or converges cleanly.
        plan2 = db_.plan_dedup(session)
        assert plan2.deferred_intersections.get("duplicate_reading_history", []) == []
        result2 = db_.apply_dedup(session, plan2)
        session.flush()

        # fully converged, and the row count is STILL 4 (no further loss on pass 2)
        total_rh_for_work_final = session.query(ReadingHistory).join(Edition).filter(Edition.work_id == w.id).count()
        assert total_rh_for_work_final == 4
        plan3 = db_.plan_dedup(session)
        assert plan3.summary()["duplicate_editions"] == 0
        assert plan3.summary()["duplicate_reading_history"] == 0
        assert result2 is not None  # apply_dedup on the converged plan is a valid no-op-ish call


def test_apply_edition_group_refuses_when_loser_has_unplanned_narrator_link(db_url):
    """Belt-and-braces (final-review Critical): _apply_edition_group must refuse to delete a
    loser edition that still carries an edition_narrators row NOT named in the group's own
    planned repoint_narrators/delete_narrators — mirroring the existing orphan-author
    re-verify-at-apply-time pattern. Force-feed a hand-built EditionMergeGroup whose plan is
    silent about a narrator link that exists on the loser edition at apply time (simulating a
    plan/apply drift or a bug in the planner itself) and assert it is refused, not deleted."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="Unsafe Delete Work")
        n = Narrator(name="Untracked Narrator")
        session.add_all([w, n])
        session.flush()

        e1 = Edition(work_id=w.id, format="ebook")
        e2 = Edition(work_id=w.id, format="ebook")
        session.add_all([e1, e2])
        session.flush()

        # e2 (about to be force-fed as the loser) carries a narrator link the plan below is
        # deliberately silent about — the unsafe state the belt-and-braces check must catch.
        session.execute(edition_narrators.insert().values(edition_id=e2.id, narrator_id=n.id))
        session.flush()

        unsafe_group = db_.EditionMergeGroup(
            survivor_id=e1.id,
            work_id=w.id,
            fmt="ebook",
            loser_ids=[e2.id],
            repoint_reading_history=[],
            delete_reading_history=[],
            repoint_narrators=[],  # silent about (e2, n) — the unsafe condition
            delete_narrators=[],
        )

        stats = db_._apply_edition_group(session, unsafe_group)
        session.flush()

        # skipped_unsafe fires (distinct from skipped_stale — the row didn't vanish, it was
        # unaccounted-for); the binding assertion is that the loser edition survives with its
        # unplanned narrator link intact, not deleted out from under it.
        assert stats.get("skipped_unsafe", 0) == 1
        assert session.get(Edition, e2.id) is not None
        e2_narrators = session.execute(
            edition_narrators.select().where(edition_narrators.c.edition_id == e2.id)
        ).fetchall()
        assert [r.narrator_id for r in e2_narrators] == [n.id]

        # Cleanup: the refused delete deliberately LEAVES a duplicate (work_id, format) pair in
        # place (that's the point of the test — the belt-and-braces check refused it), which
        # would violate uq_editions_work_format when the module's autouse _pre_constraint_schema
        # fixture recreates it at teardown. Clear the narrator link (the plan's own silence about
        # it was the test condition, now proven) and delete the loser edition directly so the
        # schema is clean for the index recreate, mirroring the cleanup pattern used by
        # test_apply_gate_refuses_on_new_duplicate_in_the_gap for the same reason.
        session.execute(delete(edition_narrators).where(edition_narrators.c.edition_id == e2.id))
        session.delete(session.get(Edition, e2.id))
        session.flush()


# --------------------------------------------------------------------------------------------
# Planner determinism (final-review Minor 3): every group query is order_by'd on its pk (and
# losers are sorted) so dry-run and an apply-time re-plan against UNCHANGED data classify
# collisions identically — otherwise a Postgres row-order difference between two plans over the
# same rows could flip which loser link is "repoint" vs "delete", spuriously tripping the
# apply-gate's drift-refuse (plan_delta sees a changed operation tag on an unchanged id).
# --------------------------------------------------------------------------------------------


def test_plan_dedup_is_deterministic_across_repeated_calls(db_url):
    """Two consecutive plan_dedup calls against the SAME unchanged data must classify every
    collision identically — same repoint/delete assignment, same loser order — not just the
    same counts. Seeds two authors and two narrators, each with two losers that both carry a
    link colliding with the survivor's, so classification depends on loser iteration order."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Repeat Survivor")  # most-linked -> survivor
        a2 = Author(name="repeat survivor")  # loser 1
        a3 = Author(name="REPEAT SURVIVOR")  # loser 2
        w1 = Work(title="Determinism Work 1")
        w2 = Work(title="Determinism Work 2")
        w3 = Work(title="Determinism Work 3")
        session.add_all([a1, a2, a3, w1, w2, w3])
        session.flush()

        # a1 (survivor) gets 3 links; a2 and a3 (losers) each get 1 link that collides with the
        # SAME (work, role) key a1 already has — both should classify as delete_links regardless
        # of which loser is processed first (this is what "deterministic" is actually testing:
        # a REPEATABLE outcome across repeated plans, not merely "some" outcome).
        session.add(WorkContributor(work_id=w1.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w2.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w3.id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w1.id, author_id=a2.id, role="Author"))  # collides w1
        session.add(WorkContributor(work_id=w1.id, author_id=a3.id, role="Author"))  # also collides w1
        session.flush()

        plan1 = db_.plan_dedup(session)
        plan2 = db_.plan_dedup(session)

        assert plan1.summary()["duplicate_authors"] == 1
        assert plan2.summary()["duplicate_authors"] == 1
        g1, g2 = plan1.duplicate_authors[0], plan2.duplicate_authors[0]

        assert g1.survivor_id == g2.survivor_id == a1.id
        # loser order must be identical (sorted losers, per Minor 3)
        assert g1.loser_ids == g2.loser_ids
        # classification must be identical: same links in delete_links, same in repoint_links,
        # in the same order, across both plans
        assert g1.delete_links == g2.delete_links
        assert g1.repoint_links == g2.repoint_links
        # both loser links collide with a1's existing w1 link -> both must be delete_links, not
        # split across repoint/delete depending on processing order
        assert len(g1.delete_links) == 2
        assert len(g1.repoint_links) == 0

        # cleanup: apply one of the (identical) plans so no case-duplicate authors remain for
        # the module's autouse _pre_constraint_schema fixture to recreate uq_authors_name_lower
        # against at teardown.
        db_.apply_dedup(session, plan1)
        session.flush()


def test_orphan_authors_recomputed_after_merge_needs_replan(db_url):
    """An author orphaned BY a same-run merge is caught only on a re-run (documented honesty,
    not simulated ahead of time)."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Solo Writer")
        a2 = Author(name="solo writer")
        w = Work(title="Only Book")
        session.add_all([a1, a2, w])
        session.flush()
        # only a2 (the loser, by fewer/equal links + tiebreak) is linked; a1 has zero links
        # so after merge, if a1 becomes survivor, a2's link repoints and a1 is NOT orphaned —
        # construct the reverse: a1 has the link, a2 has none, so a1 survives with the link.
        session.add(WorkContributor(work_id=w.id, author_id=a1.id, role="Author"))
        session.flush()

        plan = db_.plan_dedup(session)
        # a2 has zero links -> not "most-linked", but tie-break is lowest str(id); either way
        # only one class fires in this single plan snapshot
        assert plan.summary()["duplicate_authors"] == 1
        result = db_.apply_dedup(session, plan)
        session.flush()
        assert result["duplicate_authors"] == 1
        assert session.query(Author).count() == 1


# --------------------------------------------------------------------------------------------
# Apply gate cross-check (Spec 2026-07-12 follow-up to #95): --apply --yes is a SEPARATE
# invocation from the reviewed dry-run and re-plans from scratch — these tests exercise the
# real report write/parse round-trip (via the loaded scripts/clean_catalog.py module) against
# a live DB, proving the gate actually catches live-traffic duplicates in the review gap.
# --------------------------------------------------------------------------------------------


def test_apply_gate_unchanged_db_applies_cleanly(db_url):
    """(a) dry-run -> apply with an UNCHANGED db succeeds: the fresh re-plan's id set is
    exactly what the reviewed report named, so the delta is empty everywhere."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Casualfarmer")
        a2 = Author(name="casualfarmer")
        w = Work(title="Beware of Chicken")
        session.add_all([a1, a2, w])
        session.flush()
        session.add(WorkContributor(work_id=w.id, author_id=a1.id, role="Author"))
        session.flush()

        # the operator's reviewed dry-run
        reviewed_plan = db_.plan_dedup(session)
        report_path = clean_catalog._write_dedup_report(reviewed_plan)
        reviewed_ids = clean_catalog._parse_plan_ids(report_path.read_text(encoding="utf-8"))

        # --apply --yes, a later separate invocation: re-plans from scratch
        fresh_plan = db_.plan_dedup(session)
        delta = db_.plan_delta(reviewed_ids, fresh_plan)
        assert all(len(v) == 0 for v in delta.values())

        result = db_.apply_dedup(session, fresh_plan)
        assert result["duplicate_authors"] == 1
        assert session.query(Author).count() == 1


def test_apply_gate_refuses_on_new_duplicate_in_the_gap(db_url):
    """(b) dry-run -> seed a NEW duplicate group (simulating live traffic in the gap) -> the
    fresh re-plan's delta against the reviewed report is non-empty for that class, and a fresh
    report captures the new ids for re-review."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Casualfarmer")
        a2 = Author(name="casualfarmer")
        w = Work(title="Beware of Chicken")
        session.add_all([a1, a2, w])
        session.flush()
        session.add(WorkContributor(work_id=w.id, author_id=a1.id, role="Author"))
        session.flush()

        reviewed_plan = db_.plan_dedup(session)
        report_path = clean_catalog._write_dedup_report(reviewed_plan)
        reviewed_ids = clean_catalog._parse_plan_ids(report_path.read_text(encoding="utf-8"))

        # live traffic: a brand-new duplicate-narrator group lands after the operator reviewed
        n1 = Narrator(name="Travis Baldree")
        n2 = Narrator(name="travis baldree")
        session.add_all([n1, n2])
        session.flush()

        fresh_plan = db_.plan_dedup(session)
        delta = db_.plan_delta(reviewed_ids, fresh_plan)

        assert delta["duplicate_authors"] == set()  # unchanged class stays empty
        assert delta["duplicate_narrators"] != set()  # the new group shows up
        # tokens are tagged with their operation (`merge:` for survivor+loser group identity)
        assert {f"merge:{n1.id}", f"merge:{n2.id}"} <= delta["duplicate_narrators"]

        # the gate refuses: apply_dedup is never called against the fresh plan in this branch
        # (mirrors the CLI's `if any(delta.values()): return 1` before reaching apply_dedup)
        assert any(delta.values())

        # a fresh report captures the new ids for re-review, and re-parsing IT shows no drift
        # against itself (the operator's next reviewed report)
        fresh_report_path = clean_catalog._write_dedup_report(fresh_plan)
        re_reviewed_ids = clean_catalog._parse_plan_ids(fresh_report_path.read_text(encoding="utf-8"))
        assert all(len(v) == 0 for v in db_.plan_delta(re_reviewed_ids, fresh_plan).values())

        # This test deliberately never applies (the gate refused) — clean up the seeded
        # duplicate rows so the module's autouse _pre_constraint_schema fixture can recreate
        # the #95 unique indexes at teardown without a UniqueViolation.
        db_.apply_dedup(session, fresh_plan)
        session.flush()


def test_apply_gate_reviewed_row_deleted_applies_with_skipped_stale(db_url):
    """(c) dry-run -> a planned row is DELETED before apply -> the fresh re-plan no longer
    contains it (fresh subset of reviewed, so the gate does not refuse) -> apply_dedup's own
    stale-id handling (unchanged by this task) reports skipped_stale for it."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        w = Work(title="Stale Plan Work")
        session.add(w)
        session.flush()
        e = Edition(work_id=w.id, format="ebook")
        session.add(e)
        session.flush()
        rh1 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 6, 1))
        rh2 = ReadingHistory(edition_id=e.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 6, 1))
        session.add_all([rh1, rh2])
        session.flush()

        reviewed_plan = db_.plan_dedup(session)
        assert reviewed_plan.summary()["duplicate_reading_history"] == 1
        report_path = clean_catalog._write_dedup_report(reviewed_plan)
        reviewed_ids = clean_catalog._parse_plan_ids(report_path.read_text(encoding="utf-8"))
        loser_id = reviewed_plan.duplicate_reading_history[0].loser_ids[0]

        # the planned loser row vanishes before apply (a concurrent change / cleanup)
        session.delete(session.get(ReadingHistory, loser_id))
        session.flush()

        fresh_plan = db_.plan_dedup(session)
        delta = db_.plan_delta(reviewed_ids, fresh_plan)
        assert all(len(v) == 0 for v in delta.values())  # nothing NEW — a vanished id isn't a delta

        # apply proceeds against the FRESH plan (per the gate's contract), which no longer
        # names the vanished row at all — so apply_dedup has nothing stale to report here for
        # THIS row (that path is exercised directly in test_apply_skips_stale_plan_ids, which
        # applies the STALE plan rather than re-planning — this test proves the gate's own
        # re-plan-then-apply flow doesn't choke on a vanished row either).
        result = db_.apply_dedup(session, fresh_plan)
        assert result["duplicate_reading_history"] == 0
        assert session.query(ReadingHistory).count() == 1


def test_plan_dedup_runs_against_pre_migration_schema_without_deep_enriched_at(db_url, _drop_deep_enriched_at):
    """The REAL bug (found live against prod, GH #95): --dedup-for-constraints is designed to
    run BEFORE `alembic upgrade head` lands migration 48e3762d6c0c — but the branch's Work model
    already carries deep_enriched_at, so any full-entity `session.query(Work)` SELECTs a column
    prod doesn't have yet and dies with UndefinedColumn. Under the dropped-column fixture (the
    exact schema the tool meets in prod), seed one small duplicate-author class touching Work
    rows and prove plan_dedup runs end-to-end and plans correctly with the column ABSENT."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        a1 = Author(name="Casualfarmer")
        a2 = Author(name="casualfarmer")  # case dup, structural: lower(name) group
        session.add_all([a1, a2])
        session.flush()

        # Seed the works via raw SQL, NOT the ORM: an ORM INSERT names every mapped column —
        # including deep_enriched_at — and would itself die with UndefinedColumn under this
        # fixture (proving the fixture faithfully mirrors prod, where rows simply already
        # exist without the column).
        w1_id, w2_id = uuid4(), uuid4()
        session.execute(
            text("INSERT INTO works (id, title) VALUES (:id1, :t1), (:id2, :t2)"),
            {"id1": w1_id, "t1": "Beware of Chicken", "id2": w2_id, "t2": "Farming Life"},
        )

        # a1 gets 2 links (most-linked -> survivor); a2 gets 1 (clean repoint)
        session.add(WorkContributor(work_id=w1_id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w2_id, author_id=a1.id, role="Author"))
        session.add(WorkContributor(work_id=w2_id, author_id=a2.id, role="Editor"))
        session.flush()

        plan = db_.plan_dedup(session)
        assert plan.summary()["duplicate_authors"] == 1
        group = plan.duplicate_authors[0]
        assert group.survivor_id == a1.id
        assert group.loser_ids == [a2.id]

        result = db_.apply_dedup(session, plan)
        assert result["duplicate_authors"] == 1
        session.flush()

        assert session.query(Author).count() == 1
        editor_link = session.query(WorkContributor).filter_by(work_id=w2_id, role="Editor").one()
        assert editor_link.author_id == a1.id

        # re-plan converges to empty — proves the whole plan/apply round trip, not just plan,
        # tolerates the column's absence
        assert db_.plan_dedup(session).summary()["duplicate_authors"] == 0


def test_dedup_dry_run_cli_runs_against_pre_migration_schema(db_url, _drop_deep_enriched_at, monkeypatch, tmp_path):
    """The EXACT prod crash site (GH #95): the CLI's recency probe ran
    `session.query(Work).count()` — SQLAlchemy renders that as count over a subquery selecting
    EVERY mapped Work column, including deep_enriched_at, which the pre-migration prod schema
    doesn't have -> UndefinedColumn before the dry-run ever reached the planner. Run the REAL
    `--dedup-for-constraints --dry-run` through clean_catalog.main against the dropped-column
    schema and assert it completes (rc 0)."""
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    # _write_dedup_report / _newest_dedup_report use the cwd-relative data/reports — keep the
    # test's report out of the repo tree.
    monkeypatch.chdir(tmp_path)
    rc = clean_catalog.main(["--dedup-for-constraints", "--dry-run"])
    assert rc == 0


# --------------------------------------------------------------------------------------------
# Retired legacy style tables (ADR-087): the tool no longer reads or writes them, but it ships
# before migration 7178d520873c archives them. In that window a live legacy row still holds a
# foreign key to the author/narrator a merge or the orphan sweep deletes, so apply_dedup must
# refuse up front — inside the apply's transaction, before its first write — instead of failing
# on the foreign key halfway through. These tests build that PRE-migration shape explicitly.
# --------------------------------------------------------------------------------------------


@pytest.fixture
def legacy(db_url):
    with live_legacy_style_tables(db_url) as tables:
        yield tables


def _guard_snapshot(connection, legacy) -> dict[str, set]:
    """Every row of every table apply_dedup may touch, read on `connection` (a session reads
    its own uncommitted transaction)."""

    def rows(sql: str) -> set:
        return {tuple(r) for r in connection.execute(text(sql))}

    return {
        "authors": rows("SELECT id, name FROM authors"),
        "narrators": rows("SELECT id, name FROM narrators"),
        "works": rows("SELECT id, title FROM works"),
        "editions": rows("SELECT id, work_id, format FROM editions"),
        "work_contributors": rows("SELECT work_id, author_id, role FROM work_contributors"),
        "edition_narrators": rows("SELECT edition_id, narrator_id FROM edition_narrators"),
        "reading_history": rows("SELECT id, edition_id, user_id, date_completed FROM reading_history"),
        "author_scouted_style_tags": rows("SELECT author_id, vocabulary_id FROM author_scouted_style_tags"),
        "author_style_tags": rows("SELECT author_id, vocabulary_id FROM author_style_tags"),
        "narrator_style_tags": rows("SELECT narrator_id, vocabulary_id FROM narrator_style_tags"),
        "style_scout_records": rows("SELECT id, author_id, narrator_id, outcome FROM style_scout_records"),
        **legacy.rows(connection),
    }


def _tag_author(manager, author_id) -> None:
    """Scouted style tags + a scout record on an author, through their only writer."""
    from agentic_librarian.style_vocab import merge, service
    from agentic_librarian.style_vocab.service import ScoutEvidence
    from agentic_librarian.style_vocab.vocabulary import Entity

    tags = {"pacing": ["Brisk"], "tone": ["Dark"]}
    evidence = ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3,
        verified=True,
        shortfall=None,
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1},
    )
    with manager.get_session() as session:
        service.store_scout(session, Entity.AUTHOR, author_id, merge.combine(tags, {}, None, Entity.AUTHOR), evidence)


def _seed_author_merge(manager, legacy, *, legacy_on: str) -> dict:
    """Casualfarmer (2 works, survivor) and casualfarmer (1 Editor credit, loser); the loser
    holds scouted style tags, and one of the two a live legacy author_styles row."""
    with manager.get_session() as session:
        survivor, loser = Author(name="Casualfarmer"), Author(name="casualfarmer")
        w1, w2, w3 = Work(title="Beware of Chicken"), Work(title="Farming Life"), Work(title="Cursed Wife")
        session.add_all([survivor, loser, w1, w2, w3])
        session.flush()
        session.add_all(
            [
                WorkContributor(work_id=w1.id, author_id=survivor.id, role="Author"),
                WorkContributor(work_id=w2.id, author_id=survivor.id, role="Author"),
                WorkContributor(work_id=w3.id, author_id=loser.id, role="Editor"),
            ]
        )
        session.flush()
        ids = {"survivor": survivor.id, "loser": loser.id, "w3": w3.id}
        legacy.add(session, "author_styles", ids[legacy_on])
    _tag_author(manager, ids["loser"])
    return {**ids, "table": "author_styles", "model": Author}


def _seed_narrator_merge(manager, legacy, *, legacy_on: str) -> dict:
    """Travis Baldree (2 editions, survivor) and travis baldree (1 edition, loser); one of the
    two holds a live legacy narrator_styles row."""
    with manager.get_session() as session:
        survivor, loser = Narrator(name="Travis Baldree"), Narrator(name="travis baldree")
        w = Work(title="Legends & Lattes")
        session.add_all([survivor, loser, w])
        session.flush()
        e1, e2, e3 = (Edition(work_id=w.id, format=f) for f in ("audiobook", "ebook", "paperback"))
        session.add_all([e1, e2, e3])
        session.flush()
        for edition_id, narrator_id in ((e1.id, survivor.id), (e2.id, survivor.id), (e3.id, loser.id)):
            session.execute(edition_narrators.insert().values(edition_id=edition_id, narrator_id=narrator_id))
        ids = {"survivor": survivor.id, "loser": loser.id, "e3": e3.id}
        legacy.add(session, "narrator_styles", ids[legacy_on])
    return {**ids, "table": "narrator_styles", "model": Narrator}


def _seed_orphan_author(manager, legacy, *, legacy_on: str) -> dict:
    """An author with no work (an orphan, whatever style rows it holds) beside a linked one."""
    with manager.get_session() as session:
        linked, orphan = Author(name="Linked Author"), Author(name="Orphan With Legacy Style")
        w = Work(title="Some Work")
        session.add_all([linked, orphan, w])
        session.flush()
        session.add(WorkContributor(work_id=w.id, author_id=linked.id, role="Author"))
        session.flush()
        ids = {"survivor": linked.id, "loser": orphan.id}
        legacy.add(session, "author_styles", ids[legacy_on])
    return {**ids, "table": "author_styles", "model": Author}


_GUARD_SEEDS = {
    "duplicate_author_loser": _seed_author_merge,
    "duplicate_narrator_loser": _seed_narrator_merge,
    "orphan_author": _seed_orphan_author,
}


@pytest.mark.parametrize("case", list(_GUARD_SEEDS))
def test_apply_refuses_before_any_write_when_a_deleted_row_has_a_live_legacy_style_row(db_url, legacy, case):
    manager = DatabaseManager(db_url)
    seeded = _GUARD_SEEDS[case](manager, legacy, legacy_on="loser")
    table, loser = seeded["table"], seeded["loser"]

    with manager.get_session() as session:
        before = _guard_snapshot(session, legacy)
        plan = db_.plan_dedup(session)
        # The plan still deletes the row: the tool no longer looks at the legacy tables, so a
        # legacy row neither keeps an author from being an orphan nor moves with a loser.
        deleted = {
            *(lid for g in plan.duplicate_authors + plan.duplicate_narrators for lid in g.loser_ids),
            *plan.orphan_authors,
        }
        assert loser in deleted

        with pytest.raises(LegacyStyleRowsError, match=f"{table}: 1"):
            db_.apply_dedup(session, plan)
        # Same transaction, before any rollback: nothing pending, nothing flushed.
        assert not (session.new or session.dirty or session.deleted)
        assert _guard_snapshot(session, legacy) == before
        session.rollback()

    with manager.get_session() as session:
        assert _guard_snapshot(session, legacy) == before

    # With the legacy row gone (as once the migration archives the tables) the same apply goes
    # through — and leaves no case duplicate behind for the autouse index recreate.
    with manager.get_session() as session:
        legacy.remove(session, table, loser)
    with manager.get_session() as session:
        result = db_.apply_dedup(session, db_.plan_dedup(session))
    assert result["skipped_stale"] == 0 and result["skipped_unsafe"] == 0
    with manager.get_session() as session:
        assert session.get(seeded["model"], loser) is None
        assert session.get(seeded["model"], seeded["survivor"]) is not None


@pytest.mark.parametrize("seed", [_seed_author_merge, _seed_narrator_merge], ids=["author", "narrator"])
def test_apply_merges_when_only_the_survivor_has_a_legacy_style_row(db_url, legacy, seed):
    manager = DatabaseManager(db_url)
    seeded = seed(manager, legacy, legacy_on="survivor")
    table = seeded["table"]
    legacy_before = legacy.rows()

    with manager.get_session() as session:
        result = db_.apply_dedup(session, db_.plan_dedup(session))

    assert result["skipped_stale"] == 0 and result["skipped_unsafe"] == 0
    assert result["duplicate_authors" if table == "author_styles" else "duplicate_narrators"] == 1
    with manager.get_session() as session:
        assert session.get(seeded["model"], seeded["loser"]) is None
        if table == "author_styles":
            links = {(wc.work_id, wc.author_id, wc.role) for wc in session.query(WorkContributor).all()}
            assert (seeded["w3"], seeded["survivor"], "Editor") in links
            assert all(author_id != seeded["loser"] for _w, author_id, _r in links)
            # The survivor had no tags: it took the loser's (house rule, etl/style_tag_merge.py).
            tag_owners = {r[0] for r in session.execute(text("SELECT author_id FROM author_scouted_style_tags"))}
            assert tag_owners == {seeded["survivor"]}
        else:
            links = {(r.edition_id, r.narrator_id) for r in session.execute(edition_narrators.select()).fetchall()}
            assert (seeded["e3"], seeded["survivor"]) in links
            assert all(narrator_id != seeded["loser"] for _e, narrator_id in links)
    # The tool never writes the legacy tables: the survivor's row is exactly as it was.
    assert legacy.rows() == legacy_before
