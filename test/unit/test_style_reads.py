"""The read side of the style tags (GH #72, #82, #178): scoring, the weights, tie order,
the shapes handed to the API and the agents, and the SQL (compile-inspected; it is executed
in test/integration/test_style_reads_db.py)."""

from __future__ import annotations

from uuid import UUID

import numpy as np
import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.mcp import server
from agentic_librarian.style_vocab import reads, service
from agentic_librarian.style_vocab.merge import EVIDENCE, MEMORY
from agentic_librarian.style_vocab.reads import MatchedTag, TagMappingError, TargetMatch
from agentic_librarian.style_vocab.service import TagView
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity

W1, W2, W3 = (UUID(int=n) for n in (1, 2, 3))
FAST, DARK, DRY, GRIM = (UUID(int=n) for n in (101, 102, 103, 104))


def _match(target: str, *tags: tuple[UUID, float], field: str = "tone") -> TargetMatch:
    return TargetMatch(target, tuple(MatchedTag(tag_id, field, target, similarity) for tag_id, similarity in tags))


def _compiled(statement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


# --- weights ----------------------------------------------------------------------------------------


def test_evidence_counts_more_than_memory_and_memory_more_than_the_author_profile():
    assert (reads.EVIDENCE_WEIGHT, reads.MEMORY_WEIGHT) == (1.0, 0.6)
    assert reads.EVIDENCE_WEIGHT > reads.MEMORY_WEIGHT > reads.AUTHOR_PROFILE_WEIGHT > 0
    assert reads.PROVENANCE_WEIGHTS == {EVIDENCE: 1.0, MEMORY: 0.6}


@pytest.mark.parametrize(
    ("own", "author", "own_fields", "expected"),
    [
        pytest.param([(W1, FAST, "pacing", EVIDENCE)], [], None, {W1: {FAST: 1.0}}, id="evidence"),
        pytest.param([(W1, FAST, "pacing", MEMORY)], [], None, {W1: {FAST: 0.6}}, id="memory"),
        pytest.param([], [(W1, FAST, "pacing")], None, {W1: {FAST: 0.3}}, id="author-profile-fills-a-silent-book"),
        pytest.param(
            [(W1, DARK, "tone", EVIDENCE)],
            [(W1, FAST, "pacing"), (W1, GRIM, "tone")],
            None,
            {W1: {DARK: 1.0, FAST: 0.3}},
            id="author-profile-only-in-fields-the-book-has-no-tag-in",
        ),
        pytest.param(
            [(W1, DARK, "tone", MEMORY)],
            [(W1, DARK, "tone")],
            None,
            {W1: {DARK: 0.6}},
            id="author-profile-never-raises-a-tag-the-book-carries",
        ),
        pytest.param(
            [],
            [(W1, FAST, "pacing"), (W2, FAST, "pacing")],
            {W1: {"pacing"}},
            {W2: {FAST: 0.3}},
            id="own-fields-given-separately-when-own-rows-are-partial",
        ),
        pytest.param(
            [],
            [(W1, FAST, "pacing"), (W1, FAST, "pacing")],
            None,
            {W1: {FAST: 0.3}},
            id="two-authors-with-the-tag-count-once",
        ),
    ],
)
def test_carried_weights(own, author, own_fields, expected):
    assert reads.carried_weights(own, author, own_fields) == expected


# --- scoring ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("matches", "weights", "expected"),
    [
        pytest.param([_match("Dark", (DARK, 1.0))], {DARK: 1.0}, 0.0, id="exact-tag-on-evidence"),
        pytest.param([_match("Dark", (DARK, 1.0))], {DARK: 0.6}, 0.4, id="exact-tag-from-memory"),
        pytest.param([_match("Dark", (DARK, 1.0))], {DARK: 0.3}, 0.7, id="exact-tag-on-the-author-only"),
        pytest.param([_match("gloomy", (DARK, 0.8))], {DARK: 1.0}, 0.2, id="free-text-is-the-cosine-distance"),
        pytest.param([_match("gloomy", (DARK, 0.8))], {DARK: 0.6}, 0.52, id="free-text-from-memory"),
        pytest.param(
            [_match("Dark", (DARK, 1.0)), _match("Dry", (DRY, 1.0))], {DARK: 1.0}, 0.5, id="one-of-two-requested"
        ),
        pytest.param(
            [_match("Dark", (DARK, 1.0)), _match("Dry", (DRY, 1.0))],
            {DARK: 1.0, DRY: 0.6},
            0.2,
            id="both-requested-one-from-memory",
        ),
        pytest.param([_match("Dark", (DARK, 1.0))], {DRY: 1.0}, None, id="carries-none-of-it"),
        pytest.param([_match("Dark", (DARK, 1.0))], {}, None, id="no-tags"),
        pytest.param([], {DARK: 1.0}, None, id="nothing-requested"),
        pytest.param(
            [_match("Formal", (DARK, 1.0), (DRY, 1.0))], {DRY: 0.6}, 0.4, id="one-name-in-two-fields-either-meets-it"
        ),
        pytest.param(
            [_match("Formal", (DARK, 1.0), (DRY, 1.0))],
            {DARK: 0.6, DRY: 1.0},
            0.0,
            id="one-name-in-two-fields-best-counts",
        ),
    ],
)
def test_overlap_distance(matches, weights, expected):
    assert reads.overlap_distance(matches, weights) == pytest.approx(expected)


