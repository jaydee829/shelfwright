"""Validate a style scout's raw JSON against the vocabulary. Pure functions, no I/O.

A value is accepted whole or rejected whole. Nothing here trims, re-cases, splits or
nearest-matches a value: repairing a bad value is how one book's detail ended up on other
books (GH #82). The only tolerated normalisation is the JSON container (a bare string for a
one-item list and the reverse), which carries no content.

Name detection is a heuristic, and the residual is deliberate: a name the catalog does not
hold (a character, say) that is Title Case and otherwise well-formed passes as a PROPOSED
tag. That is safe only because proposed tags are invisible to every consumer until a human
approves them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from agentic_librarian.style_vocab.vocabulary import (
    SEED_VOCABULARY,
    Entity,
    StyleField,
    TagStatus,
    Vocabulary,
    split_words,
)


class Rule(StrEnum):
    """Why a value, field or response was rejected."""

    NOT_AN_OBJECT = "not_an_object"
    UNKNOWN_FIELD = "unknown_field"
    NESTED_VALUE = "nested_value"
    WRONG_TYPE = "wrong_type"
    PLACEHOLDER = "placeholder"
    WHITESPACE = "whitespace"
    PARENTHESES = "parentheses"
    DIGITS = "digits"
    PUNCTUATION = "punctuation"
    WORD_COUNT = "word_count"
    QUALIFIER = "qualifier"
    TITLE_CASE = "title_case"
    NAME = "name"
    NOT_IN_SCALE = "not_in_scale"
    REJECTED_TAG = "rejected_tag"
    CARDINALITY = "cardinality"


MAX_WORDS = 3

# Words that hedge or compare. A style applies or it does not.
QUALIFIER_WORDS: frozenset[str] = frozenset(
    {
        "than",
        "usually",
        "usual",
        "somewhat",
        "baseline",
        "mostly",
        "often",
        "sometimes",
        "some",
        "but",
        "though",
        "although",
        "especially",
        "primarily",
        "occasionally",
        "varies",
        "varying",
        "typical",
        "typically",
        "generally",
        "slightly",
        "very",
        "more",
        "less",
        "rather",
        "quite",
        "fairly",
        "relatively",
        "largely",
        "mainly",
        "partly",
        "almost",
        "nearly",
        "maybe",
        "perhaps",
        "probably",
        "arguably",
        "except",
        "unless",
        "versus",
        "compared",
        "not",
    }
)

# A whole value that means "no answer". Rejected (and counted) instead of becoming a proposal.
PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {"none", "n/a", "unknown", "null", "nil", "na", "other", "various", "unspecified", "undetermined", "not applicable"}
)

_MINOR_WORDS: frozenset[str] = frozenset({"of", "by", "and", "in", "the", "to", "for", "a"})
_ACRONYMS: frozenset[str] = frozenset({"POV", "POVs"})
_BRACKETS = frozenset("()[]{}")

# "<Something>-Focused", "<Something> Style": when <Something> is not a vocabulary word it is
# almost always a name ("Erica-Focused", "Tolkien-Esque").
_NAME_TAILS: frozenset[str] = frozenset(
    {"focused", "centric", "centered", "centred", "esque", "like", "style", "inspired", "led"}
)

# Common place and nationality words, mainly to keep "British Accent" out of narrator tags.
# Not exhaustive: human review of proposals is the backstop.
PLACE_WORDS: frozenset[str] = frozenset(
    {
        "african",
        "american",
        "asian",
        "australian",
        "british",
        "canadian",
        "caribbean",
        "celtic",
        "chinese",
        "cockney",
        "dutch",
        "english",
        "european",
        "french",
        "german",
        "indian",
        "irish",
        "italian",
        "japanese",
        "korean",
        "latin",
        "london",
        "mexican",
        "midwestern",
        "nordic",
        "russian",
        "scandinavian",
        "scottish",
        "spanish",
        "swedish",
        "texan",
        "transatlantic",
        "welsh",
        "yorkshire",
    }
)

_NAME_STOPWORDS: frozenset[str] = frozenset({"the", "and", "for", "with", "from", "book", "novel", "series", "saga"})


@dataclass(frozen=True)
class KnownNames:
    """Names tied to the entity being scouted. A proposed tag may not contain any of them."""

    title: str | None = None
    series: str | None = None
    authors: tuple[str, ...] = ()
    narrators: tuple[str, ...] = ()

    def tokens(self) -> frozenset[str]:
        """Lower-cased name words of three or more letters, minus filler words."""
        raw = [self.title or "", self.series or "", *self.authors, *self.narrators]
        out: set[str] = set()
        for text in raw:
            cleaned = "".join(ch if ch.isalpha() else " " for ch in text.lower())
            out.update(w for w in cleaned.split() if len(w) >= 3 and w not in _NAME_STOPWORDS)
        return frozenset(out)


@dataclass(frozen=True)
class Rejection:
    """One rejected value, field or response.

    Attributes:
        field: The JSON key, or None when the whole response was rejected.
        value: The offending value as returned by the scout.
        rule: The first rule broken, in the fixed order of ``Rule``. Used for counts.
        all_rules: Every rule the value broke.
    """

    field: str | None
    value: Any
    rule: Rule
    all_rules: tuple[Rule, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "value": self.value,
            "rule": self.rule.value,
            "all_rules": [r.value for r in self.all_rules],
        }


@dataclass
class ValidationResult:
    """Outcome of validating one scout response.

    Attributes:
        accepted: Approved tags per field. Every field of the entity is a key; empty list
            when the scout gave nothing usable.
        proposed: New tags per field that passed the shape rules. Only fields with proposals.
        rejections: Everything that was dropped, with the rule that dropped it.
    """

    accepted: dict[str, list[str]] = field(default_factory=dict)
    proposed: dict[str, list[str]] = field(default_factory=dict)
    rejections: list[Rejection] = field(default_factory=list)

    @property
    def is_clean(self) -> bool:
        """True when nothing was rejected."""
        return not self.rejections

    def tags(self, field_name: str) -> list[str]:
        """Accepted then proposed tags for a field."""
        return [*self.accepted.get(field_name, []), *self.proposed.get(field_name, [])]

    def to_dict(self) -> dict[str, Any]:
        return {
            "accepted": self.accepted,
            "proposed": self.proposed,
            "rejections": [r.to_dict() for r in self.rejections],
        }


def _letters(text: str) -> str:
    return "".join(ch for ch in text if ch.isalpha())


def _is_title_case_part(part: str, *, first: bool) -> bool:
    if part in _ACRONYMS:
        return True
    if not first and part in _MINOR_WORDS:
        return True
    return part[:1].isupper() and (len(part) == 1 or part[1:].islower())


def shape_violations(value: str) -> tuple[Rule, ...]:
    """Every shape rule ``value`` breaks, in ``Rule`` order. Empty means well-formed.

    Shape rules know nothing about the vocabulary or about names: Title Case, one to three
    words, letters and single hyphens only, no brackets, no digits, no qualifier words.
    """
    broken: list[Rule] = []
    if value.strip().lower() in PLACEHOLDER_VALUES:
        broken.append(Rule.PLACEHOLDER)
    if value != " ".join(value.split()):
        broken.append(Rule.WHITESPACE)
    if any(ch in _BRACKETS for ch in value):
        broken.append(Rule.PARENTHESES)
    if any(ch.isdigit() for ch in value):
        broken.append(Rule.DIGITS)
    if any(not (ch.isalpha() or ch.isdigit() or ch in " -" or ch in _BRACKETS or ch.isspace()) for ch in value):
        broken.append(Rule.PUNCTUATION)

    words = value.split()
    hyphen_parts = [word.split("-") for word in words]
    malformed_hyphen = any(len(parts) > 2 or "" in parts for parts in hyphen_parts)
    if not 1 <= len(words) <= MAX_WORDS or malformed_hyphen:
        broken.append(Rule.WORD_COUNT)
    # Casing and qualifiers are judged on the letters alone, so a stray comma is reported as
    # punctuation and not a second time as bad casing.
    flat = [_letters(part) for parts in hyphen_parts for part in parts]
    flat = [part for part in flat if part]
    if QUALIFIER_WORDS.intersection(part.lower() for part in flat):
        broken.append(Rule.QUALIFIER)
    if not flat or not all(_is_title_case_part(part, first=(i == 0)) for i, part in enumerate(flat)):
        broken.append(Rule.TITLE_CASE)
    return tuple(broken)


def contains_name(value: str, known: KnownNames, vocabulary_words: frozenset[str]) -> bool:
    """Heuristic: does ``value`` contain a name of any kind?

    True when a word matches the entity's known names or a place word (and is not itself a
    vocabulary word), or when the value has the "<Non-vocabulary word>-Focused" shape.
    """
    words = [w for w in (_letters(part) for part in split_words(value)) if w]
    known_tokens = known.tokens()
    for i, word in enumerate(words):
        if word in vocabulary_words:
            continue
        if word in known_tokens or word in PLACE_WORDS:
            return True
        if len(word) > 5 and word.endswith("esque"):
            return True
        if i + 1 < len(words) and words[i + 1] in _NAME_TAILS:
            return True
    return False


def _value_violations(value: str, known: KnownNames, vocabulary_words: frozenset[str]) -> tuple[Rule, ...]:
    broken = list(shape_violations(value))
    if contains_name(value, known, vocabulary_words):
        broken.append(Rule.NAME)
    return tuple(broken)


def _as_items(raw_value: Any) -> tuple[list[str] | None, Rule | None]:
    """Normalise the JSON container to a list of non-empty strings, or name the type error."""
    if raw_value is None:
        return [], None
    if isinstance(raw_value, dict):
        return None, Rule.NESTED_VALUE
    if isinstance(raw_value, str):
        return ([raw_value.strip()] if raw_value.strip() else []), None
    if isinstance(raw_value, list):
        if any(isinstance(item, dict | list) for item in raw_value):
            return None, Rule.NESTED_VALUE
        if any(item is not None and not isinstance(item, str) for item in raw_value):
            return None, Rule.WRONG_TYPE
        return [item.strip() for item in raw_value if item is not None and item.strip()], None
    return None, Rule.WRONG_TYPE


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _validate_field(
    style_field: StyleField,
    raw_value: Any,
    known: KnownNames,
    vocabulary_words: frozenset[str],
) -> tuple[list[str], list[str], list[Rejection]]:
    name = style_field.name
    items, type_error = _as_items(raw_value)
    if items is None:
        return [], [], [Rejection(name, raw_value, type_error, (type_error,))]
    items = _dedupe(items)

    accepted: list[str] = []
    proposed: list[str] = []
    rejections: list[Rejection] = []
    approved = set(style_field.approved_names)

    for item in items:
        if item in approved:
            accepted.append(item)
            continue
        row = style_field.tag(item)
        if row is not None and row.status is TagStatus.REJECTED:
            if row.alias_to in approved:
                accepted.append(row.alias_to)
            else:
                rejections.append(Rejection(name, item, Rule.REJECTED_TAG, (Rule.REJECTED_TAG,)))
            continue
        if row is not None and row.status is TagStatus.PROPOSED and not style_field.is_scale:
            proposed.append(item)
            continue
        broken = _value_violations(item, known, vocabulary_words)
        if broken:
            rejections.append(Rejection(name, item, broken[0], broken))
        elif style_field.is_scale:
            rejections.append(Rejection(name, item, Rule.NOT_IN_SCALE, (Rule.NOT_IN_SCALE,)))
        else:
            proposed.append(item)

    accepted = _dedupe(accepted)
    if len(accepted) + len(proposed) > style_field.max_tags:
        # Over the limit the scout has not chosen, and choosing for it would be a repair.
        rejections.append(Rejection(name, raw_value, Rule.CARDINALITY, (Rule.CARDINALITY,)))
        return [], [], rejections
    return accepted, proposed, rejections


def validate_scout_output(
    raw: Any,
    entity: Entity,
    known: KnownNames | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> ValidationResult:
    """Validate one scout response.

    Args:
        raw: The parsed JSON the scout returned (any type; None for an unparseable response).
        entity: What was scouted.
        known: Title, series, author and narrator names tied to the entity.
        vocabulary: Fields and tags to validate against.

    Returns:
        Accepted tags per field, proposed new tags per field, and every rejection with its rule.
    """
    known = known or KnownNames()
    fields = vocabulary.fields_for(entity)
    result = ValidationResult(accepted={f.name: [] for f in fields})
    if not isinstance(raw, dict):
        result.rejections.append(Rejection(None, raw, Rule.NOT_AN_OBJECT, (Rule.NOT_AN_OBJECT,)))
        return result

    vocabulary_words = vocabulary.words()
    by_name = {f.name: f for f in fields}
    for key, raw_value in raw.items():
        style_field = by_name.get(key)
        if style_field is None:
            # Dropped with its whole value. Nested keys are not hoisted: hoisting is how
            # co-author names became field names.
            result.rejections.append(Rejection(str(key), raw_value, Rule.UNKNOWN_FIELD, (Rule.UNKNOWN_FIELD,)))
            continue
        accepted, proposed, rejections = _validate_field(style_field, raw_value, known, vocabulary_words)
        result.accepted[key] = accepted
        if proposed:
            result.proposed[key] = proposed
        result.rejections.extend(rejections)
    return result
