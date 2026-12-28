"""db_integration tests for the works-merge APPLY step (H2, Spec 2026-07-14 "Merge
composition" / "Gate" / item 6): compose_cluster_merge (READ ONLY composition), the op-tagged
token gate (works_merge_tokens / works_merge_delta), the report round-trip
(write_works_merge_apply_report / parse_works_merge_report), and apply_works_merge itself (THE
USER GATE — re-plans fresh, refuses on drift, executes in one transaction).

Kept as a sibling to test/integration/test_works_merge.py (H1's detection-only tests) rather
than extending that file: H1 asserts purely on plan_works_merge's read-only detection output;
this file additionally seeds mutable child rows (editions, reading_history, suggestions,
work_tropes, work_contributors, detected_duplicates) and asserts on real DB
mutation, so keeping the seeding/assertion shapes separate avoids the two concerns bleeding
into one giant fixture file.

House rule: case-driven tests are parametrized (pytest.mark.parametrize), never a for-loop
inside a single test body."""

from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.legacy_styles import LegacyStyleRowsError
from agentic_librarian.db.models import (
    Author,
    AuthorStyleTag,
    DetectedDuplicate,
    Edition,
    Narrator,
    ReadingHistory,
    Suggestions,
    ToRead,
    Trope,
    User,
    Work,
    WorkContributor,
    WorkTrope,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.style_vocab import merge as style_merge
from agentic_librarian.style_vocab import service as style_service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.legacy_style_tables import live_legacy_style_tables

pytestmark = pytest.mark.db_integration

# scripts/clean_catalog.py is an operator script, not a package module: loaded by path, as
# test_dedup_backfill.py does, so the round trip below runs the real CLI.
_spec = importlib.util.spec_from_file_location(
    "clean_catalog", Path(__file__).resolve().parents[2] / "scripts" / "clean_catalog.py"
)
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)


def _work(title: str, *, deep_enriched_at=None) -> Work:
    return Work(title=title, deep_enriched_at=deep_enriched_at)


def _second_user(session) -> User:
    """DEFAULT_USER_ID is auto-seeded by conftest's autouse fixture; multi-user
    reading_history/suggestions collision tests need a SECOND, distinct user row."""
    user = User(email=f"{uuid4()}@example.test")
    session.add(user)
    session.flush()
    return user


def test_lone_loser_edition_repoints_onto_survivor_no_collision(db_url):
    """Simplest composition shape: survivor has no edition at all, loser has one ebook
    edition. compose_cluster_merge must plan a whole-edition repoint (no format collision to
    resolve), never an edition merge."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = _work("Beware of Chicken")
        session.add_all([survivor, loser])
        session.flush()
        loser_edition = Edition(work_id=loser.id, isbn_13="9781039452275", format="ebook")
        session.add(loser_edition)
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_isbn",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.survivor_id == survivor.id
        assert comp.loser_ids == [loser.id]
        assert comp.repoint_edition_ids == [loser_edition.id]
        assert comp.merge_editions == []
        assert comp.dropped_duplicate_reads == 0


@pytest.mark.parametrize(
    "case_name, fmt",
    [
        ("named_format_collision", "ebook"),
        ("null_format_collision_nulls_not_distinct", None),
    ],
)
def test_edition_format_collision_merges_instead_of_repointing(db_url, case_name, fmt):
    """uq_editions_work_format collision (including the NULLS-NOT-DISTINCT NULL-to-NULL case,
    per the CLAUDE.md brief): the loser edition must NOT repoint — it must be folded into an
    EditionMergeGroup targeting the survivor's existing same-format edition."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_edition = Edition(work_id=survivor.id, format=fmt)
        loser_edition = Edition(work_id=loser.id, format=fmt)
        session.add_all([survivor_edition, loser_edition])
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.repoint_edition_ids == []
        assert len(comp.merge_editions) == 1
        mg = comp.merge_editions[0]
        assert mg.survivor_id == survivor_edition.id
        assert mg.loser_ids == [loser_edition.id]


def test_edition_merge_repoints_reading_history_no_collision(db_url):
    """A read event on the loser edition, no colliding date on the survivor's edition -> the
    read is repointed onto the survivor's edition, never dropped."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_edition = Edition(work_id=survivor.id, format="ebook")
        loser_edition = Edition(work_id=loser.id, format="ebook")
        session.add_all([survivor_edition, loser_edition])
        session.flush()
        rh = ReadingHistory(edition_id=loser_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1))
        session.add(rh)
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        mg = comp.merge_editions[0]
        assert mg.repoint_reading_history == [rh.id]
        assert mg.delete_reading_history == []
        assert comp.dropped_duplicate_reads == 0


def test_edition_merge_drops_duplicate_read_same_user_edition_date(db_url):
    """The exact same read event recorded on both works (same user, same date_completed) lands
    on the same survivor edition once repointed -> keep the survivor's pre-existing row, drop
    the loser's, count it under dropped_duplicate_reads. Never silently lose OR duplicate a read."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_edition = Edition(work_id=survivor.id, format="ebook")
        loser_edition = Edition(work_id=loser.id, format="ebook")
        session.add_all([survivor_edition, loser_edition])
        session.flush()
        survivor_rh = ReadingHistory(
            edition_id=survivor_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1)
        )
        loser_rh = ReadingHistory(edition_id=loser_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 1, 1))
        session.add_all([survivor_rh, loser_rh])
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        mg = comp.merge_editions[0]
        assert mg.repoint_reading_history == []
        assert mg.delete_reading_history == [loser_rh.id]
        assert comp.dropped_duplicate_reads == 1


def test_edition_merge_drops_duplicate_narrator_link_keeps_repoints_new(db_url):
    """edition_narrators PK collision (survivor edition already has this narrator) -> drop the
    loser's link (no history to lose, it's a plain link); a DIFFERENT narrator on the loser
    edition repoints cleanly."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_edition = Edition(work_id=survivor.id, format="audiobook")
        loser_edition = Edition(work_id=loser.id, format="audiobook")
        session.add_all([survivor_edition, loser_edition])
        session.flush()
        shared_narrator = Narrator(name="Michael Kramer")
        new_narrator = Narrator(name="Someone Else")
        session.add_all([shared_narrator, new_narrator])
        session.flush()
        session.execute(
            edition_narrators.insert().values(edition_id=survivor_edition.id, narrator_id=shared_narrator.id)
        )
        session.execute(edition_narrators.insert().values(edition_id=loser_edition.id, narrator_id=shared_narrator.id))
        session.execute(edition_narrators.insert().values(edition_id=loser_edition.id, narrator_id=new_narrator.id))
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        mg = comp.merge_editions[0]
        assert set(mg.repoint_narrators) == {(loser_edition.id, new_narrator.id)}
        assert set(mg.delete_narrators) == {(loser_edition.id, shared_narrator.id)}


# --------------------------------------------------------------------------------------------
# 2. Suggestions
# --------------------------------------------------------------------------------------------


def test_suggestion_repoints_when_no_active_collision(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        s = Suggestions(work_id=loser.id, user_id=DEFAULT_USER_ID, status="Suggested")
        session.add(s)
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.repoint_suggestion_ids == [s.id]
        assert comp.drop_duplicate_suggestion_ids == []


def test_suggestion_drops_duplicate_on_active_collision(db_url):
    """uq_suggestions_active collision (same user, both work_ids -> same survivor work_id):
    keep the survivor's pre-existing active suggestion, drop the loser's."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_s = Suggestions(work_id=survivor.id, user_id=DEFAULT_USER_ID, status="Suggested")
        loser_s = Suggestions(work_id=loser.id, user_id=DEFAULT_USER_ID, status="Suggested")
        session.add_all([survivor_s, loser_s])
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.repoint_suggestion_ids == []
        assert comp.drop_duplicate_suggestion_ids == [loser_s.id]


def test_non_suggested_status_always_repoints_never_drops(db_url):
    """Accepted/Rejected suggestions carry no active-uniqueness constraint — always repoint,
    even if the survivor already has an Accepted/Rejected row for that user."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_s = Suggestions(work_id=survivor.id, user_id=DEFAULT_USER_ID, status="Accepted")
        loser_s = Suggestions(work_id=loser.id, user_id=DEFAULT_USER_ID, status="Accepted")
        session.add_all([survivor_s, loser_s])
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.repoint_suggestion_ids == [loser_s.id]
        assert comp.drop_duplicate_suggestion_ids == []


# --------------------------------------------------------------------------------------------
# 3. Trope / style link union
# --------------------------------------------------------------------------------------------


def test_trope_link_union_copies_missing_drops_existing(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        shared_trope = Trope(name="Found Family")
        new_trope = Trope(name="Chosen One")
        session.add_all([shared_trope, new_trope])
        session.flush()
        session.add(WorkTrope(work_id=survivor.id, trope_id=shared_trope.id, justification="scout said so"))
        session.add(WorkTrope(work_id=loser.id, trope_id=shared_trope.id, justification="also scout"))
        session.add(
            WorkTrope(work_id=loser.id, trope_id=new_trope.id, relevance_score=0.9, justification="unique to loser")
        )
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.drop_trope_links == [(loser.id, shared_trope.id)]
        assert comp.copy_trope_links == [(loser.id, new_trope.id, 0.9, "unique to loser")]


# --------------------------------------------------------------------------------------------
# 4. Contributors: union by (author_id, role) + the #142 malformed-author carve-out
# --------------------------------------------------------------------------------------------


def test_contributor_union_copies_new_author_role_drops_exact_duplicate(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        shared_author = Author(name="Brandon Sanderson")
        new_author = Author(name="Someone Else")
        session.add_all([shared_author, new_author])
        session.flush()
        session.add(WorkContributor(work_id=survivor.id, author_id=shared_author.id, role="Author"))
        session.add(WorkContributor(work_id=loser.id, author_id=shared_author.id, role="Author"))
        session.add(WorkContributor(work_id=loser.id, author_id=new_author.id, role="Author"))
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.drop_contributors == [(loser.id, shared_author.id, "Author")]
        assert comp.copy_contributors == [(new_author.id, "Author")]
        assert comp.malformed_author_candidates == []


def test_malformed_author_casefold_duplicate_not_copied_reported_only(db_url):
    """#142: a DIFFERENT Author row on the loser case-folds equal (after stripping) to an
    Author already contributing to the survivor under a DIFFERENT author_id -> do NOT copy the
    link, report the author id under malformed_author_candidates, never mutate the Author row.

    The two names must be DB-distinct under uq_authors_name_lower (a raw `lower(name)` unique
    index, no strip/casefold — the two rows in this test really can coexist on a real prod
    schema) while still comparing equal under this module's own `.strip().casefold()` check —
    a leading-space artifact (the realistic #142 shape: dirty import data) does exactly that:
    lower(' casualfarmer') != lower('casualfarmer') at the DB level, but
    ' CasualFarmer'.strip().casefold() == 'CasualFarmer'.strip().casefold()."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Beware of Chicken")
        loser = _work("Beware of Chicken")
        session.add_all([survivor, loser])
        session.flush()
        clean_author = Author(name="CasualFarmer")
        dirty_author = Author(name=" CasualFarmer")  # leading-space artifact, DB-distinct
        session.add_all([clean_author, dirty_author])
        session.flush()
        session.add(WorkContributor(work_id=survivor.id, author_id=clean_author.id, role="Author"))
        session.add(WorkContributor(work_id=loser.id, author_id=dirty_author.id, role="Author"))
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_isbn",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.copy_contributors == []
        assert comp.drop_contributors == []
        assert comp.malformed_author_candidates == [dirty_author.id]

        # No Author mutation whatsoever — report-only.
        assert session.get(Author, dirty_author.id) is not None
        assert session.get(Author, dirty_author.id).name == " CasualFarmer"