@pytest.mark.parametrize(
    "insertion_order", [(W1, W2, W3), (W3, W2, W1), (W2, W3, W1)], ids=["ascending", "descending", "shuffled"]
)
def test_equal_scores_rank_by_work_id_whatever_order_the_rows_came_in(insertion_order):
    weights = {work_id: {DARK: 1.0} for work_id in insertion_order}
    ranked = reads.rank_by_overlap([_match("Dark", (DARK, 1.0))], weights)
    assert ranked == [(W1, 0.0), (W2, 0.0), (W3, 0.0)]
    assert reads.rank_by_overlap([_match("Dark", (DARK, 1.0))], weights, limit=2) == [(W1, 0.0), (W2, 0.0)]


def test_rank_by_overlap_orders_by_distance_and_leaves_out_works_that_meet_nothing():
    weights = {W1: {DARK: 0.3}, W2: {DARK: 1.0}, W3: {DRY: 1.0}}
    ranked = reads.rank_by_overlap([_match("Dark", (DARK, 1.0))], weights)
    assert ranked == [(W2, 0.0), (W1, pytest.approx(0.7))]


@pytest.mark.parametrize(
    ("matches", "carried", "expected"),
    [
        pytest.param([_match("Dark", (DARK, 1.0))], {DARK}, 0.0, id="carries-the-excluded-tag"),
        pytest.param([_match("gloomy", (DARK, 0.75))], {DARK}, 0.25, id="free-text-exclusion"),
        pytest.param(
            [_match("gloomy", (DARK, 0.75)), _match("Dry", (DRY, 1.0))], {DARK, DRY}, 0.0, id="closest-exclusion-wins"
        ),
        pytest.param([_match("Dark", (DARK, 1.0))], {DRY}, None, id="carries-none"),
        pytest.param([], {DARK}, None, id="nothing-excluded"),
    ],
)
def test_raw_exclusion_distance_ignores_provenance(matches, carried, expected):
    assert reads.raw_exclusion_distance(matches, carried) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("pos", "expected"),
    [
        pytest.param({W3: 0.2, W1: 0.2, W2: 0.2}, [W1, W2, W3], id="all-tied"),
        pytest.param({W3: 0.1, W2: 0.2, W1: 0.2}, [W3, W1, W2], id="score-first-then-id"),
    ],
)
def test_apply_exclusions_breaks_ties_by_id(pos, expected):
    assert server._apply_exclusions(pos, {}) == expected


def test_weighted_mean_vector():
    embeddings = {DARK: [1.0, 0.0], DRY: [0.0, 1.0]}
    mean = reads.weighted_mean_vector({DARK: 1.0, DRY: 0.6, GRIM: 1.0}, embeddings)
    assert mean == pytest.approx(np.array([1.0 / 1.6, 0.6 / 1.6]))
    assert reads.weighted_mean_vector({GRIM: 1.0}, embeddings) is None
    assert reads.weighted_mean_vector({}, embeddings) is None


# --- _vibe_score ------------------------------------------------------------------------------------


class _Style:
    def __init__(self, embedding):
        self.style = type("S", (), {"embedding": embedding})()


class _Work:
    def __init__(self, work_id, style_embeddings):
        self.id = work_id
        self.tropes = []
        self.styles = [_Style(e) for e in style_embeddings]
        self.contributors = []


