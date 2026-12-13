"""The memory gate: may the model's own knowledge fill fields the web evidence left empty?

Round two of the trial showed that evidence-only tagging is safe but thin: reviews rarely
mention dialogue or vocabulary, so most fields stay empty. The model's memory can fill
them, but only for a subject it demonstrably knows. Memory is what invented tags for books
the model had never seen.

So before memory is used, the model is asked, WITHOUT search, for checkable identity facts
and told that "I do not know this" is a valid answer. Those facts are compared, by code,
with the same facts from the grounded research note. The gate passes only when the model
did not decline and the facts agree. No third model call judges the comparison.

Residuals, stated plainly:

* Agreement on year and series shows the model knows OF the book. It does not prove the
  model remembers how the book is written. Memory tags therefore carry ``memory``
  provenance so they can be down-weighted or stripped without a re-scout.
* The free-text DETAIL line (protagonist or setting) is shown in the trial report but not
  compared by code.
* The gate fails closed: a missing year or series line on either side is a failure, which
  costs some coverage for books the model does know.
* Author and narrator gates rest on two shared titles, which a famous name satisfies easily.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from agentic_librarian.style_vocab.prompts import fields_block
from agentic_librarian.style_vocab.research import (
    AUTHOR_FACT_LINES,
    NARRATOR_FACT_LINES,
    WORK_FACT_LINES,
    IdentityFacts,
    ResearchNote,
    parse_identity_facts,
)
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

YEAR_TOLERANCE = 1
# Long series are numbered differently from list to list (Death on the Nile is Poirot 17 in
# one, 18 in another; the 2026-12 pilot failed the gate on exactly that).
POSITION_TOLERANCE = 1
MIN_SHARED_TITLES = 2

# Fields memory may never fill: they describe one recording or a performer's reliability,
# and only listener and critic reviews can speak to them.
MEMORY_EXCLUDED_FIELDS: dict[Entity, frozenset[str]] = {
    Entity.EDITION: frozenset({"production_quality"}),
    Entity.NARRATOR: frozenset({"consistency"}),
}

_KNOWN = re.compile(r"^\W*KNOWN\W*:\W*(true|false|yes|no)\b", re.IGNORECASE | re.MULTILINE)
_DETAIL = re.compile(r"^\W*DETAIL\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_SERIES_FILLER = frozenset({"the", "a", "an", "series", "saga", "trilogy", "duology", "books", "book", "novels"})


@dataclass(frozen=True)
class MemoryProbe:
    """The model's unsearched answer about a subject's identity.

    Attributes:
        text: The answer as written.
        known: The KNOWN line; None when it wrote none (treated as a decline).
        facts: Identity facts read from the answer's lines.
        detail: The free-text DETAIL line, for a human reader; not compared by code.
    """

    text: str
    known: bool | None = None
    facts: IdentityFacts = IdentityFacts()
    detail: str | None = None


@dataclass(frozen=True)
class GateVerdict:
    """Whether memory may be used for a subject, and why not when it may not."""

    passed: bool
    reason: str


def parse_memory_probe(text: str) -> MemoryProbe:
    """Read the KNOWN, DETAIL and identity lines out of a memory-probe answer."""
    text = text or ""
    known = _KNOWN.findall(text)
    detail = _DETAIL.findall(text)
    return MemoryProbe(
        text=text.strip(),
        known=(known[-1].lower() in {"true", "yes"}) if known else None,
        facts=parse_identity_facts(text),
        detail=(detail[-1].strip() or None) if detail else None,
    )


def _words(value: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]+", " ", value.casefold()).split()


def _series_key(name: str) -> frozenset[str]:
    return frozenset(w for w in _words(name) if w not in _SERIES_FILLER)


def _same_series(a: str, b: str) -> bool:
    ka, kb = _series_key(a), _series_key(b)
    return bool(ka) and bool(kb) and (ka <= kb or kb <= ka)


def _title_key(title: str) -> str:
    words = _words(title)
    return " ".join(words[1:] if words[:1] == ["the"] and len(words) > 1 else words)


def _work_gate(probe: IdentityFacts, research: IdentityFacts) -> GateVerdict:
    if research.year is None:
        return GateVerdict(False, "research gave no year to check against")
    if probe.year is None:
        return GateVerdict(False, "memory gave no year")
    if abs(probe.year - research.year) > YEAR_TOLERANCE:
        return GateVerdict(False, f"year differs (memory {probe.year}, research {research.year})")
    if not research.series_stated:
        return GateVerdict(False, "research gave no series line to check against")
    if not probe.series_stated:
        return GateVerdict(False, "memory gave no series line")
    if (probe.series is None) != (research.series is None):
        return GateVerdict(
            False, f"series differs (memory {probe.series or 'none'}, research {research.series or 'none'})"
        )
    if probe.series and research.series and not _same_series(probe.series, research.series):
        return GateVerdict(False, f"series differs (memory {probe.series}, research {research.series})")
    if (
        probe.position is not None
        and research.position is not None
        and abs(probe.position - research.position) > POSITION_TOLERANCE
    ):
        return GateVerdict(
            False, f"series position differs (memory {probe.position:g}, research {research.position:g})"
        )
    return GateVerdict(True, "year and series agree")


def _titles_gate(probe: IdentityFacts, research: IdentityFacts, note_text: str, check_years: bool) -> GateVerdict:
    research_years = {_title_key(title): year for title, year in research.titles}
    note_key = " ".join(_words(note_text))
    shared = 0
    for title, year in probe.titles:
        key = _title_key(title)
        if not key:
            continue
        if key in research_years:
            other = research_years[key]
            if check_years and year is not None and other is not None and abs(year - other) > YEAR_TOLERANCE:
                return GateVerdict(False, f"year differs for {title} (memory {year}, research {other})")
            shared += 1
        elif f" {key} " in f" {note_key} ":
            shared += 1
    if shared < MIN_SHARED_TITLES:
        return GateVerdict(False, f"only {shared} of memory's titles appear in the research (need {MIN_SHARED_TITLES})")
    return GateVerdict(True, f"{shared} titles agree with the research")


def _edition_gate(probe: IdentityFacts, known_narrators: Sequence[str]) -> GateVerdict:
    catalog = {" ".join(_words(name)) for name in known_narrators}
    named = {" ".join(_words(name)) for name in probe.narrators}
    if not catalog:
        return GateVerdict(False, "no narrator on record to check against")
    if not named & catalog:
        return GateVerdict(False, "memory named none of the recording's narrators")
    return GateVerdict(True, "memory named a narrator of this recording")


def memory_gate(
    entity: Entity,
    probe: MemoryProbe | None,
    note: ResearchNote | None,
    known_narrators: Sequence[str] = (),
) -> GateVerdict:
    """Decide, by comparing structured facts, whether memory may fill gaps for a subject.

    Args:
        entity: What the subject is.
        probe: The model's unsearched identity answer; None when the probe call failed.
        note: The grounded research note for the same subject.
        known_narrators: The catalog's narrators for an audiobook edition.

    Returns:
        The verdict. It fails when there is no trustworthy research to compare with, when
        the model declined, or when a compared fact disagrees or is missing.
    """
    if note is None or not note.enough_evidence:
        return GateVerdict(False, "no verified research to check memory against")
    if probe is None:
        return GateVerdict(False, "memory probe failed")
    if probe.known is not True:
        return GateVerdict(False, "model declined" if probe.known is False else "no KNOWN line")
    if entity is Entity.WORK:
        return _work_gate(probe.facts, note.facts)
    if entity is Entity.EDITION:
        return _edition_gate(probe.facts, known_narrators)
    return _titles_gate(probe.facts, note.facts, note.text, check_years=entity is Entity.AUTHOR)


# --- prompts ---

_PROBE_RULES = """Answer from your own knowledge only. Do not search, and do not guess.
If you do not know this {thing}, that is a valid and useful answer: write KNOWN: false and stop.