# --------------------------------------------------------------------------------------------
# 5. detected_duplicates: deleted before Work rows, unconditional on loser-id match either side
# --------------------------------------------------------------------------------------------


def test_detected_duplicate_rows_referencing_loser_are_planned_for_deletion(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Calling Bullshit: The Art of Skepticism")
        loser = _work("Calling Bullshit")
        session.add_all([survivor, loser])
        session.flush()
        session.add(DetectedDuplicate(work_id_a=loser.id, work_id_b=survivor.id, source="deep_pass_redirect"))
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_detected_duplicates",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.delete_detection_pairs == [(loser.id, survivor.id)]


def test_detected_duplicate_row_against_unrelated_work_still_planned_for_deletion(db_url):
    """A loser named in a detection row against a work id OUTSIDE this cluster (a stale
    detection) is still planned for deletion — unconditional on loser-id match, either side,
    per the spec's item 6."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Calling Bullshit: The Art of Skepticism")
        loser = _work("Calling Bullshit")
        unrelated = _work("Some Unrelated Book")
        session.add_all([survivor, loser, unrelated])
        session.flush()
        session.add(DetectedDuplicate(work_id_a=loser.id, work_id_b=unrelated.id, source="deep_pass_redirect"))
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser.id],
            titles=[survivor.title, loser.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert comp.delete_detection_pairs == [(loser.id, unrelated.id)]


# --------------------------------------------------------------------------------------------
# 6. Loser Work rows deleted last (composition-level: just the planned id list)
# --------------------------------------------------------------------------------------------


def test_delete_work_ids_is_exactly_the_loser_set(db_url):
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn")
        loser1 = _work("Mistborn")
        loser2 = _work("Mistborn")
        session.add_all([survivor, loser1, loser2])
        session.flush()

        cluster = db_.WorksMergeCluster(
            class_name="works_same_identity",
            work_ids=[survivor.id, loser1.id, loser2.id],
            titles=[survivor.title, loser1.title, loser2.title],
            survivor_id=survivor.id,
        )
        comp = db_.compose_cluster_merge(session, cluster)

        assert set(comp.delete_work_ids) == {loser1.id, loser2.id}
        assert survivor.id not in comp.delete_work_ids


# --------------------------------------------------------------------------------------------
# 7. apply_works_merge itself — THE USER GATE. plan -> report -> apply, driven through the real
# functions end to end (mirrors test/integration/test_fallback_repair.py's e2e shapes).
# --------------------------------------------------------------------------------------------


def test_beware_shaped_full_e2e_through_apply(db_url):
    """The brief's canonical shape: two works sharing an ISBN AND edition format (works_same_isbn
    class, ALSO an edition-format collision -> merge_edition), reads split across two users plus
    one user with reads on BOTH works (one date collides with an existing survivor read, one is
    distinct), an active suggestion on the loser, richer survivor tropes plus one loser-only
    trope (relevance/justification carried), and detected_duplicates rows in BOTH orders.
    Asserts: one work survives; every read is preserved or counted dropped; the suggestion is
    repointed; the trope union is exact; both detection rows are gone; the EXACT per-op counts
    map (including merge_edition >= 1); the orphan-author pointer; and a fresh re-plan converges
    to zero clusters."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        second_user = _second_user(session)

        survivor = _work("Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = _work("Beware of Chicken")
        session.add_all([survivor, loser])
        session.flush()

        survivor_edition = Edition(work_id=survivor.id, isbn_13="9781039452275", format="ebook")
        loser_edition = Edition(work_id=loser.id, isbn_13="9781039452275", format="ebook")
        session.add_all([survivor_edition, loser_edition])
        session.flush()

        # second_user: one read, only on the loser -> distinct -> repoint.
        session.add(
            ReadingHistory(edition_id=loser_edition.id, user_id=second_user.id, date_completed=date(2024, 3, 1))
        )
        # DEFAULT_USER_ID: a read on the survivor, AND two reads on the loser — one whose date
        # collides with the survivor's own read (dropped-as-duplicate), one whose date is
        # distinct (repointed).
        session.add(
            ReadingHistory(edition_id=survivor_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2023, 1, 1))
        )
        session.add(
            ReadingHistory(edition_id=loser_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2023, 1, 1))
        )
        session.add(
            ReadingHistory(edition_id=loser_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 5, 5))
        )
        session.flush()

        session.add(Suggestions(work_id=loser.id, user_id=second_user.id, status="Suggested"))
        session.flush()

        survivor_trope_1 = Trope(name="Found Family")
        survivor_trope_2 = Trope(name="Chosen One")
        loser_only_trope = Trope(name="Slow Burn")
        session.add_all([survivor_trope_1, survivor_trope_2, loser_only_trope])
        session.flush()
        session.add(WorkTrope(work_id=survivor.id, trope_id=survivor_trope_1.id, justification="scout said so"))
        session.add(WorkTrope(work_id=survivor.id, trope_id=survivor_trope_2.id, justification="scout said so too"))
        session.add(
            WorkTrope(
                work_id=loser.id,
                trope_id=loser_only_trope.id,
                relevance_score=0.75,
                justification="loser-only context",
            )
        )
        session.flush()

        session.add(DetectedDuplicate(work_id_a=loser.id, work_id_b=survivor.id, source="deep_pass_redirect"))
        session.add(DetectedDuplicate(work_id_a=survivor.id, work_id_b=loser.id, source="deep_pass_redirect"))
        session.flush()

        # --- plan + report ---
        clusters = db_.plan_works_merge(session)
        assert clusters.summary()["works_same_isbn"] == 1
        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        # --- apply ---
        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied == {
            "repoint_edition": 0,
            "merge_edition": 1,
            "repoint_read": 2,
            "drop_duplicate_read": 1,
            "repoint_narrator": 0,
            "drop_narrator": 0,
            "repoint_suggestion": 1,
            "drop_duplicate_suggestion": 0,
            "repoint_to_read": 0,
            "drop_duplicate_to_read": 0,
            "relink_to_read": 0,
            "copy_link": 1,
            "drop_link": 0,
            "copy_contributor": 0,
            "drop_contributor": 0,
            "delete_detection": 2,
            "move_style_tags": 0,
            "drop_style_tags": 0,
            "recompute_author_profile": 0,
            "move_series_link": 0,
            "drop_series_link": 0,
            "replace_series_link": 0,
            "delete_work": 1,
            "retitle_survivor": 0,
            "skipped_stale": 0,
            "orphaned_authors_pointer": 0,
        }

        assert session.query(Work).count() == 1
        assert session.get(Work, survivor.id) is not None
        assert session.get(Work, loser.id) is None
        assert session.get(Edition, loser_edition.id) is None

        remaining_reads = session.query(ReadingHistory).all()
        assert len(remaining_reads) == 3  # one dropped-as-duplicate, none silently lost
        assert all(rh.edition_id == survivor_edition.id for rh in remaining_reads)
        read_keys = {(rh.user_id, rh.date_completed) for rh in remaining_reads}
        assert read_keys == {
            (second_user.id, date(2024, 3, 1)),
            (DEFAULT_USER_ID, date(2023, 1, 1)),
            (DEFAULT_USER_ID, date(2024, 5, 5)),
        }

        suggestion = session.query(Suggestions).filter_by(user_id=second_user.id).one()
        assert suggestion.work_id == survivor.id

        survivor_tropes = {
            (wt.trope_id, wt.relevance_score, wt.justification)
            for wt in session.query(WorkTrope).filter_by(work_id=survivor.id).all()
        }
        assert survivor_tropes == {
            (survivor_trope_1.id, 1.0, "scout said so"),
            (survivor_trope_2.id, 1.0, "scout said so too"),
            (loser_only_trope.id, 0.75, "loser-only context"),
        }
        assert session.query(WorkTrope).filter_by(work_id=loser.id).all() == []

        assert session.query(DetectedDuplicate).count() == 0

        converged = db_.plan_works_merge(session)
        assert converged.summary() == {
            "works_same_isbn": 0,
            "works_same_isbn_title_mismatch": 0,
            "works_same_identity": 0,
            "works_lookup_rule": 0,
            "works_lookup_rule_conflict": 0,
            "works_lookup_rule_other_label": 0,
            "works_conflict_blocked": 0,
            "works_detected_duplicates": 0,
            "works_same_series_position": 0,
            "works_fuzzy_report_only": 0,
            "ignored_self_detections": 0,
        }


def test_drift_refusal_e2e_full_snapshot_equality(db_url):
    """A SEPARATE duplicate pair mints between the reviewed dry-run and apply — refuses (drift
    error carrying the delta + a fresh report path) and changes NOTHING: a full snapshot across
    works/editions/reading_history/suggestions/work_tropes/detected_duplicates is byte-identical
    before and after the refused apply (mirrors test_fallback_repair.py's drift test)."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn", deep_enriched_at=datetime(2026, 1, 1, tzinfo=UTC))
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        session.add(Edition(work_id=survivor.id, isbn_13="9780765311788", format="ebook"))
        session.add(Edition(work_id=loser.id, isbn_13="9780765311788", format="audiobook"))
        session.flush()

        clusters = db_.plan_works_merge(session)
        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        # live traffic in the gap: a brand-new duplicate pair appears, unrelated to the reviewed
        # cluster.
        new_a = _work("Elantris", deep_enriched_at=datetime(2026, 1, 1, tzinfo=UTC))
        new_b = _work("Elantris")
        session.add_all([new_a, new_b])
        session.flush()
        session.add(DetectedDuplicate(work_id_a=new_a.id, work_id_b=new_b.id, source="deep_pass_redirect"))
        session.flush()

        def _snapshot():
            return {
                "works": {(w.id, w.title) for w in session.query(Work).all()},
                "editions": {(e.id, e.work_id, e.isbn_13, e.format) for e in session.query(Edition).all()},
                "reading_history": {
                    (rh.id, rh.edition_id, rh.user_id, rh.date_completed) for rh in session.query(ReadingHistory).all()
                },
                "suggestions": {(s.id, s.work_id, s.user_id, s.status) for s in session.query(Suggestions).all()},
                "work_tropes": {
                    (wt.work_id, wt.trope_id, wt.relevance_score, wt.justification)
                    for wt in session.query(WorkTrope).all()
                },
                "detected_duplicates": {(d.work_id_a, d.work_id_b) for d in session.query(DetectedDuplicate).all()},
            }

        before = _snapshot()

        with pytest.raises(db_.WorksMergeDriftError, match="drifted") as exc_info:
            db_.apply_works_merge(session, report_path)
        session.flush()

        assert any(
            t.startswith("delete_work:") and (str(new_a.id) in t or str(new_b.id) in t) for t in exc_info.value.delta
        )
        assert exc_info.value.fresh_report_path.exists()
        fresh_reviewable = db_.parse_works_merge_report(exc_info.value.fresh_report_path.read_text(encoding="utf-8"))
        assert exc_info.value.delta <= fresh_reviewable  # every delta token is present, re-reviewable

        after = _snapshot()
        assert after == before


def test_fuzzy_only_cluster_never_consumes_tokens_through_apply(db_url):
    """A fuzzy-only cluster (no shared ISBN, no shared identity, no detected_duplicates row —
    the ONLY edge is title similarity) appears in the plan/report but apply consumes ZERO tokens
    from it and never composes it — the structural exclusion (applyable_works_merge_clusters
    never includes fuzzy_report_only) holds all the way through the gate, both works survive."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        author_a = Author(name="Author A")
        author_b = Author(name="Author B")
        work_a = _work("Calling Bullshit Now")
        work_b = _work("Calling Bullshit")
        session.add_all([author_a, author_b, work_a, work_b])
        session.flush()
        # DIFFERENT authors (keeps this OUT of works_same_identity), no ISBN (OUT of
        # works_same_isbn), no detected_duplicates row -> the only edge left is fuzzy title
        # similarity.
        session.add(WorkContributor(work_id=work_a.id, author_id=author_a.id, role="Author"))
        session.add(WorkContributor(work_id=work_b.id, author_id=author_b.id, role="Author"))
        session.flush()

        clusters = db_.plan_works_merge(session)
        assert clusters.summary() == {
            "works_same_isbn": 0,
            "works_same_isbn_title_mismatch": 0,
            "works_same_identity": 0,
            "works_lookup_rule": 0,
            "works_lookup_rule_conflict": 0,
            "works_lookup_rule_other_label": 0,
            "works_conflict_blocked": 0,
            "works_detected_duplicates": 0,
            "works_same_series_position": 0,
            "works_fuzzy_report_only": 1,
            "ignored_self_detections": 0,
        }

        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        assert compositions == []  # fuzzy is structurally never composed

        report_path = db_.write_works_merge_apply_report(clusters, compositions)
        report_text = report_path.read_text(encoding="utf-8")
        assert "NEVER APPLIED" in report_text
        assert "Calling Bullshit" in report_text

        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied["delete_work"] == 0
        assert session.get(Work, work_a.id) is not None
        assert session.get(Work, work_b.id) is not None


