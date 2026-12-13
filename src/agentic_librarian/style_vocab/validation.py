"""Validate a style scout's raw JSON against the vocabulary. Pure functions, no I/O.

Two different things can be wrong with a value, and they are treated differently.

* FORM (case, hyphen versus space, doubled spaces, "3rd" for "Third") is normalised: the
  value is compared case-, hyphen- and space-insensitively and the vocabulary's canonical
  spelling is stored. Form carries no content, so fixing it invents nothing.
* CONTENT (a name, a parenthesis, a qualifier or comparison, extra words, a placeholder)
  is rejected whole. Nothing here trims, splits or nearest-matches a value: repairing
  content is how one book's detail ended up on other books (GH #82).

Name detection is a heuristic, and the residual is deliberate: a name the catalog does not
hold (a character, say) that is otherwise well-formed passes as a PROPOSED tag. That is
safe only because proposed tags are invisible to every consumer until they are accepted.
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
    # A new value for a closed list field (``StyleField.closed``): no proposals, like a scale.
    CLOSED_FIELD = "closed_field"
    REJECTED_TAG = "rejected_tag"
    CARDINALITY = "cardinality"


MAX_WORDS = 3

# Form, not content: the validator normalises these and never rejects for them. They stay
# in ``shape_violations`` because the seed itself must be stored in canonical form.
_FORM_RULES = frozenset({Rule.WHITESPACE, Rule.TITLE_CASE})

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

# Ordinals and small numbers a model writes in place of the words a tag uses.
_NUMBER_WORDS: dict[str, str] = {
    "1st": "first",
    "2nd": "second",
    "3rd": "third",
    "4th": "fourth",
    "1": "one",
    "2": "two",
    "3": "three",
    "4": "four",
}

_MINOR_WORDS: frozenset[str] = frozenset({"of", "by", "and", "in", "the", "to", "for", "a"})
# "AI" is for the seeded performance_type tag AI Narration (migration d0e1f2a3b4c5).
_ACRONYMS: frozenset[str] = frozenset({"POV", "POVs", "AI"})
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
        normalised: (field, value as written, canonical tag) for each value whose form
            was corrected. Kept for the report; a normalised value is not a rejection.
        provenance: Where the answer came from: ``evidence`` (a web research note) or
            ``memory``. Every tag in the result shares it, and it is stored with each tag.
    """

    accepted: dict[str, list[str]] = field(default_factory=dict)
    proposed: dict[str, list[str]] = field(default_factory=dict)
    rejections: list[Rejection] = field(default_factory=list)
    normalised: list[tuple[str, str, str]] = field(default_factory=list)
    provenance: str | None = None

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
            "normalised": [list(n) for n in self.normalised],
            "provenance": self.provenance,
        }


def _letters(text: str) -> str:
    return "".join(ch for ch in text if ch.isalpha())


def _is_title_case_part(part: str, *, first: bool) -> bool:
    if part in _ACRONYMS:
        return True
    if not first and part in _MINOR_WORDS:
        return True
    return part[:1].isupper() and (len(part) == 1 or part[1:].islower())


def match_key(value: str) -> str:
    """Form-insensitive comparison key: lower case, hyphens as spaces, single spaces, and
    "3rd" spelled "third". Two values with one key differ only in form."""
    words = value.lower().replace("-", " ").split()
    return " ".join(_NUMBER_WORDS.get(word, word) for word in words)


def _canonical_part(part: str, *, first: bool) -> str:
    lowered = part.lower()
    acronym = next((a for a in _ACRONYMS if a.lower() == lowered), None)
    if acronym:
        return acronym
    if not first and lowered in _MINOR_WORDS:
        return lowered
    return lowered.capitalize()


