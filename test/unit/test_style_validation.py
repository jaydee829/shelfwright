"""Validator rules for scouted style tags: reject whole, never trim (GH #72, #82)."""

import pytest

from agentic_librarian.style_vocab.validation import (
    KnownNames,
    Rule,
    contains_name,
    shape_violations,
    validate_scout_output,
)
from agentic_librarian.style_vocab.vocabulary import (
    SEED_FIELDS,
    SEED_VOCABULARY,
    Entity,
    FieldKind,
    StyleField,
    Tag,
    TagStatus,
    Vocabulary,
)

# Real values from the production styles table (2026-12-10 dump).
PROD_PERSPECTIVE = (
    "3rd person limited, five rotating POVs — each chapter anchored to one of five distinct "
    "protagonists (Anton, Hassan, Jude, Ephyra, Beru)"
)
PROD_HUMOR = "none (or unintentional, not a primary characteristic of thrillers)"
PROD_TONE = "darker than baseline"
PROD_NAME = "Erica-focused"

WORDS = SEED_VOCABULARY.words()
NO_NAMES = KnownNames()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Dark", ()),
        ("Third-Person Limited", ()),
        ("Stream of Consciousness", ()),
        ("Rotating POVs", ()),
        ("Read by Author", ()),
        ("Quietly Menacing", ()),
        ("dark", (Rule.TITLE_CASE,)),
        ("DARK", (Rule.TITLE_CASE,)),
        ("Dark humor", (Rule.TITLE_CASE,)),
        ("Slow-burn", (Rule.TITLE_CASE,)),
        ("of Consciousness", (Rule.TITLE_CASE,)),
        ("Dark And Very Gritty Realism", (Rule.WORD_COUNT, Rule.QUALIFIER)),
        ("One Two Three Four", (Rule.WORD_COUNT,)),
        ("Third-Person-Limited Rotating", (Rule.WORD_COUNT,)),
        ("Dark-", (Rule.WORD_COUNT,)),
        ("Dark (Mostly)", (Rule.PARENTHESES, Rule.QUALIFIER)),
        ("Dark [Grim]", (Rule.PARENTHESES,)),
        ("Five Rotating Povs 5", (Rule.DIGITS, Rule.WORD_COUNT)),
        ("3rd Person", (Rule.DIGITS, Rule.TITLE_CASE)),
        ("Dark, Gritty", (Rule.PUNCTUATION,)),
        ("Dark; Gritty", (Rule.PUNCTUATION,)),
        ("Dark/Gritty", (Rule.PUNCTUATION, Rule.TITLE_CASE)),
        ("Dark — Gritty", (Rule.PUNCTUATION,)),
        ("Narrator's Voice", (Rule.PUNCTUATION,)),
        ("Dark.", (Rule.PUNCTUATION,)),
        ("Dark  Humor", (Rule.WHITESPACE,)),
        ("Dark\tHumor", (Rule.WHITESPACE,)),
        ("Somewhat Dark", (Rule.QUALIFIER,)),
        ("Usually Witty", (Rule.QUALIFIER,)),
        ("Darker Than Most", (Rule.QUALIFIER,)),
        ("Above Baseline", (Rule.QUALIFIER,)),
        ("Mostly-Linear", (Rule.QUALIFIER,)),
        ("None", (Rule.PLACEHOLDER,)),
        ("Unknown", (Rule.PLACEHOLDER,)),
        ("N/A", (Rule.PLACEHOLDER, Rule.PUNCTUATION, Rule.TITLE_CASE)),
        (PROD_TONE, (Rule.QUALIFIER, Rule.TITLE_CASE)),
        (PROD_NAME, (Rule.TITLE_CASE,)),
        (
            PROD_HUMOR,
            (Rule.PARENTHESES, Rule.PUNCTUATION, Rule.WORD_COUNT, Rule.QUALIFIER, Rule.TITLE_CASE),
        ),
        (
            PROD_PERSPECTIVE,
            (Rule.PARENTHESES, Rule.DIGITS, Rule.PUNCTUATION, Rule.WORD_COUNT, Rule.TITLE_CASE),
        ),
    ],
)
def test_shape_violations(value, expected):
    assert shape_violations(value) == expected