Answer with exactly these lines and nothing else:
KNOWN: true or false
{lines}"""


def _people(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "unknown"


def subject_line(
    entity: Entity,
    title: str | None = None,
    authors: Sequence[str] = (),
    name: str | None = None,
    narrators: Sequence[str] = (),
) -> str:
    """One line naming the subject, for the memory classification prompt."""
    if entity is Entity.WORK:
        return f'"{title}" by {_people(authors)}'
    if entity is Entity.EDITION:
        return f'the audiobook of "{title}" by {_people(authors)}, narrated by {_people(narrators)}'
    return name or ""


def build_work_probe_prompt(title: str, authors: Sequence[str]) -> str:
    """Unsearched identity question about a book. The series is deliberately not given."""
    lines = f"{WORK_FACT_LINES}\nDETAIL: the protagonist's name, or the main setting, in a few words"
    return f'What do you know about the book "{title}" by {_people(authors)}?\n\n' + _PROBE_RULES.format(
        thing="book", lines=lines
    )


def build_author_probe_prompt(name: str) -> str:
    """Unsearched identity question about an author."""
    return f"What do you know about the author {name}?\n\n" + _PROBE_RULES.format(
        thing="author", lines=AUTHOR_FACT_LINES
    )


def build_narrator_probe_prompt(name: str) -> str:
    """Unsearched identity question about an audiobook narrator."""
    return f"What do you know about the audiobook narrator {name}?\n\n" + _PROBE_RULES.format(
        thing="narrator", lines=NARRATOR_FACT_LINES
    )


def build_edition_probe_prompt(title: str, authors: Sequence[str]) -> str:
    """Unsearched identity question about an audiobook recording. The narrators are not given."""
    return f'What do you know about the audiobook recording of "{title}" by {_people(authors)}?\n\n' + (
        _PROBE_RULES.format(thing="recording", lines="NARRATORS: who narrates it, as Name; Name")
    )


_MEMORY_RULES = """Rules:
- Answer from what you actually remember of this {thing}. If you are not sure about a field, leave it empty: null for a "choose one" field, [] for a "choose up to N" field. An empty field is a correct answer; a guess is not.
- Do not infer from the genre, the title or what is typical.
- Answer with ONE raw JSON object and nothing else. No prose, no code fences.
- Use exactly the keys listed under Fields. Do not add keys. Do not nest objects.
- A "choose one" field takes one tag as a JSON string, copied exactly from its list.
- A "choose up to N" field takes a JSON list of tags copied exactly from its list. Do not invent new tags.
- Never write a name of any kind, parentheses, numbers, explanations, or hedges and comparisons."""

_MEMORY_THING = {
    Entity.WORK: "book",
    Entity.AUTHOR: "author's writing",
    Entity.NARRATOR: "narrator's performances",
    Entity.EDITION: "audiobook recording",
}


def memory_fields(
    entity: Entity,
    only: Sequence[str] | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> tuple[str, ...]:
    """Fields memory may be asked about: the entity's fields minus the reviews-only ones,
    narrowed to ``only`` when given (production asks only for fields evidence left empty)."""
    excluded = MEMORY_EXCLUDED_FIELDS.get(entity, frozenset())
    names = [f.name for f in vocabulary.fields_for(entity) if f.name not in excluded]
    return tuple(n for n in names if only is None or n in only)


def build_memory_classify_prompt(
    entity: Entity,
    subject: str,
    only: Sequence[str] | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> str:
    """Prompt that tags a subject from the model's memory, for the allowed fields only.

    Args:
        entity: What the subject is.
        subject: One line naming it, e.g. '"Title" by Author'.
        only: Restrict to these fields; None asks for every allowed field.
        vocabulary: Fields and approved tags to offer.
    """
    names = memory_fields(entity, only, vocabulary)
    return (
        f"Tag this {_MEMORY_THING[entity]} from your own knowledge of it: {subject}\n\n"
        f"{_MEMORY_RULES.format(thing=_MEMORY_THING[entity])}\n\n"
        f"Fields:\n\n{fields_block(entity, vocabulary, names)}\n"
    )