def canonical_form(value: str) -> str:
    """Rewrite a NEW tag's form only: single spaces and Title Case.

    Hyphens, digits and every other character are kept, so content problems stay visible
    to ``shape_violations``. Numbers are spelled out only when the result is a known tag
    (``match_key``), never to make a new one.
    """
    words = []
    for index, word in enumerate(value.split()):
        parts = word.split("-")
        words.append("-".join(_canonical_part(p, first=(index == 0 and i == 0)) for i, p in enumerate(parts)))
    return " ".join(words)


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
) -> tuple[list[str], list[str], list[Rejection], list[tuple[str, str, str]]]:
    name = style_field.name
    items, type_error = _as_items(raw_value)
    if items is None:
        return [], [], [Rejection(name, raw_value, type_error, (type_error,))], []

    accepted: list[str] = []
    proposed: list[str] = []
    rejections: list[Rejection] = []
    normalised: list[tuple[str, str, str]] = []
    approved = set(style_field.approved_names)
    rows_by_key = {match_key(tag.name): tag for tag in style_field.tags}

    for item in _dedupe(items):
        row = rows_by_key.get(match_key(item))
        if row is not None:
            if row.name != item:
                normalised.append((name, item, row.name))
            if row.status is TagStatus.APPROVED:
                accepted.append(row.name)
            elif row.status is TagStatus.REJECTED and row.alias_to in approved:
                accepted.append(row.alias_to)
            elif row.status is TagStatus.PROPOSED and style_field.accepts_proposals:
                proposed.append(row.name)
            elif row.status is TagStatus.PROPOSED and style_field.closed:
                rejections.append(Rejection(name, item, Rule.CLOSED_FIELD, (Rule.CLOSED_FIELD,)))
            else:
                rejections.append(Rejection(name, item, Rule.REJECTED_TAG, (Rule.REJECTED_TAG,)))
            continue
        # Not a known tag in any spelling. Placeholders are judged as written; everything
        # else is judged in canonical form, so form alone can never be the reason to reject.
        candidate = item if item.strip().lower() in PLACEHOLDER_VALUES else canonical_form(item)
        broken = tuple(r for r in _value_violations(candidate, known, vocabulary_words) if r not in _FORM_RULES)
        if broken:
            rejections.append(Rejection(name, item, broken[0], broken))
        elif style_field.is_scale:
            rejections.append(Rejection(name, item, Rule.NOT_IN_SCALE, (Rule.NOT_IN_SCALE,)))
        elif style_field.closed:
            rejections.append(Rejection(name, item, Rule.CLOSED_FIELD, (Rule.CLOSED_FIELD,)))
        else:
            if candidate != item:
                normalised.append((name, item, candidate))
            proposed.append(candidate)

    accepted = _dedupe(accepted)
    proposed = _dedupe(proposed)
    if len(accepted) + len(proposed) > style_field.max_tags:
        # Over the limit the scout has not chosen, and choosing for it would be a repair.
        rejections.append(Rejection(name, raw_value, Rule.CARDINALITY, (Rule.CARDINALITY,)))
        return [], [], rejections, []
    return accepted, proposed, rejections, normalised


def validate_scout_output(
    raw: Any,
    entity: Entity,
    known: KnownNames | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    provenance: str | None = None,
) -> ValidationResult:
    """Validate one scout response.

    Args:
        raw: The parsed JSON the scout returned (any type; None for an unparseable response).
        entity: What was scouted.
        known: Title, series, author and narrator names tied to the entity.
        vocabulary: Fields and tags to validate against.
        provenance: ``evidence`` or ``memory``; recorded on the result.

    Returns:
        Accepted tags per field, proposed new tags per field, and every rejection with its rule.
    """
    known = known or KnownNames()
    fields = vocabulary.fields_for(entity)
    result = ValidationResult(accepted={f.name: [] for f in fields}, provenance=provenance)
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
        accepted, proposed, rejections, normalised = _validate_field(style_field, raw_value, known, vocabulary_words)
        result.accepted[key] = accepted
        if proposed:
            result.proposed[key] = proposed
        result.rejections.extend(rejections)
        result.normalised.extend(normalised)
    return result