def test_identity_cluster_merges_through_apply_no_shared_isbn(db_url):
    """We-Are-Legion-shaped: punctuation-variant titles + shared author, no shared ISBN at all
    -> works_same_identity, merged through the real apply gate."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        author = Author(name="Dennis E. Taylor")
        w1 = _work("We Are Legion (We Are Bob)")
        w2 = _work("We are Legion; We are Bob", deep_enriched_at=datetime(2026, 6, 1, tzinfo=UTC))
        session.add_all([author, w1, w2])
        session.flush()
        session.add(WorkContributor(work_id=w1.id, author_id=author.id, role="Author"))
        session.add(WorkContributor(work_id=w2.id, author_id=author.id, role="Author"))
        session.flush()

        clusters = db_.plan_works_merge(session)
        assert clusters.summary()["works_same_identity"] == 1
        assert clusters.summary()["works_same_isbn"] == 0

        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied["delete_work"] == 1
        assert applied["drop_contributor"] == 1  # shared (author, role) pair, not duplicated
        assert applied["copy_contributor"] == 0
        assert session.query(Work).count() == 1
        survivor = session.query(Work).one()
        assert survivor.id == w2.id  # deep_enriched_at newest wins the survivor tiebreak
        assert session.query(WorkContributor).filter_by(work_id=survivor.id).count() == 1

        converged = db_.plan_works_merge(session)
        assert converged.summary()["works_same_identity"] == 0


def test_narrator_union_through_apply_repoint_and_drop(db_url):
    """Format-collision merge (both editions 'audiobook') where the loser edition carries a
    narrator absent on the survivor edition (repoint_narrator) AND a narrator already shared
    with the survivor (drop_narrator) — both paths execute and count through the real apply
    gate, not just compose_cluster_merge's plan."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        survivor = _work("Mistborn", deep_enriched_at=datetime(2026, 1, 1, tzinfo=UTC))
        loser = _work("Mistborn")
        session.add_all([survivor, loser])
        session.flush()
        survivor_edition = Edition(work_id=survivor.id, isbn_13="9780765311788", format="audiobook")
        loser_edition = Edition(work_id=loser.id, isbn_13="9780765311788", format="audiobook")
        session.add_all([survivor_edition, loser_edition])
        session.flush()

        shared_narrator = Narrator(name="Michael Kramer")
        new_narrator = Narrator(name="Someone Else")
        session.add_all([shared_narrator, new_narrator])
        session.flush()
        session.execute(
            edition_narrators.insert().values(edition_id=survivor_edition.id, narrator_id=shared_narrator.id)
        )
        session.execute(edition_narrators.insert().values(edition_id=loser_edition.id, narrator_id=shared_narrator.id))
        session.execute(edition_narrators.insert().values(edition_id=loser_edition.id, narrator_id=new_narrator.id))
        session.flush()

        clusters = db_.plan_works_merge(session)
        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied["merge_edition"] == 1
        assert applied["repoint_narrator"] == 1
        assert applied["drop_narrator"] == 1
        assert session.get(Edition, loser_edition.id) is None

        remaining_narrators = {
            row.narrator_id
            for row in session.execute(
                select(edition_narrators.c.narrator_id).where(edition_narrators.c.edition_id == survivor_edition.id)
            ).all()
        }
        assert remaining_narrators == {shared_narrator.id, new_narrator.id}


# --------------------------------------------------------------------------------------------
# 8. H3 hardening (2026-07-15, real prod dry-run): the ISBN-title-mismatch gate through the
# REAL apply path — the exact false-merge shapes the dry-run caught must survive the actual
# apply gate correctly, not just the pure planner.
# --------------------------------------------------------------------------------------------


def test_beware_shaped_triple_apply_merges_only_equal_pair_sequel_untouched(db_url):
    """The prod shape through the ACTUAL apply gate: {BoC, BoC, BoC2} all sharing one ISBN.
    apply_works_merge must merge ONLY the two equal-fold 'Beware of Chicken' works; the sequel
    (mismatch, report-only) survives completely untouched — including its own edition and
    reading history — never folded into the merge."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        author = Author(name="CasualFarmer")
        boc_dirty = _work("Beware of Chicken")
        boc_clean = _work("Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        boc_2 = _work("Beware of Chicken 2")
        session.add_all([author, boc_dirty, boc_clean, boc_2])
        session.flush()
        session.add(WorkContributor(work_id=boc_dirty.id, author_id=author.id, role="Author"))
        session.add(WorkContributor(work_id=boc_clean.id, author_id=author.id, role="Author"))
        session.add(WorkContributor(work_id=boc_2.id, author_id=author.id, role="Author"))
        dirty_edition = Edition(work_id=boc_dirty.id, isbn_13="9781039452275", format="ebook")
        clean_edition = Edition(work_id=boc_clean.id, isbn_13="9781039452275", format="audiobook")
        sequel_edition = Edition(work_id=boc_2.id, isbn_13="9781039452275", format="ebook")
        session.add_all([dirty_edition, clean_edition, sequel_edition])
        session.flush()
        sequel_read = ReadingHistory(
            edition_id=sequel_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 6, 1)
        )
        session.add(sequel_read)
        session.flush()

        clusters = db_.plan_works_merge(session)
        assert clusters.summary()["works_same_isbn"] == 1
        assert boc_2.id in {wid for c in clusters.same_isbn_title_mismatch for wid in c.work_ids}

        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied["delete_work"] == 1
        assert session.query(Work).count() == 2

        # The sequel survived completely untouched — same id, same edition, same read.
        surviving_sequel = session.get(Work, boc_2.id)
        assert surviving_sequel is not None
        assert surviving_sequel.title == "Beware of Chicken 2"
        surviving_sequel_edition = session.get(Edition, sequel_edition.id)
        assert surviving_sequel_edition is not None
        assert surviving_sequel_edition.work_id == boc_2.id
        remaining_sequel_reads = session.query(ReadingHistory).filter_by(edition_id=sequel_edition.id).all()
        assert [rh.id for rh in remaining_sequel_reads] == [sequel_read.id]

        # Exactly one of {dirty, clean} survives — deep_enriched_at newest wins the tiebreak.
        assert session.get(Work, boc_dirty.id) is None
        assert session.get(Work, boc_clean.id) is not None

        converged = db_.plan_works_merge(session)
        assert converged.summary()["works_same_isbn"] == 0


def test_ender_shaped_chain_apply_is_a_no_op_snapshot_equality(db_url):
    """The prod dry-run's actual false-merge shape through the real apply gate: several
    DISTINCT books sharing one bogus ISBN. Zero applyable clusters means apply_works_merge
    composes and executes nothing for this chain — a full works/editions snapshot is
    byte-identical before and after."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        titles = ["Ender's Game", "Ender's Shadow", "Shadow of the Hegemon", "The Shadow Cabinet"]
        works = [_work(t) for t in titles]
        session.add_all(works)
        session.flush()
        for w in works:
            session.add(Edition(work_id=w.id, isbn_13="9780000000000", format="ebook"))
        session.flush()

        def _snapshot():
            return {
                "works": {(w.id, w.title) for w in session.query(Work).all()},
                "editions": {(e.id, e.work_id, e.isbn_13, e.format) for e in session.query(Edition).all()},
            }

        before = _snapshot()

        clusters = db_.plan_works_merge(session)
        assert db_.applyable_works_merge_clusters(clusters) == []
        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        assert compositions == []
        report_path = db_.write_works_merge_apply_report(clusters, compositions)

        applied = db_.apply_works_merge(session, report_path)
        session.flush()

        assert applied["delete_work"] == 0
        after = _snapshot()
        assert after == before


# --------------------------------------------------------------------------------------------
# Retired legacy style tables (ADR-087): the composition no longer copies or drops work_styles
# rows, but the tool ships before migration 7178d520873c archives them — in that window a live
# work_styles row still holds a foreign key to the loser Work. apply_works_merge must refuse
# inside its transaction, before its first write. These tests build that PRE-migration shape.
# --------------------------------------------------------------------------------------------


@pytest.fixture
def legacy(db_url):
    with live_legacy_style_tables(db_url) as tables:
        yield tables


def _seed_mistborn_pair(manager) -> dict:
    """Two 'Mistborn' works sharing an ISBN (works_same_isbn); the deep-enriched one survives.
    The loser carries a read, a suggestion, a trope link, a contributor and a detection."""
    with manager.get_session() as session:
        survivor = _work("Mistborn", deep_enriched_at=datetime(2026, 1, 1, tzinfo=UTC))
        loser = _work("Mistborn")
        author = Author(name="Brandon Sanderson")
        trope = Trope(name="Heist")
        session.add_all([survivor, loser, author, trope])
        session.flush()
        session.add(Edition(work_id=survivor.id, isbn_13="9780765311788", format="ebook"))
        loser_edition = Edition(work_id=loser.id, isbn_13="9780765311788", format="audiobook")
        session.add(loser_edition)
        session.flush()
        session.add_all(
            [
                ReadingHistory(edition_id=loser_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2024, 2, 2)),
                Suggestions(work_id=loser.id, user_id=DEFAULT_USER_ID, status="Suggested"),
                # Unjustified, so it does not outweigh deep_enriched_at in survivor selection.
                WorkTrope(work_id=loser.id, trope_id=trope.id, relevance_score=0.8, justification=None),
                WorkContributor(work_id=loser.id, author_id=author.id, role="Author"),
                DetectedDuplicate(work_id_a=loser.id, work_id_b=survivor.id, source="deep_pass_redirect"),
            ]
        )
        session.flush()
        return {"survivor": survivor.id, "loser": loser.id, "loser_edition": loser_edition.id, "author": author.id}