@pytest.mark.parametrize(
    ("value", "known", "expected"),
    [
        ("Dark", NO_NAMES, False),
        ("Quietly Menacing", NO_NAMES, False),
        ("Plot-Focused", NO_NAMES, False),
        ("Erica-Focused", NO_NAMES, True),
        (PROD_NAME, NO_NAMES, True),
        ("Tolkien-Esque", NO_NAMES, True),
        ("Kafkaesque", NO_NAMES, True),
        ("Pratchett Style", NO_NAMES, True),
        ("British Accent", NO_NAMES, True),
        ("Scottish Brogue", NO_NAMES, True),
        ("Sanderson Prose", KnownNames(authors=("Brandon Sanderson",)), True),
        ("Kramer Voices", KnownNames(narrators=("Michael Kramer", "Kate Reading")), True),
        ("Stormlight Scale", KnownNames(series="The Stormlight Archive"), True),
        ("Kings Chronicle", KnownNames(title="The Way of Kings"), True),
        # A title word that is ordinary vocabulary must not veto the tag.
        ("Dark Fairytale", KnownNames(title="The Dark Tower"), False),
        ("Tower Imagery", KnownNames(title="The Dark Tower"), True),
        # Filler words in a title are not names.
        ("Quietly Menacing", KnownNames(title="The Book of the New Sun", series="A Series"), False),
        # Punctuation inside a known name does not hide its words.
        ("Corey Prose", KnownNames(authors=("James S.A. Corey",)), True),
    ],
)
def test_contains_name(value, known, expected):
    assert contains_name(value, known, WORDS) is expected


def _work(raw, known=NO_NAMES):
    return validate_scout_output(raw, Entity.WORK, known)


def test_clean_response_is_accepted_in_full():
    raw = {
        "pacing": "Brisk",
        "prose_density": "Lean",
        "thematic_depth": "Weighty",
        "interiority": "Introspective",
        "humor": "Occasional Humor",
        "emotional_distance": "Warm",
        "lexicon": "Everyday",
        "world_building": "Expansive",
        "humor_style": ["Dry"],
        "perspective": ["Third-Person Limited", "Rotating POVs"],
        "narrative_structure": ["Linear", "Interludes"],
        "tone": ["Heroic", "Hopeful"],
        "style": ["Transparent Prose", "Cinematic"],
        "dialogue_style": ["Naturalistic"],
    }
    result = _work(raw)
    assert result.is_clean
    assert result.proposed == {}
    assert result.accepted == {
        "pacing": ["Brisk"],
        "prose_density": ["Lean"],
        "thematic_depth": ["Weighty"],
        "interiority": ["Introspective"],
        "humor": ["Occasional Humor"],
        "emotional_distance": ["Warm"],
        "lexicon": ["Everyday"],
        "world_building": ["Expansive"],
        "humor_style": ["Dry"],
        "perspective": ["Third-Person Limited", "Rotating POVs"],
        "narrative_structure": ["Linear", "Interludes"],
        "tone": ["Heroic", "Hopeful"],
        "style": ["Transparent Prose", "Cinematic"],
        "dialogue_style": ["Naturalistic"],
    }


@pytest.mark.parametrize("raw", [None, [], "Brisk", 3, [{"pacing": "Brisk"}]])
def test_a_response_that_is_not_an_object_is_rejected_whole(raw):
    result = _work(raw)
    assert [r.rule for r in result.rejections] == [Rule.NOT_AN_OBJECT]
    assert result.rejections[0].field is None
    assert all(tags == [] for tags in result.accepted.values())
    assert set(result.accepted) == {f.name for f in SEED_VOCABULARY.fields_for(Entity.WORK)}


@pytest.mark.parametrize(
    "key",
    ["genre", "stakes", "spice", "lexicon_flavor", "world_building_mode", "deviates_from_baseline", "Pacing"],
)
def test_field_outside_the_agreed_set_is_dropped(key):
    result = _work({key: "Brisk", "pacing": "Brisk"})
    assert [(r.field, r.rule) for r in result.rejections] == [(key, Rule.UNKNOWN_FIELD)]
    assert result.accepted["pacing"] == ["Brisk"]
    assert key not in result.accepted
    assert result.proposed == {}


