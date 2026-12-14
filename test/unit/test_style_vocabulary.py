"""The seed vocabulary must itself obey every rule the validator enforces on scouts."""

import dataclasses

import pytest

from agentic_librarian.api import analysis_style
from agentic_librarian.style_vocab.validation import PLACE_WORDS, shape_violations
from agentic_librarian.style_vocab.vocabulary import (
    SEED_FIELDS,
    SEED_VOCABULARY,
    Entity,
    FieldKind,
    StyleField,
    Tag,
    Vocabulary,
    split_words,
)

_ALL_TAGS = [(f.name, f.entities[0].value, t.name) for f in SEED_FIELDS for t in f.tags]
_FIELD_IDS = [f"{f.entities[0].value}:{f.name}" for f in SEED_FIELDS]


@pytest.mark.parametrize(("field_name", "entity", "tag"), _ALL_TAGS)
def test_every_seed_tag_passes_the_shape_rules(field_name, entity, tag):
    assert shape_violations(tag) == ()


@pytest.mark.parametrize(("field_name", "entity", "tag"), _ALL_TAGS)
def test_no_seed_tag_uses_a_place_word(field_name, entity, tag):
    # Seed words are exempt from the name check, so a place word in the seed would
    # silently whitelist itself for every proposal.
    assert not PLACE_WORDS.intersection(split_words(tag))


@pytest.mark.parametrize("style_field", SEED_FIELDS, ids=_FIELD_IDS)
def test_field_shape(style_field):
    names = [t.name for t in style_field.tags]
    assert len(names) == len(set(names))
    assert all(t.definition.strip() for t in style_field.tags)
    assert style_field.description.strip()
    if style_field.kind is FieldKind.SCALE:
        assert style_field.max_tags == 1
        assert len(names) >= 2
    else:
        # perspective goes to five: two grammatical persons, one viewpoint count and the two
        # modifiers; performance_type to four (Dramatized + Full Cast + Sound Design + Abridged).
        limit = {"perspective": 5, "performance_type": 4}.get(style_field.name, 3)
        assert 1 <= style_field.max_tags <= limit
        # Only performance_type is a closed list (owner, 2026-12-13).
        assert style_field.closed is (style_field.name == "performance_type")
        assert style_field.accepts_proposals is not style_field.closed
        assert style_field.radar_axis is None


def test_radar_scales_match_the_analysis_axes():
    """Each radar axis the chart draws is fed by exactly one work scale field (the mapping the
    legacy radar used, pinned by value since ADR-087 removed the legacy table)."""
    radar = {f.name: f.radar_axis for f in SEED_VOCABULARY.fields_for(Entity.WORK) if f.radar_axis}
    assert radar == {
        "pacing": "pace",
        "prose_density": "density",
        "thematic_depth": "depth",
        "interiority": "inner_focus",
        "humor": "humor",
        "emotional_distance": "warmth",
        "lexicon": "lexicon",
        "world_building": "world_building",
    }
    assert sorted(radar.values()) == sorted(analysis_style.AXES)
    assert all(SEED_VOCABULARY.get(Entity.WORK, name).is_scale for name in radar)


def test_cloud_fields_are_the_legacy_four_plus_narrative_structure():
    cloud = {f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK) if f.cloud}
    assert cloud == {"tone", "style", "dialogue_style", "perspective", "narrative_structure"}


def test_work_and_author_share_one_field_set_and_narrator_has_its_own():
    work = [f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK)]
    author = [f.name for f in SEED_VOCABULARY.fields_for(Entity.AUTHOR)]
    narrator = [f.name for f in SEED_VOCABULARY.fields_for(Entity.NARRATOR)]
    assert work == author
    assert work == [
        "pacing",
        "prose_density",
        "thematic_depth",
        "interiority",
        "humor",
        "emotional_distance",
        "lexicon",
        "world_building",
        "humor_style",
        "perspective",
        "narrative_structure",
        "tone",
        "style",
        "dialogue_style",
    ]
    assert narrator == [
        "pacing",
        "voice_differentiation",
        "gender_range",
        "consistency",
        "accent_dialect",
        "pitch_tone",
        "emotional_range",
    ]
    # The recording's casting and production belong to the edition, not the narrator.
    assert [f.name for f in SEED_VOCABULARY.fields_for(Entity.EDITION)] == ["production_quality", "performance_type"]


