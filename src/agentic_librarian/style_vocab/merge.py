"""Turn several classification runs, and optionally memory, into the tags that are stored.

Two merges happen in order.

1. Runs of ONE evidence note are merged by majority: a list tag is kept when at least
   ``MAJORITY_THRESHOLD`` of ``CLASSIFY_RUNS`` runs give it; a scale takes the median of the
   runs that answered, provided at least that many answered.
2. Memory, when its gate passed, fills ONLY fields the evidence left empty. Evidence always
   wins on a field it covers. Every stored tag carries its provenance, ``evidence`` or
   ``memory``, so memory tags can be down-weighted or stripped later without a re-scout.

The one exception is the grammatical person in ``perspective`` (First-, Second-,
Third-Person). It is a fact about the text, not an impression; reviews often fail to
mention it, and a book can be written in more than one person. So memory may add a person
the evidence did not name, even though evidence covers the field: both are stored, each
with its own provenance, and both are read. Nothing is hidden as "disputed". The same
goes for tense: where evidence names no tense, memory may add it. ``person_differences``
records the works where the two sources named different persons, for reports only.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from agentic_librarian.style_vocab.derive import lower_median
from agentic_librarian.style_vocab.memory import MEMORY_EXCLUDED_FIELDS
from agentic_librarian.style_vocab.validation import ValidationResult
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, StyleField, Vocabulary

CLASSIFY_RUNS = 3
MAJORITY_THRESHOLD = 2
# An entity with fewer fields than this backed by web evidence is "thin" and due a re-scout.
THIN_EVIDENCE_FIELDS = 5

EVIDENCE = "evidence"
MEMORY = "memory"

PERSPECTIVE = "perspective"
PERSON_TAGS = frozenset({"First-Person", "Second-Person", "Third-Person Limited", "Third-Person Omniscient"})
GRAMMATICAL_PERSON = {
    "First-Person": 1,
    "Second-Person": 2,
    "Third-Person Limited": 3,
    "Third-Person Omniscient": 3,
}
TENSE_TAGS = frozenset({"Present Tense"})


@dataclass(frozen=True)
class StoredTag:
    """One tag as it would be written to a link table.

    Attributes:
        name: The tag.
        provenance: ``evidence`` (from the web research note) or ``memory``.
        proposed: A new tag awaiting the discriminator; never read by consumers.
    """

    name: str
    provenance: str
    proposed: bool = False


def thin_threshold(field_count: int) -> int:
    """How many evidence-backed fields an entity with ``field_count`` fields needs to not be thin.

    ``THIN_EVIDENCE_FIELDS``, capped at the number of fields the entity has: an audiobook
    edition has two fields and could never reach five.
    """
    return min(THIN_EVIDENCE_FIELDS, max(1, field_count))


@dataclass
class MergedStyle:
    """The stored result for one entity.

    Attributes:
        tags: Field name to stored tags, for every field of the entity.
        person_differences: Where evidence and memory named different grammatical persons.
            Both sides are stored and read; this list exists so a report can show them.
    """

    tags: dict[str, list[StoredTag]] = field(default_factory=dict)
    person_differences: list[dict] = field(default_factory=list)

    def readable(self) -> dict[str, list[str]]:
        """What consumers read: approved tags per field, of either provenance."""
        return {name: [t.name for t in tags if not t.proposed] for name, tags in self.tags.items()}

    def field_source(self, name: str) -> str | None:
        """``evidence`` if an approved evidence tag backs the field, else ``memory``, else None."""
        provenances = {t.provenance for t in self.tags.get(name, []) if not t.proposed}
        if EVIDENCE in provenances:
            return EVIDENCE
        return MEMORY if MEMORY in provenances else None

    def coverage(self) -> dict[str, int]:
        """How many fields are backed by evidence, filled by memory only, or empty."""
        sources = [self.field_source(name) for name in self.tags]
        return {
            "fields": len(sources),
            EVIDENCE: sources.count(EVIDENCE),
            MEMORY: sources.count(MEMORY),
            "empty": sources.count(None),
        }

    @property
    def thin(self) -> bool:
        """Too little web evidence: due a re-scout once more reviews exist."""
        return self.coverage()[EVIDENCE] < thin_threshold(len(self.tags))

    def to_dict(self) -> dict:
        return {
            "tags": {
                name: [{"name": t.name, "provenance": t.provenance, "proposed": t.proposed} for t in tags]
                for name, tags in self.tags.items()
            },
            "person_differences": self.person_differences,
            "coverage": self.coverage(),
            "thin": self.thin,
        }


def _majority_list(style_field: StyleField, runs: Sequence[Sequence[str]], threshold: int) -> list[str]:
    counts: Counter[str] = Counter()
    for tags in runs:
        for tag in dict.fromkeys(tags):
            counts[tag] += 1
    kept = [tag for tag in counts if counts[tag] >= threshold]
    order = {name: i for i, name in enumerate(style_field.approved_names)}
    # Most-agreed first; ties in vocabulary order, with new tags after known ones.
    kept.sort(key=lambda tag: (-counts[tag], order.get(tag, len(order))))
    return kept[: style_field.max_tags]


def _median_scale(style_field: StyleField, runs: Sequence[Sequence[str]], threshold: int) -> list[str]:
    positions = [pos for tags in runs for pos in [style_field.position(tags[0]) if tags else None] if pos is not None]
    if len(positions) < threshold:
        return []
    return [style_field.approved_names[lower_median(positions)]]


def merge_runs(
    validations: Sequence[ValidationResult],
    entity: Entity,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    threshold: int = MAJORITY_THRESHOLD,
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Merge classification runs of one evidence note.

    Args:
        validations: The validated runs (parsed ones only).
        entity: What was classified.
        vocabulary: Fields and scales.
        threshold: How many runs must agree.

    Returns:
        ``(accepted, proposed)``. A list field keeps tags at least ``threshold`` runs gave,
        most-agreed first, capped at the field maximum (accepted tags take the places
        before proposals). A scale takes the lower median of the runs that answered, and
        is empty when fewer than ``threshold`` answered.
    """
    accepted: dict[str, list[str]] = {}
    proposed: dict[str, list[str]] = {}
    for style_field in vocabulary.fields_for(entity):
        name = style_field.name
        accepted_runs = [v.accepted.get(name, []) for v in validations]
        if style_field.is_scale:
            accepted[name] = _median_scale(style_field, accepted_runs, threshold)
            continue
        accepted[name] = _majority_list(style_field, accepted_runs, threshold)
        room = style_field.max_tags - len(accepted[name])
        new = _majority_list(style_field, [v.proposed.get(name, []) for v in validations], threshold)[: max(0, room)]
        if new:
            proposed[name] = new
    return accepted, proposed