@pytest.mark.parametrize("author_key", ["Clive Cussler", "Candice Fox", "James Patterson"])
def test_nested_author_name_key_is_dropped_and_not_hoisted(author_key):
    result = _work({author_key: {"pacing": "Fast-Paced", "tone": ["Dark"]}})
    assert [(r.field, r.rule) for r in result.rejections] == [(author_key, Rule.UNKNOWN_FIELD)]
    assert result.accepted["pacing"] == []
    assert result.accepted["tone"] == []
    assert result.proposed == {}


@pytest.mark.parametrize(
    ("field_name", "value", "rule"),
    [
        ("pacing", {"value": "Brisk"}, Rule.NESTED_VALUE),
        ("tone", {"primary": "Dark"}, Rule.NESTED_VALUE),
        ("tone", [{"tag": "Dark"}], Rule.NESTED_VALUE),
        ("tone", [["Dark"]], Rule.NESTED_VALUE),
        ("pacing", 3, Rule.WRONG_TYPE),
        ("pacing", True, Rule.WRONG_TYPE),
        ("tone", ["Dark", 2], Rule.WRONG_TYPE),
    ],
)
def test_nested_or_non_string_value_rejects_the_field(field_name, value, rule):
    result = _work({field_name: value})
    assert [(r.field, r.rule, r.value) for r in result.rejections] == [(field_name, rule, value)]
    assert result.accepted[field_name] == []
    assert result.proposed == {}


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("pacing", None),
        ("pacing", ""),
        ("pacing", "   "),
        ("tone", []),
        ("tone", None),
        ("tone", [""]),
        ("tone", [None]),
    ],
)
def test_empty_answers_are_empty_not_rejections(field_name, value):
    result = _work({field_name: value})
    assert result.is_clean
    assert result.accepted[field_name] == []
    assert result.proposed == {}


@pytest.mark.parametrize(
    ("field_name", "value", "expected"),
    [
        ("pacing", ["Brisk"], ["Brisk"]),
        ("pacing", " Brisk ", ["Brisk"]),
        ("tone", "Dark", ["Dark"]),
        ("tone", ["Dark", "Dark", "Grim"], ["Dark", "Grim"]),
    ],
)
def test_json_container_shape_is_tolerated(field_name, value, expected):
    result = _work({field_name: value})
    assert result.is_clean
    assert result.accepted[field_name] == expected


@pytest.mark.parametrize(
    ("field_name", "value", "rule", "all_rules"),
    [
        (
            "perspective",
            PROD_PERSPECTIVE,
            Rule.PARENTHESES,
            (Rule.PARENTHESES, Rule.DIGITS, Rule.PUNCTUATION, Rule.WORD_COUNT, Rule.TITLE_CASE),
        ),
        ("tone", PROD_TONE, Rule.QUALIFIER, (Rule.QUALIFIER, Rule.TITLE_CASE)),
        ("perspective", PROD_NAME, Rule.TITLE_CASE, (Rule.TITLE_CASE, Rule.NAME)),
        ("perspective", "Erica-Focused", Rule.NAME, (Rule.NAME,)),
        (
            "humor",
            PROD_HUMOR,
            Rule.PARENTHESES,
            (Rule.PARENTHESES, Rule.PUNCTUATION, Rule.WORD_COUNT, Rule.QUALIFIER, Rule.TITLE_CASE),
        ),
        ("humor_style", "None", Rule.PLACEHOLDER, (Rule.PLACEHOLDER,)),
        ("tone", "dark", Rule.TITLE_CASE, (Rule.TITLE_CASE,)),
        ("pacing", "fast-paced", Rule.TITLE_CASE, (Rule.TITLE_CASE,)),
        ("pacing", "Glacial", Rule.NOT_IN_SCALE, (Rule.NOT_IN_SCALE,)),
        # A tag that is valid for another field is still off this scale.
        ("pacing", "Dark", Rule.NOT_IN_SCALE, (Rule.NOT_IN_SCALE,)),
        ("pacing", "Brisk To Fast-Paced", Rule.NOT_IN_SCALE, (Rule.NOT_IN_SCALE,)),
        ("pacing", "Brisk, Fast-Paced", Rule.PUNCTUATION, (Rule.PUNCTUATION,)),
    ],
)
def test_bad_value_is_rejected_whole_with_its_rule(field_name, value, rule, all_rules):
    result = _work({field_name: [value] if field_name not in {"pacing", "humor"} else value})
    assert [(r.field, r.value, r.rule, r.all_rules) for r in result.rejections] == [
        (field_name, value, rule, all_rules)
    ]
    assert result.accepted[field_name] == []
    assert result.proposed == {}