def _merge_snapshot(connection, legacy) -> dict[str, set]:
    """Every row of every table apply_works_merge may touch, read on `connection` (a session
    sees its own uncommitted transaction)."""

    def rows(sql: str) -> set:
        return {tuple(r) for r in connection.execute(text(sql))}

    return {
        "works": rows("SELECT id, title FROM works"),
        "editions": rows("SELECT id, work_id, isbn_13, format FROM editions"),
        "reading_history": rows("SELECT id, edition_id, user_id, date_completed FROM reading_history"),
        "suggestions": rows("SELECT id, work_id, user_id, status FROM suggestions"),
        "work_tropes": rows("SELECT work_id, trope_id, relevance_score, justification FROM work_tropes"),
        "work_contributors": rows("SELECT work_id, author_id, role FROM work_contributors"),
        "detected_duplicates": rows("SELECT work_id_a, work_id_b FROM detected_duplicates"),
        "edition_narrators": rows("SELECT edition_id, narrator_id FROM edition_narrators"),
        "work_style_tags": rows("SELECT work_id, vocabulary_id FROM work_style_tags"),
        "edition_style_tags": rows("SELECT edition_id, vocabulary_id FROM edition_style_tags"),
        "style_scout_records": rows("SELECT id, work_id, edition_id FROM style_scout_records"),
        **legacy.rows(connection),
    }


def _reviewed_report(manager, tmp_path):
    with manager.get_session() as session:
        clusters = db_.plan_works_merge(session)
        compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
        return db_.write_works_merge_apply_report(clusters, compositions, reports_dir=tmp_path)


def test_apply_refuses_before_any_write_when_a_loser_work_has_a_live_legacy_style_row(db_url, legacy, tmp_path):
    manager = DatabaseManager(db_url)
    ids = _seed_mistborn_pair(manager)
    with manager.get_session() as session:
        legacy.add(session, "work_styles", ids["loser"])
    report_path = _reviewed_report(manager, tmp_path)
    assert f"delete_work:{ids['loser']}" in db_.parse_works_merge_report(report_path.read_text(encoding="utf-8"))

    with manager.get_session() as session:
        before = _merge_snapshot(session, legacy)
        with pytest.raises(LegacyStyleRowsError, match="work_styles: 1"):
            db_.apply_works_merge(session, report_path)
        # Same transaction, before any rollback: nothing pending, nothing flushed.
        assert not (session.new or session.dirty or session.deleted)
        assert _merge_snapshot(session, legacy) == before
        session.rollback()
    with manager.get_session() as session:
        assert _merge_snapshot(session, legacy) == before

    # As once the migration archives the tables: the same reviewed report then applies.
    with manager.get_session() as session:
        legacy.remove(session, "work_styles", ids["loser"])
    with manager.get_session() as session:
        applied = db_.apply_works_merge(session, report_path)
    assert applied["delete_work"] == 1 and applied["skipped_stale"] == 0
    with manager.get_session() as session:
        assert session.get(Work, ids["loser"]) is None


def test_apply_merges_when_only_the_survivor_has_a_legacy_style_row(db_url, legacy, tmp_path):
    manager = DatabaseManager(db_url)
    ids = _seed_mistborn_pair(manager)
    with manager.get_session() as session:
        legacy.add(session, "work_styles", ids["survivor"])
    legacy_before = legacy.rows()
    report_path = _reviewed_report(manager, tmp_path)

    with manager.get_session() as session:
        applied = db_.apply_works_merge(session, report_path)

    assert applied == {
        "repoint_edition": 1,
        "merge_edition": 0,
        "repoint_read": 0,
        "drop_duplicate_read": 0,
        "repoint_narrator": 0,
        "drop_narrator": 0,
        "repoint_suggestion": 1,
        "drop_duplicate_suggestion": 0,
        "repoint_to_read": 0,
        "drop_duplicate_to_read": 0,
        "relink_to_read": 0,
        "copy_link": 1,
        "drop_link": 0,
        "copy_contributor": 1,
        "drop_contributor": 0,
        "delete_detection": 1,
        "move_style_tags": 0,
        "drop_style_tags": 0,
        "recompute_author_profile": 0,
        "move_series_link": 0,
        "drop_series_link": 0,
        "replace_series_link": 0,
        "delete_work": 1,
        "retitle_survivor": 0,
        "skipped_stale": 0,
        "orphaned_authors_pointer": 0,
    }
    with manager.get_session() as session:
        assert session.get(Work, ids["loser"]) is None
        assert session.get(Edition, ids["loser_edition"]).work_id == ids["survivor"]
        assert {(wc.work_id, wc.author_id) for wc in session.query(WorkContributor).all()} == {
            (ids["survivor"], ids["author"])
        }
        assert {wt.work_id for wt in session.query(WorkTrope).all()} == {ids["survivor"]}
        assert {s.work_id for s in session.query(Suggestions).all()} == {ids["survivor"]}
        assert session.query(DetectedDuplicate).count() == 0
    # The tool never writes the legacy tables: the survivor's row is exactly as it was.
    assert legacy.rows() == legacy_before


# --------------------------------------------------------------------------------------------
# 8. works_lookup_rule (GH #285) through the REAL CLI, as the operator runs it: `--merge-works`
# (the dry run and its report file), then `--merge-works-apply --yes --report <that file>` — two
# separate invocations of clean_catalog.main against Postgres. Made-up books and readers.
#
# No migration is involved: the class adds one column-explicit read of works, authors and
# work_contributors, tables the tool already reads, so there is no earlier schema to rehearse
# (CLAUDE.md rule 11); test_works_merge_to_read.py still runs the whole tool on its pre-state.
# --------------------------------------------------------------------------------------------

_SEEDED_AT = datetime(2026, 3, 1, tzinfo=UTC)


@pytest.fixture
def reports(db_url, monkeypatch, tmp_path):
    """clean_catalog.main pointed at the test database, writing its reports under tmp_path. The
    test database is on localhost, which the apply refuses as not prod: that one check is
    replaced; every other guard and the whole gate run as they are."""
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "data" / "reports"


def _credit(session, work: Work, *authors: Author) -> None:
    session.add_all([WorkContributor(work_id=work.id, author_id=author.id, role="Author") for author in authors])


def _seed_lookup_catalog(db_url) -> dict[str, UUID]:
    """Two pairs the lookup treats as one book, and two pairs it does not.

    - "Glass Orchard" / "Glass Orchard (The Tidewrights, #1)", one author. The labelled copy
      is the enriched one; the bare copy holds the reader's rows: a read on an ebook edition
      (the survivor has an ebook too), a pitch, a To Read entry and a trope link of its own.
    - "The Salt Clock" / "The Salt Clock (Lanternfall, #1)": two author rows that differ by
      punctuation, both credited on both copies. The BARE copy is the enriched one, so the
      merge deletes the labelled title.
    - "Emberfall" / "Emberfall: Secret History": a subtitle, two different books.
    - "Hollow Tide (Marrow Coast, #1)" / "... #2": two volumes.
    """
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        reader = _second_user(session)
        mara, dotted, plain = Author(name="Mara Ellison"), Author(name="R.T. Vance"), Author(name="RT Vance")
        orchard, orchard_labelled = _work("Glass Orchard"), _work("Glass Orchard (The Tidewrights, #1)")
        clock, clock_labelled = _work("The Salt Clock"), _work("The Salt Clock (Lanternfall, #1)")
        ember, ember_history = _work("Emberfall"), _work("Emberfall: Secret History")
        tide_one, tide_two = _work("Hollow Tide (Marrow Coast, #1)"), _work("Hollow Tide (Marrow Coast, #2)")
        found_family, heist, slow_burn, locked_room = (
            Trope(name=name) for name in ("Found Family", "Heist", "Slow Burn", "Locked Room")
        )
        works = [orchard, orchard_labelled, clock, clock_labelled, ember, ember_history, tide_one, tide_two]
        session.add_all([mara, dotted, plain, *works, found_family, heist, slow_burn, locked_room])
        session.flush()

        _credit(session, orchard, mara)
        _credit(session, orchard_labelled, mara)
        _credit(session, clock, dotted, plain)
        _credit(session, clock_labelled, dotted, plain)
        for work in (ember, ember_history, tide_one, tide_two):
            _credit(session, work, mara)

        session.add_all(
            [
                WorkTrope(work_id=orchard_labelled.id, trope_id=found_family.id, justification="scouted"),
                WorkTrope(work_id=orchard_labelled.id, trope_id=heist.id, justification="scouted"),
                # Unjustified: it does not count toward survivor selection, and it must be carried over.
                WorkTrope(work_id=orchard.id, trope_id=slow_burn.id, relevance_score=0.5, justification=None),
                WorkTrope(work_id=clock.id, trope_id=locked_room.id, justification="scouted"),
            ]
        )
        kept_edition = Edition(work_id=orchard_labelled.id, format="ebook")
        merged_edition = Edition(work_id=orchard.id, format="ebook")
        moved_edition = Edition(work_id=clock_labelled.id, format="audiobook")
        session.add_all([kept_edition, merged_edition, moved_edition])
        session.flush()

        read = ReadingHistory(edition_id=merged_edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2025, 4, 4))
        pitch = Suggestions(work_id=orchard.id, user_id=DEFAULT_USER_ID, status="Suggested", justification="why")
        saved = ToRead(
            user_id=reader.id,
            work_id=orchard.id,
            source="reader",
            state="saved",
            created_at=_SEEDED_AT,
            updated_at=_SEEDED_AT,
        )
        session.add_all([read, pitch, saved])
        session.flush()

        ids = {
            "reader": reader.id,
            "mara": mara.id,
            "dotted": dotted.id,
            "plain": plain.id,
            "orchard": orchard.id,
            "orchard_labelled": orchard_labelled.id,
            "clock": clock.id,
            "clock_labelled": clock_labelled.id,
            "ember": ember.id,
            "ember_history": ember_history.id,
            "tide_one": tide_one.id,
            "tide_two": tide_two.id,
            "found_family": found_family.id,
            "heist": heist.id,
            "slow_burn": slow_burn.id,
            "locked_room": locked_room.id,
            "kept_edition": kept_edition.id,
            "merged_edition": merged_edition.id,
            "moved_edition": moved_edition.id,
            "read": read.id,
            "pitch": pitch.id,
            "saved": saved.id,
        }
    manager.engine.dispose()
    return ids


_CATALOG_TABLES = {
    "works": "SELECT id, title FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "editions": "SELECT id, work_id, format FROM editions",
    "reading_history": "SELECT id, edition_id, user_id, date_completed FROM reading_history",
    "suggestions": "SELECT id, work_id, user_id, status FROM suggestions",
    "to_read": "SELECT id, user_id, work_id, state, suggestion_id, updated_at FROM to_read",
    "work_tropes": "SELECT work_id, trope_id, relevance_score, justification FROM work_tropes",
    "detected_duplicates": "SELECT work_id_a, work_id_b FROM detected_duplicates",
}


def _catalog_snapshot(db_url) -> dict[str, set]:
    """Every row of every table the merge may touch for these seeds, read on its own connection
    (what is committed, not what a test session holds)."""
    engine = create_engine(db_url)
    try:
        with engine.connect() as connection:
            return {
                table: {tuple(row) for row in connection.execute(text(sql))} for table, sql in _CATALOG_TABLES.items()
            }
    finally:
        engine.dispose()


def _counts(printed: str, header: str) -> dict[str, int]:
    """The "<name> <count>" lines that follow `header` in a report or in the CLI's output."""
    lines = printed.splitlines()
    out: dict[str, int] = {}
    for line in lines[lines.index(header) + 1 :]:
        parts = line.split()
        if len(parts) != 2 or not parts[1].isdigit():
            break
        out[parts[0]] = int(parts[1])
    return out