def _fill_perspective(evidence: Sequence[str], memory: Sequence[str], room: int) -> tuple[list[StoredTag], dict | None]:
    """Perspective when both sources answered: memory adds a person or a tense the evidence lacks.

    A book can be told in more than one person, so a person memory names and the evidence
    does not is added beside the evidence's, never instead of it. ``room`` is how many tags
    memory may add.
    """
    tags = [StoredTag(t, EVIDENCE) for t in evidence]
    ev_person = [t for t in evidence if t in PERSON_TAGS]
    mem_person = [t for t in memory if t in PERSON_TAGS]
    # By grammatical person: limited and omniscient are both third person, and memory adding
    # the other mode beside the evidence's contradicts it (Origin, in the 2026-12 pilot).
    ev_grammatical = {GRAMMATICAL_PERSON[t] for t in ev_person}
    additions = [t for t in mem_person if GRAMMATICAL_PERSON[t] not in ev_grammatical]
    if not any(t in TENSE_TAGS for t in evidence):
        additions = [*additions, *[t for t in memory if t in TENSE_TAGS]]
    tags.extend(StoredTag(t, MEMORY) for t in additions[: max(0, room)])
    if ev_person and mem_person and set(ev_person) != set(mem_person):
        return tags, {"field": PERSPECTIVE, "evidence": ev_person, "memory": mem_person}
    return tags, None


def combine(
    evidence_accepted: Mapping[str, Sequence[str]],
    evidence_proposed: Mapping[str, Sequence[str]],
    memory_accepted: Mapping[str, Sequence[str]] | None,
    entity: Entity,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> MergedStyle:
    """Combine merged evidence tags with memory tags into what is stored.

    Args:
        evidence_accepted: Approved tags from the evidence note (after ``merge_runs``).
        evidence_proposed: New tags from the evidence note.
        memory_accepted: Approved tags from memory, or None when the memory gate failed.
            New tags from memory are never stored: a proposal must rest on evidence.
        entity: What was scouted.
        vocabulary: Fields and scales.

    Returns:
        Every field's stored tags with provenance, and any person differences.
    """
    merged = MergedStyle()
    excluded = MEMORY_EXCLUDED_FIELDS.get(entity, frozenset())
    for style_field in vocabulary.fields_for(entity):
        name = style_field.name
        evidence = list(evidence_accepted.get(name, []))
        new = list(evidence_proposed.get(name, []))
        memory = [] if memory_accepted is None or name in excluded else list(memory_accepted.get(name, []))
        memory = [t for t in memory if t in style_field.approved_names][: style_field.max_tags]
        if not evidence:
            # A proposal is not readable yet, so it does not count as covering the field.
            merged.tags[name] = [
                *[StoredTag(t, MEMORY) for t in memory],
                *[StoredTag(t, EVIDENCE, proposed=True) for t in new[: max(0, style_field.max_tags - len(memory))]],
            ]
        elif name == PERSPECTIVE and evidence and memory:
            # A proposal is invisible, so it must not take the place of a person memory can add:
            # memory fills the room first and proposals take what is left.
            tags, difference = _fill_perspective(evidence, memory, style_field.max_tags - len(evidence))
            room = max(0, style_field.max_tags - len(tags))
            merged.tags[name] = [*tags, *[StoredTag(t, EVIDENCE, proposed=True) for t in new[:room]]]
            if difference:
                merged.person_differences.append(difference)
        else:
            merged.tags[name] = [
                *[StoredTag(t, EVIDENCE) for t in evidence],
                *[StoredTag(t, EVIDENCE, proposed=True) for t in new],
            ]
    return merged


def disagreements(
    evidence_accepted: Mapping[str, Sequence[str]],
    memory_accepted: Mapping[str, Sequence[str]],
    entity: Entity,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> list[dict]:
    """Fields both sources answered, with whether they agree. Trial measurement only:
    production does not ask memory about a field the evidence covers.

    Returns:
        One row per field both answered: both tag lists, ``same`` (identical sets), and
        ``steps`` apart for a scale.
    """
    rows = []
    excluded = MEMORY_EXCLUDED_FIELDS.get(entity, frozenset())
    for style_field in vocabulary.fields_for(entity):
        ev = list(evidence_accepted.get(style_field.name, []))
        mem = list(memory_accepted.get(style_field.name, []))
        if not ev or not mem or style_field.name in excluded:
            continue
        row = {"field": style_field.name, "evidence": ev, "memory": mem, "same": set(ev) == set(mem)}
        if style_field.is_scale:
            pe, pm = style_field.position(ev[0]), style_field.position(mem[0])
            row["steps"] = abs(pe - pm) if pe is not None and pm is not None else None
        rows.append(row)
    return rows
