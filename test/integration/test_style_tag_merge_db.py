"""What the merge and dedup tools do with style tags, on real rows (GH #72; ADR-078).

The tag tables reference works, editions, authors and narrators with no ON DELETE action,
so each tool that deletes one must carry or drop its tags first. The rule: the survivor
keeps its own tags; with none it takes the loser's and the loser's scout record; a blended
author profile is recomputed, never moved. Every test compares ALL five tag tables and the
scout records before and after, so a row carried to the wrong owner, left behind or
dropped unasked fails. No model call: tags are stored from literals through the service."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from sqlalchemy import create_engine, select

from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    Edition,
    EditionStyleTag,
    Narrator,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import contributor_dedup as cd
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl import style_tag_merge
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import DROP, MOVE, NOTHING, ScoutEvidence, StyleHolding
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.constraint_helpers import drop_unique_indexes, recreate_unique_indexes

pytestmark = pytest.mark.db_integration

_LINKS = {
    "work": (WorkStyleTag, "work_id"),
    "author_scouted": (AuthorScoutedStyleTag, "author_id"),
    "author_blend": (AuthorStyleTag, "author_id"),
    "narrator": (NarratorStyleTag, "narrator_id"),
    "edition": (EditionStyleTag, "edition_id"),
}
_RECORD_OWNERS = ("work_id", "author_id", "narrator_id", "edition_id")

FAST = {"pacing": ["Brisk"], "tone": ["Dark"]}
SLOW = {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]}
VOICE = {"pacing": ["Measured"], "accent_dialect": ["Multiple Accents"]}
OTHER_VOICE = {"pacing": ["Brisk"]}
SOLO = {"performance_type": ["Solo Narration"]}
CAST = {"performance_type": ["Full Cast"]}


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


def _tag(session, entity: Entity, entity_id: UUID, tags: dict[str, list[str]] | None) -> None:
    """Store a scout result: tags, or (None) a 'not enough evidence' record."""
    evidence = ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3 if tags else 0,
        verified=tags is not None,
        shortfall=None if tags is not None else "not verified",
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1} if tags is not None else {"research_work": 1},
    )
    merged = merge.combine(tags, {}, None, entity) if tags is not None else None
    service.store_scout(session, entity, entity_id, merged, evidence)


def _snapshot(session) -> dict:
    """Every tag link as (table, owner, tag name) and every scout record as (owner column,
    owner, outcome)."""
    names = dict(session.execute(select(StyleVocabularyTag.id, StyleVocabularyTag.name)).all())
    links = set()
    for label, (model, owner) in _LINKS.items():
        for row in session.execute(select(getattr(model, owner), model.vocabulary_id)):
            links.add((label, row[0], names[row[1]]))
    records = set()
    for record in session.execute(select(StyleScoutRecord)).scalars():
        for owner in _RECORD_OWNERS:
            if getattr(record, owner) is not None:
                records.add((owner, getattr(record, owner), record.outcome))
    return {"links": links, "records": records}


def _expand(label: str, owner: UUID, tags: dict[str, list[str]]) -> set:
    return {(label, owner, name) for names in tags.values() for name in names}


# --- the rule ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("survivor", "loser", "expected"),
    [
        (StyleHolding(), StyleHolding(), NOTHING),
        (StyleHolding(3, "tagged"), StyleHolding(), NOTHING),
        (StyleHolding(), StyleHolding(4, "tagged"), MOVE),
        (StyleHolding(0, "not_enough_evidence"), StyleHolding(4, "tagged"), MOVE),
        (StyleHolding(3, "tagged"), StyleHolding(4, "tagged"), DROP),
        (StyleHolding(), StyleHolding(0, "not_enough_evidence"), MOVE),
        (StyleHolding(0, "not_enough_evidence"), StyleHolding(0, "not_enough_evidence"), DROP),
        (StyleHolding(3, "tagged"), StyleHolding(0, "not_enough_evidence"), DROP),
        (StyleHolding(), StyleHolding(0, None, 5), DROP),  # only a derived profile: never carried
    ],
)
def test_the_merge_rule(survivor, loser, expected):
    assert service.style_merge_operation(survivor, loser) == expected


@pytest.mark.parametrize(
    ("survivor_tags", "loser_tags", "operation", "kept"),
    [
        (FAST, SLOW, DROP, FAST),  # the survivor keeps its own
        ("none", SLOW, MOVE, SLOW),  # it has none: it takes the loser's
        (None, SLOW, MOVE, SLOW),  # a 'not enough evidence' record gives way to real tags
        (FAST, "none", NOTHING, FAST),
        (FAST, None, DROP, FAST),
    ],
)
def test_merge_style_tags_on_works(manager, survivor_tags, loser_tags, operation, kept):
    with manager.get_session() as session:
        survivor, loser, bystander = Work(title="Kept"), Work(title="Merged Away"), Work(title="Bystander")
        session.add_all([survivor, loser, bystander])
        session.flush()
        _tag(session, Entity.WORK, bystander.id, FAST)
        if survivor_tags != "none":
            _tag(session, Entity.WORK, survivor.id, survivor_tags)
        if loser_tags != "none":
            _tag(session, Entity.WORK, loser.id, loser_tags)

        result = service.merge_style_tags(session, Entity.WORK, survivor.id, loser.id)
        session.flush()

        assert result.operation == operation
        after = _snapshot(session)
        assert after["links"] == _expand("work", survivor.id, kept) | _expand("work", bystander.id, FAST)
        assert after["records"] == {("work_id", survivor.id, "tagged"), ("work_id", bystander.id, "tagged")}
        # The loser holds nothing now, so the row can be deleted.
        session.delete(loser)
        session.flush()


def test_a_record_with_no_tags_follows_the_same_rule(manager):
    with manager.get_session() as session:
        survivor, loser = Narrator(name="Kept Narrator"), Narrator(name="Merged Narrator")
        session.add_all([survivor, loser])
        session.flush()
        _tag(session, Entity.NARRATOR, loser.id, None)

        assert service.merge_style_tags(session, Entity.NARRATOR, survivor.id, loser.id).operation == MOVE
        assert _snapshot(session) == {"links": set(), "records": {("narrator_id", survivor.id, "not_enough_evidence")}}
        session.delete(loser)
        session.flush()


def test_tags_do_not_move_onto_an_edition_that_is_not_an_audiobook(manager):
    with manager.get_session() as session:
        work = Work(title="A Book")
        session.add(work)
        session.flush()
        paper, audio = Edition(work_id=work.id, format="paperback"), Edition(work_id=work.id, format="audiobook")
        session.add_all([paper, audio])
        session.flush()
        _tag(session, Entity.EDITION, audio.id, SOLO)
        before = _snapshot(session)

        with pytest.raises(service.StyleStoreError, match="not an audiobook"):
            service.merge_style_tags(session, Entity.EDITION, paper.id, audio.id)
        assert _snapshot(session) == before


def test_delete_style_tags_removes_everything_an_author_holds(manager):
    with manager.get_session() as session:
        author, other = Author(name="Leaving Author"), Author(name="Staying Author")
        session.add_all([author, other])
        session.flush()
        _tag(session, Entity.AUTHOR, author.id, FAST)
        _tag(session, Entity.AUTHOR, other.id, SLOW)
        assert ("author_blend", author.id, "Brisk") in _snapshot(session)["links"]

        result = service.delete_style_tags(session, Entity.AUTHOR, author.id)
        assert (result.operation, result.links_deleted, result.records_deleted, result.profile_links_deleted) == (
            DROP,
            2,
            1,
            2,
        )
        assert _snapshot(session) == {
            "links": _expand("author_scouted", other.id, SLOW) | _expand("author_blend", other.id, SLOW),
            "records": {("author_id", other.id, "tagged")},
        }
        session.delete(author)
        session.flush()


def test_record_scout_failure_creates_or_annotates_a_record_and_keeps_tags(manager):
    then = datetime(2026, 12, 1, tzinfo=UTC)
    with manager.get_session() as session:
        fresh, tagged = Work(title="Never Scouted"), Work(title="Already Tagged")
        session.add_all([fresh, tagged])
        session.flush()
        _tag(session, Entity.WORK, tagged.id, FAST)
        before = _snapshot(session)["links"]

        assert service.record_scout_failure(session, Entity.WORK, fresh.id, "provider outage: 429", now=then) is True
        assert service.record_scout_failure(session, Entity.WORK, tagged.id, "research failed", now=then) is True
        assert service.record_scout_failure(session, Entity.WORK, UUID(int=1), "gone", now=then) is False

        records = {r.work_id: r for r in session.execute(select(StyleScoutRecord)).scalars() if r.work_id is not None}
        new = records[fresh.id]
        assert (new.outcome, new.outcome_reason, new.attempts, new.thin) == (
            "not_enough_evidence",
            "provider outage: 429",
            1,
            True,
        )
        assert (new.last_failed_at, new.last_failure_reason, new.empty_fields) == (then, "provider outage: 429", 14)
        # A scout that raised produced nothing to attribute to a prompt version.
        assert new.prompt_versions is None
        kept = records[tagged.id]
        assert (kept.outcome, kept.attempts, kept.last_failure_reason) == ("tagged", 2, "research failed")
        assert kept.prompt_versions == {"research_work": 1, "classify": 1}
        assert _snapshot(session)["links"] == before
        assert len(records) == 2


# --- works merge ------------------------------------------------------------------------------------


def _duplicate_works(session, *, shared_author: bool = True) -> dict:
    """Two works that are one book (same ISBN): `survivor` is deep-enriched and wins. Each
    has an audiobook edition, so the merge collapses the editions too."""
    survivor = Work(title="Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
    loser = Work(title="Beware of Chicken")
    ann, guest, other = Author(name="Ann Author"), Author(name="Guest Author"), Author(name="Other Author")
    session.add_all([survivor, loser, ann, guest, other])
    session.flush()
    session.add(WorkContributor(work_id=survivor.id, author_id=ann.id, role="Author"))
    session.add(WorkContributor(work_id=loser.id, author_id=ann.id if shared_author else guest.id, role="Author"))
    another = Work(title="Another Book By Ann")
    unrelated = Work(title="Unrelated Book")
    session.add_all([another, unrelated])
    session.flush()
    session.add(WorkContributor(work_id=another.id, author_id=ann.id, role="Author"))
    session.add(WorkContributor(work_id=unrelated.id, author_id=other.id, role="Author"))
    survivor_audio = Edition(work_id=survivor.id, isbn_13="9781039452275", format="audiobook")
    loser_audio = Edition(work_id=loser.id, isbn_13="9781039452275", format="audiobook")
    session.add_all([survivor_audio, loser_audio])
    session.flush()
    return {
        "survivor": survivor.id,
        "loser": loser.id,
        "another": another.id,
        "unrelated": unrelated.id,
        "ann": ann.id,
        "guest": guest.id,
        "other": other.id,
        "survivor_audio": survivor_audio.id,
        "loser_audio": loser_audio.id,
    }


def _plan_and_report(session, tmp_path):
    clusters = db_.plan_works_merge(session)
    compositions = [db_.compose_cluster_merge(session, c) for c in db_.applyable_works_merge_clusters(clusters)]
    return compositions, db_.write_works_merge_apply_report(clusters, compositions, reports_dir=tmp_path)


def test_works_merge_moves_the_losers_tags_to_a_survivor_that_has_none(manager, tmp_path):
    with manager.get_session() as session:
        ids = _duplicate_works(session)
        _tag(session, Entity.WORK, ids["loser"], SLOW)
        _tag(session, Entity.EDITION, ids["loser_audio"], CAST)
        _tag(session, Entity.WORK, ids["unrelated"], FAST)
        _tag(session, Entity.AUTHOR, ids["ann"], FAST)
        session.flush()

        compositions, report = _plan_and_report(session, tmp_path)
        (comp,) = compositions
        assert comp.survivor_id == ids["survivor"]
        assert [(op.entity, op.operation, op.loser_id, op.survivor_id) for op in comp.style_tag_ops] == [
            ("work", MOVE, ids["loser"], ids["survivor"])
        ]
        (edition_merge,) = comp.merge_editions
        assert [(op.entity, op.operation, op.loser_id, op.survivor_id) for op in edition_merge.style_tag_ops] == [
            ("edition", MOVE, ids["loser_audio"], ids["survivor_audio"])
        ]
        assert comp.recompute_author_ids == [ids["ann"]]
        # The report the operator reads names each operation by id, and so do the tokens.
        text = report.read_text(encoding="utf-8")
        assert f"style tags of work {ids['loser']} (2 tag link(s)): move to {ids['survivor']}" in text
        assert f"style tags of edition {ids['loser_audio']} (1 tag link(s)): move to {ids['survivor_audio']}" in text
        assert f"recompute_author_profiles=[{ids['ann']!r}]" in text
        tokens = db_.parse_works_merge_report(text)
        assert f"move_style_tags:work:{(ids['loser'], ids['survivor'])}" in tokens
        assert f"move_style_tags:edition:{(ids['loser_audio'], ids['survivor_audio'])}" in tokens
        assert f"recompute_author_profile:{ids['ann']}" in tokens

        applied = db_.apply_works_merge(session, report)
        session.flush()

        assert (applied["move_style_tags"], applied["drop_style_tags"]) == (2, 0)
        assert (applied["recompute_author_profile"], applied["delete_work"], applied["merge_edition"]) == (1, 1, 1)
        assert session.get(Work, ids["loser"]) is None
        assert session.get(Edition, ids["loser_audio"]) is None
        after = _snapshot(session)
        # Ann's blend: her scouted profile (Brisk, Dark; worth two works) and one tagged
        # work (Slow-Burn, Hopeful). Pace is the median of Brisk, Brisk, Slow-Burn; a tone
        # needs half the weight.
        assert after["links"] == (
            _expand("work", ids["survivor"], SLOW)
            | _expand("edition", ids["survivor_audio"], CAST)
            | _expand("work", ids["unrelated"], FAST)
            | _expand("author_scouted", ids["ann"], FAST)
            | _expand("author_blend", ids["ann"], FAST)
            | _expand("author_blend", ids["other"], FAST)
        )
        assert after["records"] == {
            ("work_id", ids["survivor"], "tagged"),
            ("edition_id", ids["survivor_audio"], "tagged"),
            ("work_id", ids["unrelated"], "tagged"),
            ("author_id", ids["ann"], "tagged"),
        }
        # The moved record keeps the prompt versions that produced the moved tags.
        moved = select(StyleScoutRecord.prompt_versions).where(StyleScoutRecord.work_id == ids["survivor"])
        assert session.execute(moved).scalar_one() == {"research_work": 1, "classify": 1}
        assert service.read_author_profiles(session, [ids["ann"]])[ids["ann"]] == {
            field: tags for field, tags in service.compute_author_profile(session, ids["ann"]).items() if tags
        }


def test_works_merge_keeps_the_survivors_own_tags_and_recomputes_both_authors(manager, tmp_path):
    with manager.get_session() as session:
        ids = _duplicate_works(session, shared_author=False)
        _tag(session, Entity.WORK, ids["survivor"], FAST)
        _tag(session, Entity.WORK, ids["loser"], SLOW)
        _tag(session, Entity.EDITION, ids["survivor_audio"], SOLO)
        _tag(session, Entity.EDITION, ids["loser_audio"], CAST)
        session.flush()
        # Before: Guest's only tagged book is the loser, so Guest's blend is the loser's tags.
        assert _expand("author_blend", ids["guest"], SLOW) <= _snapshot(session)["links"]

        compositions, report = _plan_and_report(session, tmp_path)
        (comp,) = compositions
        assert [(op.entity, op.operation) for op in comp.style_tag_ops] == [("work", DROP)]
        assert [(op.entity, op.operation) for op in comp.merge_editions[0].style_tag_ops] == [("edition", DROP)]
        assert comp.recompute_author_ids == sorted([ids["ann"], ids["guest"]], key=str)
        assert f"drop; kept on {ids['survivor']}" in report.read_text(encoding="utf-8")

        applied = db_.apply_works_merge(session, report)
        session.flush()

        assert (applied["move_style_tags"], applied["drop_style_tags"], applied["recompute_author_profile"]) == (
            0,
            2,
            2,
        )
        after = _snapshot(session)
        # Guest is now credited on the survivor (the contributor union), whose tags are FAST.
        assert after["links"] == (
            _expand("work", ids["survivor"], FAST)
            | _expand("edition", ids["survivor_audio"], SOLO)
            | _expand("author_blend", ids["ann"], FAST)
            | _expand("author_blend", ids["guest"], FAST)
        )
        assert after["records"] == {
            ("work_id", ids["survivor"], "tagged"),
            ("edition_id", ids["survivor_audio"], "tagged"),
        }


def test_works_merge_refuses_when_tags_changed_after_the_report(manager, tmp_path):
    """The report said 'move the loser's tags'. Before the apply the survivor is scouted by
    live enrichment, so the same merge would now DROP them: a different operation on the
    same rows, which the operator never reviewed."""
    with manager.get_session() as session:
        ids = _duplicate_works(session)
        _tag(session, Entity.WORK, ids["loser"], SLOW)
        session.flush()
        _compositions, report = _plan_and_report(session, tmp_path)

        _tag(session, Entity.WORK, ids["survivor"], FAST)
        session.flush()
        before = _snapshot(session)
        works_before = {w.id for w in session.execute(select(Work)).scalars()}

        with pytest.raises(db_.WorksMergeDriftError) as refusal:
            db_.apply_works_merge(session, report)
        assert f"drop_style_tags:work:{(ids['loser'], ids['survivor'])}" in refusal.value.delta
        refusal.value.fresh_report_path.unlink()
        assert _snapshot(session) == before
        assert {w.id for w in session.execute(select(Work)).scalars()} == works_before


def test_works_merge_without_any_tags_plans_no_style_operation(manager, tmp_path):
    with manager.get_session() as session:
        ids = _duplicate_works(session)
        compositions, report = _plan_and_report(session, tmp_path)
        (comp,) = compositions
        assert comp.style_tag_ops == [] and comp.recompute_author_ids == []
        assert not any("style_tags" in token for token in db_.parse_works_merge_report(report.read_text("utf-8")))

        applied = db_.apply_works_merge(session, report)
        assert (applied["move_style_tags"], applied["drop_style_tags"], applied["recompute_author_profile"]) == (
            0,
            0,
            0,
        )
        assert session.get(Work, ids["loser"]) is None
        assert _snapshot(session) == {"links": set(), "records": set()}


def test_the_apply_time_check_refuses_an_operation_that_differs_from_the_plan(manager):
    with manager.get_session() as session:
        survivor, loser = Work(title="Kept"), Work(title="Merged Away")
        session.add_all([survivor, loser])
        session.flush()
        _tag(session, Entity.WORK, loser.id, SLOW)
        planned = style_tag_merge.plan_merges(session, Entity.WORK, survivor.id, [loser.id])
        assert [op.operation for op in planned] == [MOVE]
        _tag(session, Entity.WORK, survivor.id, FAST)

        with pytest.raises(style_tag_merge.StyleMergeDriftError, match="planned 'move', now 'drop'"):
            style_tag_merge.apply_merges(session, Entity.WORK, survivor.id, [loser.id], planned)
        session.rollback()


def test_three_way_merge_takes_the_first_losers_tags_and_drops_the_seconds(manager):
    with manager.get_session() as session:
        survivor, first, second = Narrator(name="Kept"), Narrator(name="First Loser"), Narrator(name="Second Loser")
        session.add_all([survivor, first, second])
        session.flush()
        _tag(session, Entity.NARRATOR, first.id, VOICE)
        _tag(session, Entity.NARRATOR, second.id, OTHER_VOICE)

        planned = style_tag_merge.plan_merges(session, Entity.NARRATOR, survivor.id, [first.id, second.id])
        assert [(op.loser_id, op.operation) for op in planned] == [(first.id, MOVE), (second.id, DROP)]
        counts = style_tag_merge.apply_merges(session, Entity.NARRATOR, survivor.id, [first.id, second.id], planned)

        assert counts == {MOVE: 1, DROP: 1}
        assert _snapshot(session) == {
            "links": _expand("narrator", survivor.id, VOICE),
            "records": {("narrator_id", survivor.id, "tagged")},
        }


# --- contributor dedup (clean_catalog --contributors) -----------------------------------------------


def test_contributor_dedup_carries_an_authors_tags_and_recomputes_the_blend(manager):
    with manager.get_session() as session:
        keep, dup = Author(name="Casualfarmer"), Author(name="Casualfarmer ")  # trailing space: a duplicate
        first, second = Work(title="Volume One"), Work(title="Volume Two")
        session.add_all([keep, dup, first, second])
        session.flush()
        session.add(WorkContributor(work_id=first.id, author_id=keep.id, role="Author"))
        session.add(WorkContributor(work_id=second.id, author_id=dup.id, role="Author"))
        _tag(session, Entity.AUTHOR, dup.id, SLOW)
        _tag(session, Entity.WORK, second.id, SLOW)
        session.flush()

        (planned,) = cd.plan_contributor_changes(session)
        assert planned.style_tags == [f"style tags of author {dup.id} (2 tag link(s)): move to {keep.id}"]

        (applied,) = cd.apply_contributor_changes(session)
        session.flush()

        assert applied.style_tags == planned.style_tags
        assert [a.id for a in session.execute(select(Author)).scalars()] == [keep.id]
        assert _snapshot(session) == {
            "links": (
                _expand("author_scouted", keep.id, SLOW)
                | _expand("author_blend", keep.id, SLOW)
                | _expand("work", second.id, SLOW)
            ),
            "records": {("author_id", keep.id, "tagged"), ("work_id", second.id, "tagged")},
        }


def test_contributor_dedup_keeps_a_surviving_narrators_own_tags(manager):
    with manager.get_session() as session:
        keep, dup = Narrator(name="Travis Baldree"), Narrator(name="Travis Baldree ")
        session.add_all([keep, dup])
        session.flush()
        _tag(session, Entity.NARRATOR, keep.id, VOICE)
        _tag(session, Entity.NARRATOR, dup.id, OTHER_VOICE)
        session.flush()

        (planned,) = cd.plan_contributor_changes(session)
        assert planned.style_tags == [f"style tags of narrator {dup.id} (1 tag link(s)): drop; kept on {keep.id}"]
        cd.apply_contributor_changes(session)
        session.flush()

        assert [n.id for n in session.execute(select(Narrator)).scalars()] == [keep.id]
        assert _snapshot(session) == {
            "links": _expand("narrator", keep.id, VOICE),
            "records": {("narrator_id", keep.id, "tagged")},
        }


# --- the constraint dedup gate (clean_catalog --dedup-for-constraints) ------------------------------


@pytest.fixture
def _no_author_name_index(db_url):
    """The dedup gate finds authors equal under lower(name), which uq_authors_name_lower now
    forbids; it was built to run before that index existed. Drop it for the test (the
    house pattern of test_dedup_backfill.py) and put it back."""
    engine = create_engine(db_url)
    with engine.begin() as conn:
        drop_unique_indexes(conn, ["uq_authors_name_lower"])
    yield
    with engine.begin() as conn:
        recreate_unique_indexes(conn, ["uq_authors_name_lower"])
    engine.dispose()


@pytest.mark.usefixtures("_no_author_name_index")
def test_dedup_gate_plans_and_applies_style_operations_for_duplicate_authors_and_orphans(manager):
    with manager.get_session() as session:
        keep, dup, orphan = Author(name="Ann Author"), Author(name="ann author"), Author(name="Bookless Author")
        work = Work(title="A Book")
        session.add_all([keep, dup, orphan, work])
        session.flush()
        session.add(WorkContributor(work_id=work.id, author_id=keep.id, role="Author"))
        session.add(WorkContributor(work_id=work.id, author_id=dup.id, role="Author"))
        _tag(session, Entity.AUTHOR, keep.id, FAST)
        _tag(session, Entity.AUTHOR, dup.id, SLOW)
        _tag(session, Entity.AUTHOR, orphan.id, SLOW)
        session.flush()

        plan = db_.plan_dedup(session)
        (group,) = plan.duplicate_authors
        survivor_id, loser_id = group.survivor_id, group.loser_ids[0]
        assert {survivor_id, loser_id} == {keep.id, dup.id}
        assert [(op.operation, op.loser_id, op.survivor_id) for op in group.style_tag_ops] == [
            (DROP, loser_id, survivor_id)
        ]
        assert plan.orphan_authors == [orphan.id]
        assert [(op.operation, op.loser_id, op.survivor_id) for op in plan.orphan_author_style_ops] == [
            (DROP, orphan.id, None)
        ]
        tokens = db_.plan_id_set(plan)
        assert f"drop_style_tags:author:{(loser_id, survivor_id)}" in tokens["duplicate_authors"]
        assert f"drop_style_tags:author:{(orphan.id, None)}" in tokens["orphan_authors"]

        applied = db_.apply_dedup(session, plan)
        session.flush()

        assert (applied["duplicate_authors"], applied["orphan_authors"]) == (1, 1)
        assert [a.id for a in session.execute(select(Author)).scalars()] == [survivor_id]
        kept = FAST if survivor_id == keep.id else SLOW
        assert _snapshot(session) == {
            "links": _expand("author_scouted", survivor_id, kept) | _expand("author_blend", survivor_id, kept),
            "records": {("author_id", survivor_id, "tagged")},
        }