def test_a_bad_value_does_not_take_good_neighbours_with_it():
    result = _work({"tone": ["Dark", PROD_TONE, "Grim"]})
    assert result.accepted["tone"] == ["Dark", "Grim"]
    assert [(r.value, r.rule) for r in result.rejections] == [(PROD_TONE, Rule.QUALIFIER)]


def test_the_clean_part_of_a_bad_value_is_never_salvaged():
    # "Third-Person Limited" is a real tag, but the value as a whole is not.
    result = _work({"perspective": ["Third-Person Limited Rotating Hassan"]})
    assert result.accepted["perspective"] == []
    assert result.proposed == {}
    assert [r.rule for r in result.rejections] == [Rule.WORD_COUNT]


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("tone", ["Dark", "Grim", "Gritty", "Cynical"]),
        ("humor_style", ["Dry", "Witty", "Snarky"]),
        ("dialogue_style", ["Terse", "Naturalistic", "Quietly Menacing"]),
        ("pacing", ["Brisk", "Fast-Paced"]),
    ],
)
def test_too_many_tags_rejects_the_whole_field(field_name, value):
    result = _work({field_name: value})
    assert [(r.field, r.rule, r.value) for r in result.rejections] == [(field_name, Rule.CARDINALITY, value)]
    assert result.accepted[field_name] == []
    assert result.proposed == {}


def test_a_rejected_value_does_not_count_toward_the_limit():
    result = _work({"tone": ["Dark", "Grim", "Gritty", PROD_TONE]})
    assert result.accepted["tone"] == ["Dark", "Grim", "Gritty"]
    assert [r.rule for r in result.rejections] == [Rule.QUALIFIER]


def test_well_formed_unknown_tag_on_a_tags_field_is_proposed_not_accepted():
    result = _work({"tone": ["Dark", "Quietly Menacing"]})
    assert result.is_clean
    assert result.accepted["tone"] == ["Dark"]
    assert result.proposed == {"tone": ["Quietly Menacing"]}
    assert result.tags("tone") == ["Dark", "Quietly Menacing"]


@pytest.mark.parametrize(
    ("value", "known"),
    [
        ("Sanderson Prose", KnownNames(authors=("Brandon Sanderson",))),
        ("Stormlight Scale", KnownNames(series="The Stormlight Archive")),
        ("Kings Chronicle", KnownNames(title="The Way of Kings")),
        ("Kramer Cadence", KnownNames(narrators=("Michael Kramer",))),
        ("British Wit", NO_NAMES),
    ],
)
def test_a_proposal_containing_a_name_is_rejected(value, known):
    result = _work({"style": [value]}, known)
    assert [(r.value, r.rule) for r in result.rejections] == [(value, Rule.NAME)]
    assert result.proposed == {}


def test_an_approved_tag_is_not_vetoed_by_a_title_that_shares_its_word():
    result = _work({"tone": ["Dark"]}, KnownNames(title="Dark Matter"))
    assert result.is_clean
    assert result.accepted["tone"] == ["Dark"]


def test_narrator_fields_are_validated_against_the_narrator_set():
    raw = {
        "pacing": "Rapid-Fire",
        "voice_differentiation": "Fully Voiced",
        "gender_range": "Cross-Gender Voices",
        "consistency": "Unwavering",
        "accent_dialect": ["Multiple Accents", "British Accent"],
        "pitch_tone": ["Deep Voice", "Gravelly"],
        "emotional_range": ["Expressive"],
        "performance_type": ["Solo Narration"],
        "tone": ["Dark"],
    }
    result = validate_scout_output(raw, Entity.NARRATOR, KnownNames(narrators=("Some Narrator",)))
    assert result.accepted == {
        "pacing": ["Rapid-Fire"],
        "voice_differentiation": ["Fully Voiced"],
        "gender_range": ["Cross-Gender Voices"],
        "consistency": ["Unwavering"],
        "accent_dialect": ["Multiple Accents"],
        "pitch_tone": ["Deep Voice", "Gravelly"],
        "emotional_range": ["Expressive"],
    }
    assert result.proposed == {}
    assert [(r.field, r.value, r.rule) for r in result.rejections] == [
        ("accent_dialect", "British Accent", Rule.NAME),
        # Edition-level since 2026-12-11: no longer a narrator field.
        ("performance_type", ["Solo Narration"], Rule.UNKNOWN_FIELD),
        ("tone", ["Dark"], Rule.UNKNOWN_FIELD),
    ]