def _why(ids: dict[str, UUID], a: str, b: str, detail: str) -> str:
    first, second = sorted((ids[a], ids[b]), key=str)
    return f"    why: {first} + {second}: works_lookup_rule ({detail})"


def _dry_run(reports: Path, capsys) -> tuple[Path, str, str]:
    """Run `--merge-works`; returns the report it wrote, the path as the CLI printed it for the
    apply command (what the operator copies), and the report's text."""
    before = set(reports.glob("works-merge-*.txt")) if reports.exists() else set()
    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (report,) = set(reports.glob("works-merge-*.txt")) - before
    (apply_line,) = [line for line in out.splitlines() if line.startswith("apply with: ")]
    printed_path = apply_line.removeprefix("apply with: --merge-works-apply --yes --report ")
    assert Path(printed_path).resolve() == report.resolve()
    return report, printed_path, report.read_text(encoding="utf-8")


_NO_CLUSTERS = {
    "works_same_isbn": 0,
    "works_same_isbn_title_mismatch": 0,
    "works_same_identity": 0,
    "works_lookup_rule": 0,
    "works_lookup_rule_conflict": 0,
    "works_lookup_rule_other_label": 0,
    "works_conflict_blocked": 0,
    "works_detected_duplicates": 0,
    "works_same_series_position": 0,
    "works_fuzzy_report_only": 0,
    "ignored_self_detections": 0,
}

_NOTHING_APPLIED = {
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
    "skipped_stale": 0,
    "orphaned_authors_pointer": 0,
}


def test_cli_dry_run_lists_exactly_the_label_pairs_with_their_reasons_and_apply_merges_them(db_url, reports, capsys):
    ids = _seed_lookup_catalog(db_url)
    seeded = _catalog_snapshot(db_url)

    report, printed_path, plan = _dry_run(reports, capsys)

    # The dry run changed nothing.
    assert _catalog_snapshot(db_url) == seeded

    # The plan: the two label pairs and nothing else. The subtitle pair and the two volumes
    # are in no class, applyable or report-only, and no token names them.
    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule": 2}
    assert sorted(line for line in plan.splitlines() if line.startswith("    why: ")) == sorted(
        [
            _why(
                ids,
                "orchard",
                "orchard_labelled",
                "title_without_label: 'Glass Orchard' is 'Glass Orchard (The Tidewrights, #1)' "
                "without its trailing label; author 'Mara Ellison'",
            ),
            _why(
                ids,
                "clock",
                "clock_labelled",
                "title_without_label: 'The Salt Clock' is 'The Salt Clock (Lanternfall, #1)' "
                "without its trailing label; author 'R.T. Vance' / 'RT Vance'",
            ),
        ]
    )
    for title in ("Emberfall", "Hollow Tide"):
        assert title not in plan
    tokens = db_.parse_works_merge_report(plan)
    for name in ("ember", "ember_history", "tide_one", "tide_two"):
        assert not any(str(ids[name]) in token for token in tokens)
    assert {token for token in tokens if token.startswith(("merge_cluster:", "delete_work:"))} == {
        f"merge_cluster:{ids['orchard_labelled']}:{[str(ids['orchard'])]}",
        f"delete_work:{ids['orchard']}",
        f"merge_cluster:{ids['clock']}:{[str(ids['clock_labelled'])]}",
        f"delete_work:{ids['clock_labelled']}",
    }
    # PR #303 review: the enriched Salt Clock is the bare one. It used to keep its bare title
    # and the labelled one was deleted with the loser; it takes the labelled title, as an
    # operation of its own in the plan and the tokens. The labelled Glass Orchard keeps its own.
    assert "    survivor takes title 'The Salt Clock (Lanternfall, #1)' (was 'The Salt Clock')" in plan.splitlines()
    assert "    survivor keeps title 'Glass Orchard (The Tidewrights, #1)'" in plan.splitlines()
    assert {token for token in tokens if token.startswith(("retitle_survivor:", "keep_title:"))} == {
        f"retitle_survivor:{(ids['clock'], 'The Salt Clock', 'The Salt Clock (Lanternfall, #1)')}",
        f"keep_title:{(ids['orchard_labelled'], 'Glass Orchard (The Tidewrights, #1)')}",
    }
    assert not any(line.startswith(("    NOTE", "    CONFLICT", "    MIXED")) for line in plan.splitlines())
    clock_before = _work_row(db_url, ids["clock"])

    # Apply, a second invocation, given the path the dry run printed.
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == {
        **_NOTHING_APPLIED,
        "merge_edition": 1,  # the bare Glass Orchard's ebook into the survivor's ebook
        "repoint_read": 1,
        "repoint_edition": 1,  # the labelled Salt Clock's audiobook
        "repoint_suggestion": 1,
        "repoint_to_read": 1,
        "copy_link": 1,
        "drop_contributor": 3,  # one author on Glass Orchard, both spellings on The Salt Clock
        "delete_work": 2,
        "retitle_survivor": 1,
    }

    # Everything the merge promises, and nothing else: the labelled Glass Orchard keeps its
    # title, the bare Salt Clock takes the labelled one, the reader's rows are on the survivor,
    # no author row is created, renamed or deleted, both spellings stay credited once each, and
    # the four other works are as seeded.
    gone = {ids["orchard"], ids["clock_labelled"]}
    retitled = {(ids["clock"], "The Salt Clock"): (ids["clock"], "The Salt Clock (Lanternfall, #1)")}
    assert _work_row(db_url, ids["clock"]) == {**clock_before, "title": "The Salt Clock (Lanternfall, #1)"}
    assert _catalog_snapshot(db_url) == {
        "works": {retitled.get(row, row) for row in seeded["works"] if row[0] not in gone},
        "authors": seeded["authors"],
        "work_contributors": {row for row in seeded["work_contributors"] if row[0] not in gone},
        "editions": {
            (ids["kept_edition"], ids["orchard_labelled"], "ebook"),
            (ids["moved_edition"], ids["clock"], "audiobook"),
        },
        "reading_history": {(ids["read"], ids["kept_edition"], DEFAULT_USER_ID, date(2025, 4, 4))},
        "suggestions": {(ids["pitch"], ids["orchard_labelled"], DEFAULT_USER_ID, "Suggested")},
        # updated_at is the reader's last change, not the merge's.
        "to_read": {(ids["saved"], ids["reader"], ids["orchard_labelled"], "saved", None, _SEEDED_AT)},
        "work_tropes": {
            (ids["orchard_labelled"], ids["found_family"], 1.0, "scouted"),
            (ids["orchard_labelled"], ids["heist"], 1.0, "scouted"),
            (ids["orchard_labelled"], ids["slow_burn"], 0.5, None),
            (ids["clock"], ids["locked_room"], 1.0, "scouted"),
        },
        "detected_duplicates": set(),
    }
    assert (ids["orchard_labelled"], "Glass Orchard (The Tidewrights, #1)") in seeded["works"]
    assert (ids["clock"], "The Salt Clock") in seeded["works"]

    # A new dry run finds nothing left to merge.
    _report, _path, converged = _dry_run(reports, capsys)
    assert _counts(converged, "summary:") == _NO_CLUSTERS
    assert db_.parse_works_merge_report(converged) == set()


def _a_new_label_pair(session, ids: dict[str, UUID]) -> set[str]:
    harbour, harbour_labelled = _work("Ninth Harbour"), _work("Ninth Harbour (Low Tide, #3)")
    session.add_all([harbour, harbour_labelled])
    session.flush()
    _credit(session, harbour, session.get(Author, ids["mara"]))
    _credit(session, harbour_labelled, session.get(Author, ids["mara"]))
    survivor, loser = sorted((harbour.id, harbour_labelled.id), key=str)
    return {f"merge_cluster:{survivor}:{[str(loser)]}", f"delete_work:{loser}"}


def _the_reader_saves_the_surviving_copy_too(session, ids: dict[str, UUID]) -> set[str]:
    """The reviewed plan repoints the reader's entry on the bare copy; with an active entry of
    theirs on the survivor it would be dropped instead: another operation on the same row."""
    session.add(
        ToRead(
            user_id=ids["reader"],
            work_id=ids["orchard_labelled"],
            source="reader",
            state="saved",
            created_at=_SEEDED_AT,
            updated_at=_SEEDED_AT,
        )
    )
    return {f"drop_duplicate_to_read:{ids['saved']}"}


def _the_bare_copy_becomes_the_survivor(session, ids: dict[str, UUID]) -> set[str]:
    """Three justified tropes on the bare Glass Orchard outweigh the labelled copy's two."""
    tropes = [Trope(name=name) for name in ("Sea Voyage", "Old Rivals", "Buried Letter")]
    session.add_all(tropes)
    session.flush()
    session.add_all([WorkTrope(work_id=ids["orchard"], trope_id=trope.id, justification="scouted") for trope in tropes])
    return {
        f"merge_cluster:{ids['orchard']}:{[str(ids['orchard_labelled'])]}",
        f"delete_work:{ids['orchard_labelled']}",
    }


def _the_losers_label_changes(session, ids: dict[str, UUID]) -> set[str]:
    """PR #303 review: the reviewed plan gives the bare Salt Clock the loser's title. Another
    title on the loser is another title on the survivor."""
    session.get(Work, ids["clock_labelled"]).title = "The Salt Clock (Lanternfall, #2)"
    return {f"retitle_survivor:{(ids['clock'], 'The Salt Clock', 'The Salt Clock (Lanternfall, #2)')}"}


def _the_survivors_title_changes(session, ids: dict[str, UUID]) -> set[str]:
    """Still the same pair by the lookup's rule; not the title the reviewer saw replaced. The
    new title is the survivor's own title with the label, so it differs as well."""
    session.get(Work, ids["clock"]).title = "Salt Clock"
    return {f"retitle_survivor:{(ids['clock'], 'Salt Clock', 'Salt Clock (Lanternfall, #1)')}"}


def _the_survivor_gets_a_label_of_its_own(session, ids: dict[str, UUID]) -> set[str]:
    """The reviewed retitle no longer happens: the title the survivor keeps is a new token."""
    session.get(Work, ids["clock"]).title = "The Salt Clock (Lanternfall, #1)"
    return {f"keep_title:{(ids['clock'], 'The Salt Clock (Lanternfall, #1)')}"}


@pytest.mark.parametrize(
    "drift, works_left",
    [
        (_a_new_label_pair, 7),
        (_the_reader_saves_the_surviving_copy_too, 6),
        (_the_bare_copy_becomes_the_survivor, 6),
        (_the_losers_label_changes, 6),
        (_the_survivors_title_changes, 6),
        (_the_survivor_gets_a_label_of_its_own, 6),
    ],
)
def test_cli_apply_refuses_and_changes_nothing_when_the_catalog_moved_after_the_review(
    db_url, reports, capsys, drift, works_left
):
    ids = _seed_lookup_catalog(db_url)
    reviewed, printed_path, _plan = _dry_run(reports, capsys)

    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        unreviewed = drift(session, ids)
    manager.engine.dispose()
    drifted = _catalog_snapshot(db_url)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 1
    out = capsys.readouterr().out
    assert "REFUSING --merge-works-apply" in out
    assert "applied:" not in out
    printed = {line.strip() for line in out.splitlines()}
    assert unreviewed <= printed  # the operations nobody reviewed are named
    assert _catalog_snapshot(db_url) == drifted

    # The refusal wrote a report of the plan as it now is; reviewing and applying THAT one works.
    (fresh,) = set(reports.glob("works-merge-*.txt")) - {reviewed}
    assert fresh.name in out
    assert unreviewed <= db_.parse_works_merge_report(fresh.read_text(encoding="utf-8"))
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(fresh)]) == 0
    assert "applied:" in capsys.readouterr().out
    assert len(_catalog_snapshot(db_url)["works"]) == works_left