@pytest.mark.parametrize(
    ("tag_vecs", "expected"),
    [
        pytest.param(None, 1.0, id="no-tag-vectors-legacy"),
        pytest.param({}, 1.0, id="untagged-work-legacy"),
        pytest.param({W2: np.array([0.0, 1.0])}, 1.0, id="another-work-is-tagged-legacy"),
        pytest.param({W1: np.array([0.0, 1.0])}, 0.0, id="tagged-work-uses-its-tag-vector-not-its-legacy-rows"),
        pytest.param({W1: np.array([0.5, 0.5])}, 0.5, id="tagged-work-scored-by-its-tag-vector"),
        pytest.param({W1: None}, 0.0, id="tagged-work-with-no-visible-tag-has-no-style"),
    ],
)
def test_vibe_score_reads_a_tagged_work_from_its_tags(tag_vecs, expected):
    work = _Work(W1, [[1.0, 0.0]])
    assert server._vibe_score(work, None, np.array([1.0, 0.0]), tag_vecs) == pytest.approx(expected)


# --- shapes -----------------------------------------------------------------------------------------

TAGS = {
    "pacing": [TagView("Fast-Paced", EVIDENCE, 3)],
    "emotional_distance": [TagView("Clinical", MEMORY, 0)],
    "tone": [TagView("Dark", EVIDENCE), TagView("Gritty", MEMORY)],
    "perspective": [TagView("First-Person", EVIDENCE), TagView("Single POV", EVIDENCE)],
    "humor_style": [TagView("Dry", EVIDENCE)],
}


def test_names_by_field_lists_every_work_field_and_leaves_an_empty_one_empty():
    names = reads.names_by_field(TAGS)
    assert list(names) == [f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK)]
    assert len(names) == 14
    assert names["pacing"] == ["Fast-Paced"]
    assert names["tone"] == ["Dark", "Gritty"]
    assert names["lexicon"] == []
    assert {k for k, v in names.items() if v} == set(TAGS)


def test_style_entries_is_one_entry_per_tag_with_a_fields_tags_together():
    entries = reads.style_entries(TAGS)
    assert all(set(e) == {"attribute", "name"} for e in entries)
    assert sorted((e["attribute"], e["name"]) for e in entries) == sorted(
        (field, tag.name) for field, tags in TAGS.items() for tag in tags
    )
    attributes = [e["attribute"] for e in entries]
    assert attributes == sorted(attributes, key=list(reads.names_by_field({})).index)
    assert reads.style_entries({}) == []


SCALE_ENDS = [
    (f.name, f.radar_axis, f.approved_names[0], f.approved_names[-1], len(f.approved_names))
    for f in SEED_VOCABULARY.fields_for(Entity.WORK)
    if f.radar_axis
]


@pytest.mark.parametrize(("field", "axis", "low", "high", "steps"), SCALE_ENDS, ids=[s[0] for s in SCALE_ENDS])
def test_radar_axis_scores_are_evenly_spaced_from_zero_to_one(field, axis, low, high, steps):
    assert reads.radar_axis_scores({field: [TagView(low, EVIDENCE, 0)]}) == {axis: 0.0}
    assert reads.radar_axis_scores({field: [TagView(high, MEMORY, steps - 1)]}) == {axis: 1.0}
    second = SEED_VOCABULARY.get(Entity.WORK, field).approved_names[1]
    assert reads.radar_axis_scores({field: [TagView(second, EVIDENCE, 1)]}) == {axis: pytest.approx(1 / (steps - 1))}


def test_radar_covers_the_eight_axes_the_chart_draws_and_skips_empty_and_list_fields():
    from agentic_librarian.api.analysis_style import AXES

    assert {s[1] for s in SCALE_ENDS} == set(AXES)
    assert reads.radar_axis_scores(TAGS) == {"pace": 1.0, "warmth": 0.0}
    assert reads.radar_axis_scores({}) == {}


def test_the_cloud_counts_the_five_list_fields_and_not_humor_style():
    assert set(reads.cloud_fields()) == {"tone", "style", "dialogue_style", "perspective", "narrative_structure"}
    assert reads.cloud_tag_names(TAGS) == ["First-Person", "Single POV", "Dark", "Gritty"]


# --- mapping a request to tags ----------------------------------------------------------------------