@pytest.mark.parametrize(
    "dropped",
    ["Cozy", "Romantic", "Hard-Boiled", "Polished", "Character-Driven", "Action-Driven"],
)
def test_owner_dropped_tags_are_absent(dropped):
    assert dropped not in {t.name for f in SEED_FIELDS for t in f.tags}


@pytest.mark.parametrize(
    ("field_name", "tag"),
    [("perspective", "Unreliable Narrator"), ("perspective", "Ensemble Cast"), ("humor_style", "Whimsical")],
)
def test_owner_kept_tags_are_present(field_name, tag):
    assert tag in SEED_VOCABULARY.get(Entity.WORK, field_name).approved_names


def test_whimsical_has_exactly_one_home():
    homes = [f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK) if "Whimsical" in f.approved_names]
    assert homes == ["humor_style"]


@pytest.mark.parametrize("gone", ["genre", "stakes", "spice", "lexicon_flavor", "world_building_mode"])
def test_dropped_fields_are_absent(gone):
    assert SEED_VOCABULARY.get(Entity.WORK, gone) is None
    assert SEED_VOCABULARY.get(Entity.AUTHOR, gone) is None


@pytest.mark.parametrize(
    ("field_name", "tag", "expected"),
    [
        ("pacing", "Slow-Burn", 0.0),
        ("pacing", "Measured", 1 / 3),
        ("pacing", "Fast-Paced", 1.0),
        ("prose_density", "Balanced", 0.5),
        ("emotional_distance", "Clinical", 0.0),
        ("emotional_distance", "Intimate", 1.0),
    ],
)
def test_position_score_is_index_over_steps_minus_one(field_name, tag, expected):
    assert SEED_VOCABULARY.get(Entity.WORK, field_name).position_score(tag) == pytest.approx(expected)


@pytest.mark.parametrize(("field_name", "tag"), [("pacing", "Glacial"), ("tone", "Dark")])
def test_position_score_is_none_off_scale_or_for_a_tags_field(field_name, tag):
    assert SEED_VOCABULARY.get(Entity.WORK, field_name).position_score(tag) is None


def test_narrator_pacing_is_a_different_scale_from_work_pacing():
    work = SEED_VOCABULARY.get(Entity.WORK, "pacing").approved_names
    narrator = SEED_VOCABULARY.get(Entity.NARRATOR, "pacing").approved_names
    assert work == ("Slow-Burn", "Measured", "Brisk", "Fast-Paced")
    assert narrator == ("Slow-Paced", "Measured", "Brisk", "Rapid-Fire")


def test_a_field_defined_twice_for_one_entity_is_refused():
    clash = StyleField("pacing", (Entity.WORK,), FieldKind.SCALE, 1, (Tag("A", "a"), Tag("B", "b")), "dup")
    with pytest.raises(ValueError, match="duplicate style field"):
        Vocabulary((*SEED_FIELDS, clash))


def test_tag_counts_are_the_documented_ones():
    counts = {f"{f.entities[0].value}:{f.name}": len(f.tags) for f in SEED_FIELDS}
    assert counts == {
        "work:pacing": 4,
        "work:prose_density": 5,
        "work:thematic_depth": 4,
        "work:interiority": 4,
        "work:humor": 4,
        "work:emotional_distance": 5,
        "work:lexicon": 4,
        "work:world_building": 4,
        "work:humor_style": 8,
        "work:perspective": 10,
        "work:narrative_structure": 12,
        "work:tone": 17,
        "work:style": 18,
        "work:dialogue_style": 9,
        "narrator:pacing": 4,
        "narrator:voice_differentiation": 4,
        "narrator:gender_range": 2,
        "narrator:consistency": 3,
        "narrator:accent_dialect": 5,
        "narrator:pitch_tone": 8,
        "narrator:emotional_range": 8,
        "edition:production_quality": 3,
        "edition:performance_type": 10,
    }
    # 151 seeded by a7b8c9d0e1f2, four performance_type tags by d0e1f2a3b4c5.
    assert sum(counts.values()) == 155


def test_vocabulary_is_immutable():
    with pytest.raises(dataclasses.FrozenInstanceError):
        SEED_FIELDS[0].name = "changed"