def test_cli_lists_a_bare_title_beside_two_volumes_and_never_merges_them(db_url, reports, capsys):
    """A bare "Hollow Tide" is one book with each volume by the lookup's rule, and the volumes
    are two books: the three are listed for the operator and no token names them."""
    ids = _seed_lookup_catalog(db_url)
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        bare = _work("Hollow Tide")
        session.add(bare)
        session.flush()
        _credit(session, bare, session.get(Author, ids["mara"]))
        bare_id = bare.id
    manager.engine.dispose()
    trio = {bare_id, ids["tide_one"], ids["tide_two"]}

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule": 2, "works_lookup_rule_conflict": 1}
    assert "=== works_lookup_rule_conflict (1)  (NEVER APPLIED — operator triage only) ===" in plan.splitlines()
    conflict_reasons = [line for line in plan.splitlines() if "works_lookup_rule_conflict (" in line and "why:" in line]
    assert len(conflict_reasons) == 2
    assert all(str(bare_id) in line for line in conflict_reasons)
    assert sum(line.startswith("    CONFLICT: ") and "two different books" in line for line in plan.splitlines()) == 1
    tokens = db_.parse_works_merge_report(plan)
    assert not any(str(work_id) in token for work_id in trio for token in tokens)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:")["delete_work"] == 2
    after = _catalog_snapshot(db_url)
    assert {row[0] for row in after["works"]} >= trio
    assert {row for row in after["work_contributors"] if row[0] in trio} == {
        (work_id, ids["mara"], "Author") for work_id in trio
    }


# --------------------------------------------------------------------------------------------
# 9. PR #303 review, through the same CLI round trip: a conflict is never hidden or merged
# through another class, and a surviving bare title takes the one series label among its losers.
# --------------------------------------------------------------------------------------------

BARE, VOLUME_ONE, VOLUME_TWO = "Hollow Tide", "Hollow Tide (Marrow Coast, #1)", "Hollow Tide (Marrow Coast, #2)"
OPERATOR, REDIRECT = "operator", "deep_pass_redirect"
_READ_ON = {"bare": date(2024, 1, 5), "one": date(2024, 2, 6), "two": date(2024, 3, 7)}


def _seed_hollow_tide(
    db_url,
    *,
    feed: list[tuple[str, str, str]],
    enriched: str,
    authors: dict[str, str] | None = None,
) -> dict[str, UUID]:
    """A bare title beside two volumes of it, and detected_duplicates rows (work, work, source)
    between the named works. `enriched` names the work with a justified trope: it is the
    survivor of any cluster it is in, so every run takes the same branch.

    Every work carries what a merge has to move: an ebook edition, a read on it (the default
    reader, a date of its own) and a pitch (a reader of its own). The pitch on volume one gives
    the bare title as its reason ("because you loved Hollow Tide")."""
    authors = authors or dict.fromkeys(("bare", "one", "two"), "Mara Ellison")
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        rows = {name: Author(name=name) for name in sorted(set(authors.values()))}
        works = {"bare": _work(BARE), "one": _work(VOLUME_ONE), "two": _work(VOLUME_TWO)}
        trope = Trope(name="Sea Voyage")
        readers = {"bare": None, "one": _second_user(session), "two": _second_user(session)}
        session.add_all([*rows.values(), trope, *works.values()])
        session.flush()
        ids: dict[str, UUID] = {}
        for name, work in works.items():
            _credit(session, work, rows[authors[name]])
            edition = Edition(work_id=work.id, format="ebook")
            session.add(edition)
            session.flush()
            read = ReadingHistory(edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=_READ_ON[name])
            pitch = Suggestions(
                work_id=work.id,
                user_id=readers[name].id if readers[name] is not None else DEFAULT_USER_ID,
                status="Suggested",
                justification="why",
                because_title=BARE if name == "one" else None,
            )
            session.add_all([read, pitch])
            session.flush()
            ids.update(
                {name: work.id, f"{name}_edition": edition.id, f"{name}_read": read.id, f"{name}_pitch": pitch.id}
            )
            ids[f"{name}_reader"] = pitch.user_id
        session.add(WorkTrope(work_id=works[enriched].id, trope_id=trope.id, justification="scouted"))
        for a, b, source in feed:
            session.add(DetectedDuplicate(work_id_a=works[a].id, work_id_b=works[b].id, source=source))
        session.flush()
    manager.engine.dispose()
    return ids


def _section(plan: str, title: str) -> list[str]:
    """The lines of one class's section of the report."""
    lines = plan.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(f"=== {title} ("))
    return lines[start : lines.index("", start)]


def _work_row(db_url, work_id: UUID) -> dict:
    """Every column of one works row."""
    engine = create_engine(db_url)
    try:
        with engine.connect() as connection:
            return dict(
                connection.execute(text("SELECT * FROM works WHERE id = :id"), {"id": work_id}).mappings().one()
            )
    finally:
        engine.dispose()


def _feed_rows(db_url) -> set[tuple]:
    engine = create_engine(db_url)
    try:
        with engine.connect() as connection:
            return {
                tuple(row)
                for row in connection.execute(text("SELECT work_id_a, work_id_b, source FROM detected_duplicates"))
            }
    finally:
        engine.dispose()


def _different_books(ids: dict[str, UUID]) -> str:
    first, second = sorted((ids["one"], ids["two"]), key=str)
    titles = {ids["one"]: VOLUME_ONE, ids["two"]: VOLUME_TWO}
    return (
        f"    CONFLICT: {first} and {second} are two different books by the lookup's rule: "
        f"{titles[first]!r} / {titles[second]!r}"
    )


def test_cli_a_redirect_row_inside_a_conflict_merges_nothing_until_the_operator_promotes_the_pair(
    db_url, reports, capsys
):
    """PR #303 review. First probed case: a redirect row joins volume two to the bare copy. The
    conflict used to be listed as {bare, volume one} with one `why:` line, and the pair merged.

    A redirect row says nothing about which volume the bare copy is: the conflict is listed
    whole and the pair is blocked. Promoting that same ordered pair makes the row the
    operator's (it used to stay a redirect row, "already promoted"), and then it merges: every
    row the merge touches is asserted. The bare copy is the enriched one in both halves."""
    ids = _seed_hollow_tide(db_url, feed=[("two", "bare", REDIRECT)], enriched="bare")
    seeded = _catalog_snapshot(db_url)
    pair = f"  cluster: {sorted((ids['bare'], ids['two']), key=str)}"

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule_conflict": 1, "works_conflict_blocked": 1}
    conflict = _section(plan, "works_lookup_rule_conflict")
    assert f"  cluster: {sorted((ids['bare'], ids['one'], ids['two']), key=str)}" in conflict
    assert sum(line.startswith("    why: ") for line in conflict) == 2
    assert _different_books(ids) in conflict
    blocked = _section(plan, "works_conflict_blocked")
    assert pair in blocked
    first, second = sorted((ids["bare"], ids["two"]), key=str)
    assert (
        f"    CONFLICT: {first} + {second} are joined inside a works_lookup_rule_conflict group by a feed row from "
        "['deep_pass_redirect'] only: an operator-promoted pair (--promote-pair) is what resolves a conflict"
    ) in blocked
    assert db_.parse_works_merge_report(plan) == set()
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == _NOTHING_APPLIED
    assert _catalog_snapshot(db_url) == seeded

    # The operator promotes the very pair the redirect row names, in the same order.
    assert clean_catalog.main(["--promote-pair", str(ids["two"]), str(ids["bare"]), "--yes"]) == 0
    promoted = capsys.readouterr().out
    assert "promoted (the pair had a deep_pass_redirect row; its source is now operator): " in promoted
    assert _feed_rows(db_url) == {(ids["two"], ids["bare"], OPERATOR)}

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {
        **_NO_CLUSTERS,
        "works_lookup_rule_conflict": 1,
        "works_detected_duplicates": 1,
    }
    feed = _section(plan, "works_detected_duplicates")
    assert pair in feed
    assert sum("is also in a works_lookup_rule_conflict group" in line for line in feed) == 2
    assert any("works_detected_duplicates (source=operator; " in line for line in feed)
    assert _different_books(ids) in _section(plan, "works_lookup_rule_conflict")  # still listed whole
    assert f"    survivor takes title {VOLUME_TWO!r} (was {BARE!r})" in plan.splitlines()
    # The pitch on volume one gives "Hollow Tide" as its reason. That title is about to change,
    # and the new one is the same title to the read side (the series label aside): no cost.
    assert not any("pitch reasons (because_title)" in line for line in plan.splitlines())
    bare_before = _work_row(db_url, ids["bare"])

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == {
        **_NOTHING_APPLIED,
        "merge_edition": 1,
        "repoint_read": 1,
        "repoint_suggestion": 1,
        "drop_contributor": 1,
        "delete_detection": 1,
        "delete_work": 1,
        "retitle_survivor": 1,
    }
    assert _work_row(db_url, ids["bare"]) == {**bare_before, "title": VOLUME_TWO}
    mara = next(author_id for author_id, _name in seeded["authors"])
    assert _catalog_snapshot(db_url) == {
        "works": {(ids["bare"], VOLUME_TWO), (ids["one"], VOLUME_ONE)},
        "authors": seeded["authors"],
        "work_contributors": {(ids["bare"], mara, "Author"), (ids["one"], mara, "Author")},
        "editions": {(ids["bare_edition"], ids["bare"], "ebook"), (ids["one_edition"], ids["one"], "ebook")},
        "reading_history": {
            (ids["bare_read"], ids["bare_edition"], DEFAULT_USER_ID, _READ_ON["bare"]),
            (ids["two_read"], ids["bare_edition"], DEFAULT_USER_ID, _READ_ON["two"]),
            (ids["one_read"], ids["one_edition"], DEFAULT_USER_ID, _READ_ON["one"]),
        },
        "suggestions": {
            (ids["bare_pitch"], ids["bare"], ids["bare_reader"], "Suggested"),
            (ids["two_pitch"], ids["bare"], ids["two_reader"], "Suggested"),
            (ids["one_pitch"], ids["one"], ids["one_reader"], "Suggested"),
        },
        "to_read": set(),
        "work_tropes": seeded["work_tropes"],
        "detected_duplicates": set(),
    }
    # Two volumes are left: no pair, no conflict.
    _again, _path, after = _dry_run(reports, capsys)
    assert _counts(after, "summary:") == _NO_CLUSTERS


def test_cli_two_feed_rows_joining_a_bare_title_to_both_volumes_merge_nothing(db_url, reports, capsys):
    """Second probed case: all three merged into one work and the conflict section was empty.
    Operator rows here: two promotions cannot both be right."""
    ids = _seed_hollow_tide(db_url, feed=[("bare", "one", OPERATOR), ("two", "bare", OPERATOR)], enriched="bare")
    seeded = _catalog_snapshot(db_url)

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule_conflict": 1, "works_conflict_blocked": 1}
    trio = f"  cluster: {sorted((ids['bare'], ids['one'], ids['two']), key=str)}"
    for title in ("works_lookup_rule_conflict", "works_conflict_blocked"):
        section = _section(plan, title)
        assert section[0].endswith("(NEVER APPLIED — operator triage only) ===")
        assert trio in section and _different_books(ids) in section
    blocked = _section(plan, "works_conflict_blocked")
    assert sum("works_detected_duplicates (source=operator; " in line for line in blocked) == 2
    assert sum(line.startswith("    CONFLICT: ") for line in blocked) == 1
    assert db_.parse_works_merge_report(plan) == set()

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == _NOTHING_APPLIED
    assert _catalog_snapshot(db_url) == seeded


