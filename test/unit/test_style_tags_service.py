"""The style-tag service's rules that need no database (GH #72, ADR-076): resolving a
merged scout result's names through the vocabulary, what is refused, and the statements it
builds. The vocabulary here is a list of plain rows, so every status and alias shape can be
set up directly. The service against real rows, and its locking, are in
test/integration/test_style_tags_service_db.py."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.memory import GateVerdict
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY, StoredTag
from agentic_librarian.style_vocab.research import ResearchNote
from agentic_librarian.style_vocab.service import (
    Dropped,
    NewProposal,
    PlannedLink,
    ScoutEvidence,
    StyleStoreError,
    VocabularyRow,
    find_new_proposals,
    plan_links,
)
from agentic_librarian.style_vocab.validation import match_key
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity


def _rows(entity: Entity) -> list[VocabularyRow]:
    """The seed as vocabulary rows, every tag approved."""
    return [
        VocabularyRow(
            id=uuid4(),
            field=style_field.name,
            kind=style_field.kind.value,
            name=tag.name,
            match_key=match_key(tag.name),
            status="approved",
            scale_position=style_field.position(tag.name),
        )
        for style_field in SEED_VOCABULARY.fields_for(entity)
        for tag in style_field.tags
    ]


def _row(rows: list[VocabularyRow], field: str, name: str) -> VocabularyRow:
    return next(r for r in rows if r.field == field and r.name == name)


def _extra(field: str, name: str, status: str, alias_to: UUID | None = None) -> VocabularyRow:
    return VocabularyRow(uuid4(), field, "tags", name, match_key(name), status, alias_to)


def _link(row: VocabularyRow, provenance: str) -> PlannedLink:
    return PlannedLink(row.id, row.field, row.kind, provenance, row.status)


# --- resolving names --------------------------------------------------------------------------------


def test_approved_tags_link_with_their_own_provenance():
    rows = _rows(Entity.WORK)
    tags = {
        "pacing": [StoredTag("Brisk", EVIDENCE)],
        "tone": [StoredTag("Dark", EVIDENCE), StoredTag("Hopeful", EVIDENCE)],
        "lexicon": [StoredTag("Plain", MEMORY)],
        "humor": [],
    }

    plan = plan_links(tags, Entity.WORK, rows)

    assert plan.links == [
        _link(_row(rows, "pacing", "Brisk"), EVIDENCE),
        _link(_row(rows, "tone", "Dark"), EVIDENCE),
        _link(_row(rows, "tone", "Hopeful"), EVIDENCE),
        _link(_row(rows, "lexicon", "Plain"), MEMORY),
    ]
    assert plan.dropped == []
    assert plan.coverage(SEED_VOCABULARY.fields_for(Entity.WORK)) == {
        "fields": 14,
        EVIDENCE: 2,
        MEMORY: 1,
        "empty": 11,
    }


@pytest.mark.parametrize("written", ["fast paced", "FAST-PACED", "Fast  Paced", "fast-paced"])
def test_a_name_is_matched_whatever_its_form_and_the_canonical_row_is_linked(written):
    rows = _rows(Entity.WORK)

    plan = plan_links({"pacing": [StoredTag(written, EVIDENCE)]}, Entity.WORK, rows)

    assert plan.links == [_link(_row(rows, "pacing", "Fast-Paced"), EVIDENCE)]


def test_a_rejected_tag_with_an_alias_links_the_alias_target():
    rows = _rows(Entity.WORK)
    target = _row(rows, "narrative_structure", "Nonlinear Timeline")
    rows.append(_extra("narrative_structure", "Non-Linear Timeline", "rejected", alias_to=target.id))

    plan = plan_links({"narrative_structure": [StoredTag("Non-Linear Timeline", EVIDENCE)]}, Entity.WORK, rows)

    assert plan.links == [_link(target, EVIDENCE)]
    assert plan.dropped == []


def test_an_alias_and_its_target_together_become_one_link_and_evidence_wins():
    rows = _rows(Entity.WORK)
    target = _row(rows, "tone", "Dark")
    rows.append(_extra("tone", "Darkish", "rejected", alias_to=target.id))

    plan = plan_links({"tone": [StoredTag("Darkish", MEMORY), StoredTag("Dark", EVIDENCE)]}, Entity.WORK, rows)

    assert plan.links == [_link(target, EVIDENCE)]


@pytest.mark.parametrize(
    ("extra_status", "alias_status", "provenance", "reason"),
    [
        pytest.param("rejected", None, EVIDENCE, "rejected_tag", id="rejected_without_alias"),
        pytest.param("rejected", "rejected", EVIDENCE, "alias_target_not_approved", id="alias_to_a_removed_tag"),
        pytest.param("rejected", "proposed", EVIDENCE, "alias_target_not_approved", id="alias_to_a_proposed_tag"),
        pytest.param("proposed", None, MEMORY, "memory_cannot_propose", id="memory_names_a_proposed_tag"),
    ],
)
def test_tags_that_may_not_be_linked_are_dropped_with_the_reason(extra_status, alias_status, provenance, reason):
    rows = _rows(Entity.WORK)
    alias_to = None
    if alias_status is not None:
        target = _extra("tone", "Shadowed", alias_status)
        rows.append(target)
        alias_to = target.id
    rows.append(_extra("tone", "Quietly Menacing", extra_status, alias_to=alias_to))

    plan = plan_links({"tone": [StoredTag("Quietly Menacing", provenance)]}, Entity.WORK, rows)

    assert plan.links == []
    assert plan.dropped == [Dropped("tone", "Quietly Menacing", reason)]


def test_a_proposed_row_is_linked_for_evidence_but_does_not_cover_the_field():
    rows = _rows(Entity.WORK)
    proposed = _extra("tone", "Quietly Menacing", "proposed")
    rows.append(proposed)

    plan = plan_links({"tone": [StoredTag("Quietly Menacing", EVIDENCE, proposed=True)]}, Entity.WORK, rows)

    assert plan.links == [PlannedLink(proposed.id, "tone", "tags", EVIDENCE, "proposed")]
    assert plan.coverage(SEED_VOCABULARY.fields_for(Entity.WORK))[EVIDENCE] == 0


@pytest.mark.parametrize(
    ("field", "name", "provenance", "reason"),
    [
        ("pacing", "Glacial", EVIDENCE, "not_in_scale"),
        ("pacing", "Glacial", MEMORY, "not_in_scale"),
        ("tone", "Devastating", MEMORY, "memory_cannot_propose"),
        # No row was created for it (see find_new_proposals): it cannot be linked.
        ("tone", "Somewhat Dark", EVIDENCE, "not_in_vocabulary"),
    ],
)
def test_a_name_with_no_vocabulary_row_is_dropped_never_stored(field, name, provenance, reason):
    plan = plan_links({field: [StoredTag(name, provenance)]}, Entity.WORK, _rows(Entity.WORK))

    assert plan.links == []
    assert plan.dropped == [Dropped(field, name, reason)]


def test_a_field_is_covered_by_memory_only_when_no_evidence_tag_backs_it():
    rows = _rows(Entity.WORK)
    tags = {"perspective": [StoredTag("First-Person", EVIDENCE), StoredTag("Second-Person", MEMORY)]}

    plan = plan_links(tags, Entity.WORK, rows)

    assert [(link.provenance) for link in plan.links] == [EVIDENCE, MEMORY]
    coverage = plan.coverage(SEED_VOCABULARY.fields_for(Entity.WORK))
    assert (coverage[EVIDENCE], coverage[MEMORY]) == (1, 0)


# --- what is refused outright -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entity", "tags", "message"),
    [
        pytest.param(
            Entity.WORK,
            {"genre": [StoredTag("Fantasy", EVIDENCE)]},
            "'genre' is not a style field",
            id="invented_field",
        ),
        pytest.param(
            Entity.WORK,
            {"voice_differentiation": [StoredTag("Fully Voiced", EVIDENCE)]},
            "is not a style field of a work",
            id="narrator_field_on_a_work",
        ),
        pytest.param(
            Entity.NARRATOR,
            {"tone": [StoredTag("Dark", EVIDENCE)]},
            "is not a style field of a narrator",
            id="book_field_on_a_narrator",
        ),
        pytest.param(
            Entity.WORK,
            {"pacing": [StoredTag("Brisk", EVIDENCE), StoredTag("Measured", EVIDENCE)]},
            "at most 1 tag(s)",
            id="two_steps_of_one_scale",
        ),
        pytest.param(
            Entity.WORK,
            {"tone": [StoredTag(n, EVIDENCE) for n in ("Dark", "Grim", "Gritty", "Cynical")]},
            "at most 3 tag(s)",
            id="over_the_list_maximum",
        ),
        pytest.param(
            Entity.WORK,
            {"tone": [StoredTag("Dark", "guess")]},
            "provenance must be evidence or memory",
            id="unknown_provenance",
        ),
        pytest.param(
            Entity.EDITION,
            {"production_quality": [StoredTag("Studio Polish", MEMORY)]},
            "evidence-only",
            id="memory_on_production_quality",
        ),
        pytest.param(
            Entity.NARRATOR, {"consistency": [StoredTag("Steady", MEMORY)]}, "evidence-only", id="memory_on_consistency"
        ),
    ],
)
def test_a_result_no_correct_scout_produces_is_refused(entity, tags, message):
    with pytest.raises(StyleStoreError, match=message.replace("(", r"\(").replace(")", r"\)")):
        plan_links(tags, entity, _rows(entity))


def test_the_same_tag_twice_in_different_forms_is_one_tag_not_two():
    rows = _rows(Entity.WORK)

    plan = plan_links(
        {"pacing": [StoredTag("Fast-Paced", EVIDENCE), StoredTag("fast paced", EVIDENCE)]}, Entity.WORK, rows
    )

    assert plan.links == [_link(_row(rows, "pacing", "Fast-Paced"), EVIDENCE)]


def test_perspective_takes_two_persons_a_viewpoint_count_and_both_modifiers():
    rows = _rows(Entity.WORK)
    names = ["First-Person", "Second-Person", "Rotating POVs", "Unreliable Narrator", "Present Tense"]

    plan = plan_links({"perspective": [StoredTag(n, EVIDENCE) for n in names]}, Entity.WORK, rows)

    assert [link.vocabulary_id for link in plan.links] == [_row(rows, "perspective", n).id for n in names]


def test_what_merge_combine_produces_is_storable_for_every_entity():
    """The planner accepts exactly the shape `merge.combine` returns: every field of the
    entity present, empty lists included."""
    for entity in Entity:
        merged = merge.combine({}, {}, None, entity)
        assert plan_links(merged.tags, entity, _rows(entity)).links == []


# --- new proposals ----------------------------------------------------------------------------------


def test_an_unknown_evidence_tag_in_a_list_field_becomes_one_proposal_in_canonical_form():
    tags = {
        "tone": [StoredTag("quietly menacing", EVIDENCE, proposed=True), StoredTag("Quietly  Menacing", EVIDENCE)],
        "style": [StoredTag("Lyrical", EVIDENCE)],
    }

    found = find_new_proposals(tags, Entity.WORK, _rows(Entity.WORK))

    assert found == [NewProposal("tone", "Quietly Menacing", "quietly menacing")]


@pytest.mark.parametrize(
    ("field", "tag"),
    [
        pytest.param("pacing", StoredTag("Glacial", EVIDENCE), id="a_scale_is_closed"),
        pytest.param("tone", StoredTag("Devastating", MEMORY), id="memory_cannot_propose"),
        pytest.param("tone", StoredTag("Somewhat Dark", EVIDENCE), id="qualifier"),
        pytest.param("tone", StoredTag("One Two Three Four", EVIDENCE), id="four_words"),
        pytest.param("tone", StoredTag("Dark (Mostly)", EVIDENCE), id="brackets"),
        pytest.param("tone", StoredTag("Dark", EVIDENCE), id="already_approved"),
        pytest.param("genre", StoredTag("Fantasy", EVIDENCE), id="unknown_field"),
    ],
)
def test_nothing_else_becomes_a_proposal(field, tag):
    assert find_new_proposals({field: [tag]}, Entity.WORK, _rows(Entity.WORK)) == []


@pytest.mark.parametrize("status", ["proposed", "rejected"])
def test_a_name_that_already_has_a_row_in_any_status_is_not_proposed_again(status):
    rows = [*_rows(Entity.WORK), _extra("tone", "Quietly Menacing", status)]

    assert find_new_proposals({"tone": [StoredTag("quietly-menacing", EVIDENCE)]}, Entity.WORK, rows) == []


def test_proposal_insert_does_nothing_on_conflict_and_can_only_create_a_proposed_list_tag():
    """Compile-inspect (CLAUDE.md rule 4); executed in the integration suite."""
    statement = service.proposal_insert(
        "book", NewProposal("tone", "Quietly Menacing", "quietly menacing"), datetime(2026, 12, 12, tzinfo=UTC)
    )
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())

    assert sql.startswith("INSERT INTO style_vocabulary (")
    assert "ON CONFLICT (entity, field, match_key) DO NOTHING RETURNING style_vocabulary.id" in sql
    params = {k: v for k, v in compiled.params.items() if k != "id"}
    assert params == {
        "entity": "book",
        "field": "tone",
        "kind": "tags",
        "name": "Quietly Menacing",
        "match_key": "quietly menacing",
        "status": "proposed",
        "created_at": datetime(2026, 12, 12, tzinfo=UTC),
    }


# --- the evidence record ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("note", "gate", "expected"),
    [
        pytest.param(
            ResearchNote("a note", verified=True, search_queries=("q1", "q2"), grounding_sources=3, attempts=2),
            GateVerdict(True, "year and series agree"),
            ScoutEvidence(True, ("q1", "q2"), 2, 3, True, None, "passed", "year and series agree", "a note"),
            id="enough_evidence_gate_passed",
        ),
        pytest.param(
            ResearchNote("confident, unsearched", verified=True, stated_sources=4, search_queries=()),
            None,
            ScoutEvidence(False, (), 1, 4, True, "search did not fire", "not_asked", None, "confident, unsearched"),
            id="search_did_not_fire",
        ),
        pytest.param(
            ResearchNote("", verified=None, search_queries=None),
            GateVerdict(False, "model declined"),
            ScoutEvidence(None, None, 1, 0, False, "no verdict line", "failed", "model declined", None),
            id="no_verdict_unknown_search",
        ),
    ],
)
def test_scout_evidence_is_read_off_the_research_note_and_the_gate(note, gate, expected):
    assert ScoutEvidence.from_note(note, gate) == expected


def test_scout_evidence_carries_a_copy_of_the_prompt_versions():
    versions = {"research_work": 2, "classify": 1}
    evidence = ScoutEvidence.from_note(ResearchNote("a note"), None, versions)
    versions["classify"] = 9
    assert evidence.prompt_versions == {"research_work": 2, "classify": 1}


@pytest.mark.parametrize(
    "versions",
    [
        pytest.param({"classify": 0}, id="zero"),
        pytest.param({"classify": "1"}, id="text_version"),
        pytest.param({"classify": True}, id="bool_version"),
        pytest.param({"": 1}, id="empty_name"),
        pytest.param({1: 1}, id="number_name"),
        pytest.param(["classify"], id="not_a_map"),
    ],
)
def test_store_scout_refuses_malformed_prompt_versions_before_touching_the_database(versions):
    evidence = ScoutEvidence(True, ("q",), 1, 2, True, prompt_versions=versions)
    merged = merge.combine({"pacing": "Brisk"}, {}, None, Entity.WORK)
    with pytest.raises(StyleStoreError, match="prompt_versions"):
        service.store_scout(object(), Entity.WORK, uuid4(), merged, evidence)


def test_each_entity_stores_into_its_own_table_and_scope():
    assert {entity: (target[0].__tablename__, target[1]) for entity, target in service._TARGETS.items()} == {
        Entity.WORK: ("work_style_tags", "work_id"),
        Entity.AUTHOR: ("author_scouted_style_tags", "author_id"),
        Entity.NARRATOR: ("narrator_style_tags", "narrator_id"),
        Entity.EDITION: ("edition_style_tags", "edition_id"),
    }
    assert service.SCOPES == {
        Entity.WORK: "book",
        Entity.AUTHOR: "book",
        Entity.NARRATOR: "narrator",
        Entity.EDITION: "edition",
    }


def test_the_service_imports_no_model_client_or_network_code():
    """The module's promise: storing and reading tags never calls an LLM, an embedder or the web."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(service.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    forbidden = (
        "scouts",
        "agents",
        "google",
        "anthropic",
        "httpx",
        "requests",
        "style_vocab.scout",
        "style_vocab.trial",
    )
    assert not [name for name in imported if any(part in name for part in forbidden)]