def test_edition_fields_are_validated_against_the_edition_set():
    raw = {
        "production_quality": "Studio Polish",
        "performance_type": ["Solo Narration", "Read by Author", "Sound Design"],
        "consistency": "Steady",
    }
    result = validate_scout_output(raw, Entity.EDITION)
    assert result.accepted == {
        "production_quality": ["Studio Polish"],
        "performance_type": ["Solo Narration", "Read by Author", "Sound Design"],
    }
    assert [(r.field, r.rule) for r in result.rejections] == [("consistency", Rule.UNKNOWN_FIELD)]


def test_work_scale_tag_is_off_the_narrator_scale_of_the_same_field_name():
    result = validate_scout_output({"pacing": "Slow-Burn"}, Entity.NARRATOR)
    assert [r.rule for r in result.rejections] == [Rule.NOT_IN_SCALE]


def _vocabulary_with_reviewed_tone_rows() -> Vocabulary:
    reviewed = (
        Tag("Quietly Menacing", "Calm on the surface, threatening underneath.", TagStatus.PROPOSED),
        Tag("Bleak", "Without comfort.", TagStatus.REJECTED, alias_to="Grim"),
        Tag("Edgy", "Rejected with no replacement.", TagStatus.REJECTED),
    )
    fields = tuple(
        StyleField(f.name, f.entities, f.kind, f.max_tags, (*f.tags, *reviewed), f.description, cloud=f.cloud)
        if f.name == "tone"
        else f
        for f in SEED_FIELDS
    )
    return Vocabulary(fields)


@pytest.mark.parametrize(
    ("value", "accepted", "proposed", "rules"),
    [
        # Rejected with an alias: the same suggestion resolves to the approved tag.
        (["Bleak"], ["Grim"], {}, []),
        (["Bleak", "Grim"], ["Grim"], {}, []),
        # Rejected without an alias: refused, and never proposed a second time.
        (["Edgy"], [], {}, [Rule.REJECTED_TAG]),
        # Already proposed: linked as proposed again, still not accepted.
        (["Quietly Menacing"], [], {"tone": ["Quietly Menacing"]}, []),
    ],
)
def test_reviewed_rows_change_how_a_suggestion_resolves(value, accepted, proposed, rules):
    result = validate_scout_output({"tone": value}, Entity.WORK, NO_NAMES, _vocabulary_with_reviewed_tone_rows())
    assert result.accepted["tone"] == accepted
    assert result.proposed == proposed
    assert [r.rule for r in result.rejections] == rules


def test_proposed_and_rejected_rows_are_not_shown_as_approved():
    tone = _vocabulary_with_reviewed_tone_rows().get(Entity.WORK, "tone")
    assert tone.kind is FieldKind.TAGS
    assert "Quietly Menacing" not in tone.approved_names
    assert "Bleak" not in tone.approved_names
    assert "Edgy" not in tone.approved_names


def test_result_serialises_for_the_report():
    result = _work({"tone": ["Dark", "Quietly Menacing", PROD_TONE], "genre": "Fantasy"})
    as_dict = result.to_dict()
    assert as_dict["accepted"]["tone"] == ["Dark"]
    assert as_dict["proposed"] == {"tone": ["Quietly Menacing"]}
    assert as_dict["rejections"] == [
        {"field": "tone", "value": PROD_TONE, "rule": "qualifier", "all_rules": ["qualifier", "title_case"]},
        {"field": "genre", "value": "Fantasy", "rule": "unknown_field", "all_rules": ["unknown_field"]},
    ]