@pytest.mark.parametrize("enriched", ["bare", "one"])
def test_cli_two_volumes_joined_through_a_bare_copy_are_blocked_whichever_copy_is_enriched(
    db_url, reports, capsys, enriched
):
    """PR #303 review, final round. The bare copy is credited "Jamie Carrow" and the volumes
    "Jamie S. A. Carrow", so the lookup sees no conflict, and feed rows join all three. With
    volume one the best-enriched copy the three merged and volume two's read and pitch moved
    onto volume one, with no CONFLICT and no NOTE: the block looked at the survivor's title."""
    ids = _seed_hollow_tide(
        db_url,
        feed=[("bare", "one", OPERATOR), ("bare", "two", OPERATOR)],
        enriched=enriched,
        authors={"bare": "Jamie Carrow", "one": "Jamie S. A. Carrow", "two": "Jamie S. A. Carrow"},
    )
    seeded = _catalog_snapshot(db_url)

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_conflict_blocked": 1}
    first, second = sorted((ids["one"], ids["two"]), key=str)
    titles = {ids["one"]: VOLUME_ONE, ids["two"]: VOLUME_TWO}
    assert (
        f"    CONFLICT: {first} and {second} carry different series labels of one title: "
        f"{titles[first]!r} / {titles[second]!r}"
    ) in _section(plan, "works_conflict_blocked")
    assert db_.parse_works_merge_report(plan) == set()

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == _NOTHING_APPLIED
    assert _catalog_snapshot(db_url) == seeded


def test_cli_after_a_promoted_pair_is_merged_the_other_volume_is_not_offered_as_its_pair(db_url, reports, capsys):
    """The review's sequence. The three works are a conflict; the operator promotes (bare,
    volume one) with --promote-pair; the bare copy is the enriched one and survives. It used to
    keep its bare title, and the next dry run offered it and volume TWO as a clean applyable
    pair. The survivor takes volume one's label, a reviewed operation of its own."""
    ids = _seed_hollow_tide(db_url, feed=[], enriched="bare")
    _report, _path, before_promotion = _dry_run(reports, capsys)
    assert _counts(before_promotion, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule_conflict": 1}
    assert db_.parse_works_merge_report(before_promotion) == set()

    assert clean_catalog.main(["--promote-pair", str(ids["bare"]), str(ids["one"]), "--yes"]) == 0
    assert "\npromoted: " in capsys.readouterr().out
    assert _feed_rows(db_url) == {(ids["bare"], ids["one"], OPERATOR)}
    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {
        **_NO_CLUSTERS,
        "works_lookup_rule_conflict": 1,
        "works_detected_duplicates": 1,
    }
    retitle = f"retitle_survivor:{(ids['bare'], BARE, VOLUME_ONE)}"
    tokens = db_.parse_works_merge_report(plan)
    assert retitle in tokens
    assert not any(token.startswith("keep_title:") for token in tokens)
    assert not any(str(ids["two"]) in token for token in tokens)
    assert f"    survivor takes title {VOLUME_ONE!r} (was {BARE!r})" in plan.splitlines()
    survivor_before = _work_row(db_url, ids["bare"])
    volume_two_before = _work_row(db_url, ids["two"])

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")
    assert (applied["retitle_survivor"], applied["delete_work"], applied["delete_detection"]) == (1, 1, 1)
    assert applied["skipped_stale"] == 0

    # Of the survivor's row only the title changed.
    assert _work_row(db_url, ids["bare"]) == {**survivor_before, "title": VOLUME_ONE}
    assert _work_row(db_url, ids["two"]) == volume_two_before
    assert {row[0] for row in _catalog_snapshot(db_url)["works"]} == {ids["bare"], ids["two"]}

    # Round two: volume one (the survivor) and volume two are two books, and nothing pairs them.
    _report, _path, round_two = _dry_run(reports, capsys)
    assert _counts(round_two, "summary:") == _NO_CLUSTERS
    assert db_.parse_works_merge_report(round_two) == set()


def test_cli_apply_refuses_a_report_written_before_the_token_block_was_versioned(db_url, reports, capsys):
    """An older --merge-works wrote '== PLAN TOKENS =='. Its plan does not hold this version's
    operations, so the report is refused with what to do, and nothing changes."""
    _seed_lookup_catalog(db_url)
    reviewed, _printed, plan = _dry_run(reports, capsys)
    older = reports / "works-merge-older.txt"
    older.write_text(
        plan.replace(db_.PLAN_TOKENS_START, "== PLAN TOKENS ==").replace(db_.PLAN_TOKENS_END, "== END PLAN TOKENS =="),
        encoding="utf-8",
    )
    seeded = _catalog_snapshot(db_url)

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(older)]) == 1
    out = capsys.readouterr().out
    assert "REFUSING --merge-works-apply: report was written by an older version of this tool" in out
    assert "new --merge-works dry run" in out
    assert _catalog_snapshot(db_url) == seeded


# --------------------------------------------------------------------------------------------
# GH #285, once the lookup's kind-of-book label and the read side of a pitch's reason met this
# tool: "X" / "X: A Novel" is listed and never merged on the lookup's word, and the dry run
# counts only the pitch reasons the surviving title will not match.
# --------------------------------------------------------------------------------------------

_STALE_LINE = "    pitch reasons (because_title) naming a title the surviving work's title will not match: "


def _seed_pair(db_url, title_a: str, title_b: str, *, reasons: list[str]) -> dict[str, UUID]:
    """Two works by one author, the first enriched (it survives any merge of the two), each
    with an ebook edition; the default reader has read the SECOND. One pitch per entry of
    `reasons`, each by a reader of its own on a third book, with that `because_title`."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        author, trope = Author(name="Mara Ellison"), Trope(name="Sea Voyage")
        first, second, pitched = _work(title_a), _work(title_b), _work("A Pitched Book")
        session.add_all([author, trope, first, second, pitched])
        session.flush()
        _credit(session, first, author)
        _credit(session, second, author)
        session.add(WorkTrope(work_id=first.id, trope_id=trope.id, justification="scouted"))
        editions = [Edition(work_id=first.id, format="ebook"), Edition(work_id=second.id, format="ebook")]
        session.add_all(editions)
        session.flush()
        session.add(ReadingHistory(edition_id=editions[1].id, user_id=DEFAULT_USER_ID, date_completed=date(2025, 6, 6)))
        for reason in reasons:
            session.add(
                Suggestions(
                    work_id=pitched.id,
                    user_id=_second_user(session).id,
                    status="Suggested",
                    justification="why",
                    because_title=reason,
                )
            )
        session.flush()
        ids = {"first": first.id, "second": second.id}
    manager.engine.dispose()
    return ids


def _history_hit(db_url, reason: str):
    """What the To Read card's "because" line is decided from, for the default reader."""
    from agentic_librarian.pitches import service as pitches

    manager = DatabaseManager(db_url)
    try:
        with manager.get_session() as session:
            return pitches.history_titles(session, user_id=DEFAULT_USER_ID, titles=[reason]).get(
                " ".join(reason.lower().split())
            )
    finally:
        manager.engine.dispose()


def test_cli_a_kind_label_pair_is_listed_with_its_kind_and_merged_only_on_a_promotion(db_url, reports, capsys):
    """The lookup takes "Glass Orchard" and "Glass Orchard: A Novel" for one book; the label
    could as well be ": Stories". The dry run files the pair as report-only with the kind and
    the dropped label, plans nothing, and the apply changes nothing. The operator's promotion
    merges it, as a works_detected_duplicates cluster with a NOTE; the survivor keeps its
    title, and a reason naming the labelled title still finds the reader's book afterwards."""
    bare, labelled = "Glass Orchard", "Glass Orchard: A Novel"
    ids = _seed_pair(db_url, bare, labelled, reasons=[labelled])
    seeded = _catalog_snapshot(db_url)
    pair = sorted((ids["first"], ids["second"]), key=str)
    why = (
        f"{pair[0]} + {pair[1]}: works_lookup_rule_other_label (without_kind_label: 'Glass Orchard' is "
        "'Glass Orchard: A Novel' without ': A Novel'; author 'Mara Ellison')"
    )

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule_other_label": 1}
    section = _section(plan, "works_lookup_rule_other_label")
    assert section[0].endswith("(NEVER APPLIED — operator triage only) ===")
    assert f"  cluster: {pair}" in section
    assert f"    why: {why}" in section
    assert db_.parse_works_merge_report(plan) == set()
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == _NOTHING_APPLIED
    assert _catalog_snapshot(db_url) == seeded
    assert _history_hit(db_url, bare).title == labelled  # the read side already matches across the label

    assert clean_catalog.main(["--promote-pair", str(ids["first"]), str(ids["second"]), "--yes"]) == 0
    capsys.readouterr()
    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {
        **_NO_CLUSTERS,
        "works_lookup_rule_other_label": 1,
        "works_detected_duplicates": 1,
    }
    feed = _section(plan, "works_detected_duplicates")
    assert f"  cluster: {pair}" in feed
    assert (
        f"    NOTE: {pair[0]} + {pair[1]} are one title to the lookup only without ': A Novel' "
        "(without_kind_label), which this tool does not merge on: check that the label does not name another "
        "book (a collection, a memoir)"
    ) in feed
    tokens = db_.parse_works_merge_report(plan)
    assert f"keep_title:{(ids['first'], bare)}" in tokens
    assert not any(token.startswith("retitle_survivor:") for token in tokens)
    # The reason names the title that goes, and the surviving title matches it: no cost.
    assert not any(line.startswith(_STALE_LINE) for line in plan.splitlines())

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    applied = _counts(capsys.readouterr().out, "applied:")
    assert (applied["delete_work"], applied["delete_detection"], applied["retitle_survivor"]) == (1, 1, 0)
    assert applied["skipped_stale"] == 0
    assert _catalog_snapshot(db_url)["works"] >= {(ids["first"], bare)}
    assert ids["second"] not in {work_id for work_id, _title in _catalog_snapshot(db_url)["works"]}
    hit = _history_hit(db_url, labelled)
    assert (hit.work_id, hit.title) == (ids["first"], bare)


def test_cli_the_dry_run_counts_only_the_pitch_reasons_the_surviving_title_will_not_match(db_url, reports, capsys):
    """Two works with two titles the lookup does not pair, promoted by the operator: the
    survivor keeps "Salt Road" and "Brine Highway" goes. The reasons counted are the ones
    naming the title that goes (case and whitespace aside); a reason naming the surviving title,
    with or without its article, is not a cost. After the apply the read side agrees: the
    counted reason finds no book of the reader's, the other one does."""
    ids = _seed_pair(
        db_url,
        "Salt Road",
        "Brine Highway",
        reasons=["Brine Highway", "brine   HIGHWAY", "Salt Road", "The Salt Road", "Brine Highway: A Novel"],
    )
    assert clean_catalog.main(["--promote-pair", str(ids["first"]), str(ids["second"]), "--yes"]) == 0
    capsys.readouterr()
    assert _history_hit(db_url, "Brine Highway").work_id == ids["second"]

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:")["works_detected_duplicates"] == 1
    assert (
        f"{_STALE_LINE}2 (an estimate of how many stop showing, not a bound: counted by title across all readers, "
        "and only for this cluster's titles)"
    ) in plan.splitlines()
    assert "lookup's title rule" in plan  # the header says how a reason is matched

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:")["delete_work"] == 1
    assert _history_hit(db_url, "Brine Highway") is None
    kept = _history_hit(db_url, "The Salt Road")
    assert (kept.work_id, kept.title) == (ids["first"], "Salt Road")