class _Result:
    def __init__(self, rows=(), scalar=None):
        self._rows, self._scalar = list(rows), scalar

    def __iter__(self):
        return iter(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None

    def scalar(self):
        return self._scalar


class _Row:
    def __init__(self, tag_id, field, name, distance):
        self.id, self.field, self.name, self.distance = tag_id, field, name, distance


class _VocabularySession:
    """Answers the three statements `map_targets` runs, told apart by their SQL."""

    def __init__(self, tags, *, unembedded=0, nearest=None):
        self.tags, self.unembedded, self.nearest = tags, unembedded, nearest
        self.statements: list[str] = []

    def execute(self, statement):
        sql = _compiled(statement)
        self.statements.append(sql)
        if "count(" in sql:
            return _Result(scalar=self.unembedded)
        if "<=>" in sql:
            return _Result([self.nearest] if self.nearest else [])
        return _Result(self.tags)


VOCABULARY_ROWS = [
    (FAST, "pacing", "Fast-Paced", "fast paced"),
    (DARK, "tone", "Dark", "dark"),
    (DRY, "style", "Formal", "formal"),
    (GRIM, "dialogue_style", "Formal", "formal"),
]


def _never_embed(text):
    raise AssertionError(f"an exact tag must not be embedded: {text!r}")


@pytest.mark.parametrize(
    "spelling",
    ["Fast-Paced", "fast paced", "FAST-PACED", "  fast-paced "],
    ids=["canonical", "spaced", "upper", "padded"],
)
def test_an_exact_tag_in_any_spelling_maps_without_embedding(spelling):
    session = _VocabularySession(VOCABULARY_ROWS, unembedded=108)
    assert reads.map_targets(session, [spelling], _never_embed) == [
        TargetMatch(spelling, (MatchedTag(FAST, "pacing", "Fast-Paced", 1.0),))
    ]
    assert len(session.statements) == 1


def test_a_name_that_is_a_tag_of_two_fields_maps_to_both():
    session = _VocabularySession(VOCABULARY_ROWS)
    (match,) = reads.map_targets(session, ["formal"], _never_embed)
    assert {(t.vocabulary_id, t.field) for t in match.tags} == {(DRY, "style"), (GRIM, "dialogue_style")}


def test_free_text_maps_to_the_nearest_tag_at_its_cosine_similarity():
    session = _VocabularySession(VOCABULARY_ROWS, nearest=_Row(DARK, "tone", "Dark", 0.25))
    embedded = []

    def embed(text):
        embedded.append(text)
        return [0.0] * 3

    assert reads.map_targets(session, ["Dark", "", "gloomy and bleak", "   "], embed) == [
        TargetMatch("Dark", (MatchedTag(DARK, "tone", "Dark", 1.0),)),
        TargetMatch("gloomy and bleak", (MatchedTag(DARK, "tone", "Dark", 0.75),)),
    ]
    assert embedded == ["gloomy and bleak"]


def test_free_text_cannot_be_mapped_while_tags_lack_embeddings():
    session = _VocabularySession(VOCABULARY_ROWS, unembedded=3, nearest=_Row(DARK, "tone", "Dark", 0.25))
    with pytest.raises(TagMappingError, match="not every approved book tag is embedded"):
        reads.map_targets(session, ["gloomy"], _never_embed)


def test_free_text_cannot_be_mapped_when_the_request_fails_to_embed():
    def embed(text):
        raise ValueError("no API key")

    with pytest.raises(TagMappingError, match="could not embed"):
        reads.map_targets(_VocabularySession(VOCABULARY_ROWS), ["gloomy"], embed)


def test_free_text_cannot_be_mapped_when_no_tag_is_embedded():
    with pytest.raises(TagMappingError, match="no embedded book tag"):
        reads.map_targets(_VocabularySession([]), ["gloomy"], lambda text: [0.0])


def test_no_targets_reads_nothing():
    session = _VocabularySession(VOCABULARY_ROWS)
    assert reads.map_targets(session, [], _never_embed) == []
    assert session.statements == []


class _FlagSession:
    def __init__(self, any_tagged):
        self.any_tagged = any_tagged

    def execute(self, statement):
        return _Result(scalar=self.any_tagged)


def test_no_tagged_work_means_the_legacy_arm_and_no_mapping(monkeypatch):
    monkeypatch.setattr(reads, "map_targets", lambda *a, **k: pytest.fail("must not map while nothing is tagged"))
    assert server._map_style_requests(_FlagSession(False), _never_embed, ["wry"], ["grim"]) is None


def test_a_request_that_cannot_be_mapped_means_the_legacy_arm(monkeypatch):
    def unavailable(session, targets, embed):
        raise TagMappingError("not every approved book tag is embedded")

    monkeypatch.setattr(reads, "map_targets", unavailable)
    assert server._map_style_requests(_FlagSession(True), _never_embed, ["wry"], []) is None


def test_mapped_requests_come_back_as_targets_then_exclusions(monkeypatch):
    monkeypatch.setattr(reads, "map_targets", lambda session, targets, embed: [f"mapped:{t}" for t in targets])
    assert server._map_style_requests(_FlagSession(True), _never_embed, ["wry"], None) == (["mapped:wry"], [])


# --- SQL --------------------------------------------------------------------------------------------


def test_the_fallback_rule_is_a_scout_record_with_outcome_tagged():
    sql = _compiled(reads.tagged_work_ids_select([W1]))
    assert "FROM style_scout_records" in sql
    assert "style_scout_records.outcome = %(outcome_1)s" in sql
    assert reads.tagged_work_ids_select([W1]).compile().params["outcome_1"] == service.TAGGED == "tagged"
    assert "style_scout_records.work_id IS NOT NULL" in _compiled(reads.any_tagged_work_select())


def test_nearest_tag_select_reads_approved_embedded_book_tags_in_a_fixed_order():
    statement = reads.nearest_tag_select([0.0] * 3)
    sql = _compiled(statement)
    params = statement.compile(dialect=postgresql.dialect()).params
    assert "style_vocabulary.embedding IS NOT NULL" in sql
    assert "style_vocabulary.entity = " in sql and "style_vocabulary.status = " in sql
    assert {"book", "approved"} <= {value for value in params.values() if isinstance(value, str)}
    assert "ORDER BY distance, style_vocabulary.field, style_vocabulary.name" in sql
    assert "LIMIT" in sql


@pytest.mark.parametrize(
    "statement",
    [
        reads.own_tag_rows_select(vocabulary_ids=[FAST]),
        reads.own_tag_rows_select(work_ids=[W1]),
        reads.author_profile_rows_select(vocabulary_ids=[FAST]),
        reads.author_profile_rows_select(work_ids=[W1]),
    ],
    ids=["own-by-tag", "own-by-work", "author-by-tag", "author-by-work"],
)
def test_matching_reads_only_approved_tags_of_tagged_works(statement):
    sql = _compiled(statement)
    assert "EXISTS (SELECT *" in sql and "style_scout_records.outcome = " in sql
    assert "style_vocabulary.status = " in sql
    assert "approved" in statement.compile(dialect=postgresql.dialect()).params.values()


@pytest.mark.parametrize(
    "statement",
    [
        reads.own_tag_rows_select(),
        reads.author_profile_rows_select(),
        reads.own_fields_select([W1]),
        reads.nearest_tag_select([0.0]),
    ],
    ids=["own", "author", "own-fields", "nearest"],
)
def test_narrator_and_edition_tags_cannot_take_part_in_book_matching(statement):
    sql = _compiled(statement)
    assert "narrator_style_tags" not in sql and "edition_style_tags" not in sql
    assert "author_scouted_style_tags" not in sql


def test_author_profile_rows_reach_works_through_author_credits_only():
    sql = _compiled(reads.author_profile_rows_select())
    assert "JOIN author_style_tags ON author_style_tags.author_id = work_contributors.author_id" in sql
    assert "work_contributors.role = " in sql


@pytest.mark.parametrize("builder", [server._work_style_rank_select, server._author_style_rank_select])
def test_legacy_style_arms_are_unchanged_while_nothing_is_tagged(builder):
    sql = _compiled(builder([0.1, 0.2], [W1], 30))
    assert "style_scout_records" not in sql
    assert sql == _compiled(builder([0.1, 0.2], [W1], 30, None, False))


@pytest.mark.parametrize("builder", [server._work_style_rank_select, server._author_style_rank_select])
def test_legacy_style_arms_leave_tagged_works_out_when_the_tag_arm_runs(builder):
    sql = _compiled(builder([0.1, 0.2], [W1], 30, None, True))
    assert "NOT (EXISTS (SELECT *" in sql
    assert "style_scout_records.outcome = " in sql
    assert sql.index("NOT (EXISTS") < sql.index("GROUP BY") < sql.index("ORDER BY score") < sql.index("LIMIT")


def test_a_tag_embedding_is_only_written_while_the_tag_has_none():
    sql = _compiled(service.tag_embedding_update(FAST, [0.0] * 3))
    assert sql.startswith("UPDATE style_vocabulary SET embedding=")
    assert "style_vocabulary.embedding IS NULL" in sql