@pytest.mark.parametrize("promoted_in_the_rows_order", [True, False])
def test_cli_a_redirect_row_on_a_kind_label_pair_merges_nothing_until_the_operator_promotes_it(
    db_url, reports, capsys, promoted_in_the_rows_order
):
    """A redirect row is written for two works with the same title. Beside "Glass Orchard" and
    "Glass Orchard: A Novel" it is stale, and nobody judged the label: the dry run used to plan
    the pair as works_detected_duplicates and the apply merged it. It is blocked, with its
    reason, and the apply changes nothing. The operator's promotion merges it, whether it takes
    the redirect row over (the same ordered pair) or adds a row of its own beside it; every row
    the merge touches is asserted."""
    bare, labelled = "Glass Orchard", "Glass Orchard: A Novel"
    ids = _seed_pair(db_url, bare, labelled, reasons=[])
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        session.add(DetectedDuplicate(work_id_a=ids["second"], work_id_b=ids["first"], source=REDIRECT))
    manager.engine.dispose()
    seeded = _catalog_snapshot(db_url)
    pair = sorted((ids["first"], ids["second"]), key=str)

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {
        **_NO_CLUSTERS,
        "works_lookup_rule_other_label": 1,
        "works_conflict_blocked": 1,
    }
    blocked = _section(plan, "works_conflict_blocked")
    assert blocked[0].endswith("(NEVER APPLIED — operator triage only) ===")
    assert f"  cluster: {pair}" in blocked
    assert (
        f"    CONFLICT: {pair[0]} + {pair[1]} are joined by a feed row from ['deep_pass_redirect'] only, and their "
        "titles are one title only without ': A Novel' (without_kind_label): the label can name another book and "
        "no operator has judged it; an operator-promoted pair (--promote-pair) is what merges them"
    ) in blocked
    assert any("works_detected_duplicates (source=deep_pass_redirect; " in line for line in blocked)
    assert sum("are one title to the lookup only without ': A Novel'" in line for line in blocked) == 1
    assert not any("<- survivor" in line for line in blocked)
    assert _section(plan, "works_detected_duplicates") == ["=== works_detected_duplicates (0) ==="]
    assert f"  cluster: {pair}" in _section(plan, "works_lookup_rule_other_label")  # still listed
    assert db_.parse_works_merge_report(plan) == set()
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == _NOTHING_APPLIED
    assert _catalog_snapshot(db_url) == seeded
    assert _feed_rows(db_url) == {(ids["second"], ids["first"], REDIRECT)}

    order = ("second", "first") if promoted_in_the_rows_order else ("first", "second")
    assert clean_catalog.main(["--promote-pair", str(ids[order[0]]), str(ids[order[1]]), "--yes"]) == 0
    promoted = capsys.readouterr().out.splitlines()
    if promoted_in_the_rows_order:
        assert any(
            line.startswith("promoted (the pair had a deep_pass_redirect row; its source is now operator): ")
            for line in promoted
        )
        feed_rows = {(ids["second"], ids["first"], OPERATOR)}
    else:
        assert any(line.startswith("promoted: ") for line in promoted)
        feed_rows = {(ids["second"], ids["first"], REDIRECT), (ids["first"], ids["second"], OPERATOR)}
    assert _feed_rows(db_url) == feed_rows

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {
        **_NO_CLUSTERS,
        "works_lookup_rule_other_label": 1,
        "works_detected_duplicates": 1,
    }
    feed = _section(plan, "works_detected_duplicates")
    assert f"  cluster: {pair}" in feed
    assert not any(line.startswith("    CONFLICT: ") for line in plan.splitlines())
    assert (
        f"    NOTE: {pair[0]} + {pair[1]} are one title to the lookup only without ': A Novel' "
        "(without_kind_label), which this tool does not merge on: check that the label does not name another "
        "book (a collection, a memoir)"
    ) in feed
    tokens = db_.parse_works_merge_report(plan)
    named = ("merge_cluster:", "delete_work:", "delete_detection:", "keep_title:", "retitle_survivor:")
    assert {token for token in tokens if token.startswith(named)} == {
        f"merge_cluster:{ids['first']}:{[str(ids['second'])]}",
        f"delete_work:{ids['second']}",
        f"keep_title:{(ids['first'], bare)}",
        *(f"delete_detection:{(a, b)}" for a, b, _source in feed_rows),
    }

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == {
        **_NOTHING_APPLIED,
        "merge_edition": 1,
        "repoint_read": 1,
        "drop_contributor": 1,
        "delete_detection": len(feed_rows),
        "delete_work": 1,
    }
    kept_edition = next(edition_id for edition_id, work_id, _fmt in seeded["editions"] if work_id == ids["first"])
    ((read_id, _loser_edition, reader_id, read_on),) = seeded["reading_history"]
    assert _catalog_snapshot(db_url) == {
        "works": {row for row in seeded["works"] if row[0] != ids["second"]},
        "authors": seeded["authors"],
        "work_contributors": {row for row in seeded["work_contributors"] if row[0] != ids["second"]},
        "editions": {row for row in seeded["editions"] if row[1] != ids["second"]},
        "reading_history": {(read_id, kept_edition, reader_id, read_on)},
        "suggestions": seeded["suggestions"],
        "to_read": set(),
        "work_tropes": seeded["work_tropes"],
        "detected_duplicates": set(),
    }
    assert (ids["first"], bare) in _catalog_snapshot(db_url)["works"]
    _again, _path, after = _dry_run(reports, capsys)
    assert _counts(after, "summary:") == _NO_CLUSTERS


# --------------------------------------------------------------------------------------------
# 10. The apply's printed counts against the plan's tokens. Prod, 2026-12-24: 16
# `recompute_author_profile:` tokens reviewed, `recompute_author_profile 23` printed. A token
# names an author once; the apply recomputed and counted the author once per cluster.
# --------------------------------------------------------------------------------------------

_BRISK_AND_DARK = {"pacing": ["Brisk"], "tone": ["Dark"]}
# Long before any run of this suite: a blend stamped later was recomputed by the apply.
_TAGGED_AT = datetime(2020, 1, 1, tzinfo=UTC)


def _tag_work(session, work_id: UUID, tags: dict[str, list[str]]) -> None:
    """Store a style-scout result for a work, as the scout does: the blended profile of each
    of its authors is recomputed, stamped `_TAGGED_AT`."""
    evidence = ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3,
        verified=True,
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1},
    )
    merged = style_merge.combine(tags, {}, None, Entity.WORK)
    style_service.store_scout(session, Entity.WORK, work_id, merged, evidence, now=_TAGGED_AT)


def test_cli_apply_recomputes_each_author_once_and_prints_the_number_of_tokens_the_plan_holds(db_url, reports, capsys):
    """Two label pairs by one author, the second co-written, each holding a tagged work. The
    plan lists the shared author under both clusters (three entries) and holds two
    `recompute_author_profile:` tokens. The apply prints 2, the number of tokens, and both
    authors' blends are recomputed from the merged catalog."""
    manager = DatabaseManager(db_url)
    with manager.get_session() as session:
        mara, tobin, trope = Author(name="Mara Ellison"), Author(name="Tobin Marsh"), Trope(name="Sea Voyage")
        orchard, orchard_labelled = _work("Glass Orchard"), _work("Glass Orchard (The Tidewrights, #1)")
        clock, clock_labelled = _work("The Salt Clock"), _work("The Salt Clock (Lanternfall, #1)")
        session.add_all([mara, tobin, trope, orchard, orchard_labelled, clock, clock_labelled])
        session.flush()
        _credit(session, orchard, mara)
        _credit(session, orchard_labelled, mara)
        _credit(session, clock, mara, tobin)
        _credit(session, clock_labelled, mara, tobin)
        # The labelled copies are the enriched ones: they survive and keep their titles.
        session.add_all(
            [
                WorkTrope(work_id=orchard_labelled.id, trope_id=trope.id, justification="scouted"),
                WorkTrope(work_id=clock_labelled.id, trope_id=trope.id, justification="scouted"),
            ]
        )
        session.flush()
        _tag_work(session, orchard.id, _BRISK_AND_DARK)  # the loser's tags: they move to the survivor
        _tag_work(session, clock_labelled.id, _BRISK_AND_DARK)  # the survivor's own
        session.flush()
        ids = {
            "mara": mara.id,
            "tobin": tobin.id,
            "orchard": orchard.id,
            "orchard_labelled": orchard_labelled.id,
            "clock": clock.id,
            "clock_labelled": clock_labelled.id,
        }
    manager.engine.dispose()
    seeded = _catalog_snapshot(db_url)

    _report, printed_path, plan = _dry_run(reports, capsys)

    assert _counts(plan, "summary:") == {**_NO_CLUSTERS, "works_lookup_rule": 2}
    tokens = db_.parse_works_merge_report(plan)
    planned = {token for token in tokens if token.startswith("recompute_author_profile:")}
    assert planned == {f"recompute_author_profile:{ids['mara']}", f"recompute_author_profile:{ids['tobin']}"}
    listed = [line.strip() for line in plan.splitlines() if line.strip().startswith("recompute_author_profiles=")]
    assert sorted(listed) == sorted(
        [
            f"recompute_author_profiles={[ids['mara']]}",
            f"recompute_author_profiles={sorted((ids['mara'], ids['tobin']), key=str)}",
        ]
    )
    assert f"move_style_tags:work:{(ids['orchard'], ids['orchard_labelled'])}" in tokens

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    assert _counts(capsys.readouterr().out, "applied:") == {
        **_NOTHING_APPLIED,
        "drop_contributor": 3,  # one author on Glass Orchard, both on The Salt Clock
        "move_style_tags": 1,
        "recompute_author_profile": len(planned),  # 2: it was 3, one per cluster and author
        "delete_work": 2,
    }

    gone = {ids["orchard"], ids["clock"]}
    assert _catalog_snapshot(db_url) == {
        **seeded,
        "works": {row for row in seeded["works"] if row[0] not in gone},
        "work_contributors": {row for row in seeded["work_contributors"] if row[0] not in gone},
    }
    manager = DatabaseManager(db_url)
    try:
        with manager.get_session() as session:
            works = [ids[name] for name in ("orchard", "orchard_labelled", "clock", "clock_labelled")]
            tagged = style_service.read_tags(session, Entity.WORK, works)
            assert set(tagged) == {ids["orchard_labelled"], ids["clock_labelled"]}
            for name in ("mara", "tobin"):
                stored = style_service.read_author_profiles(session, [ids[name]])[ids[name]]
                assert stored == _BRISK_AND_DARK
                computed = style_service.compute_author_profile(session, ids[name])
                assert stored == {field: names for field, names in computed.items() if names}
                stamps = session.execute(
                    select(AuthorStyleTag.computed_at).where(AuthorStyleTag.author_id == ids[name])
                ).scalars()
                # Recomputed by the apply: the seed stamped the blend `_TAGGED_AT`.
                assert all(stamp > _TAGGED_AT for stamp in stamps)
    finally:
        manager.engine.dispose()
