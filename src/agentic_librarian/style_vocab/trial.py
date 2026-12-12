"""Sample trial of the two-step style scout: research, classify, validate, measure, report.

Operator tool behind ``scripts/style_trial.py``. For each sampled item it runs ONE grounded
research call, checks that the web search really fired, and then classifies that one
evidence note several times without search. It reads a JSON file and writes a Markdown and
a JSON report. It opens no database session: usage metering is redirected into the report
for the length of the run (see ``capture_usage``), because the metering hook would
otherwise try to write a ``usage`` row.

The report maths are pure functions so they can be tested with a scripted fake scout.
"""

from __future__ import annotations

import argparse
import contextlib
import itertools
import json
import os
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from agentic_librarian.style_vocab import derive, memory, merge, radar, research
from agentic_librarian.style_vocab import prompts as style_prompts
from agentic_librarian.style_vocab.memory import GateVerdict, MemoryProbe
from agentic_librarian.style_vocab.merge import MergedStyle
from agentic_librarian.style_vocab.research import ResearchNote
from agentic_librarian.style_vocab.validation import KnownNames, ValidationResult, validate_scout_output
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

# One tag on more than this share of a field's answers means the field barely discriminates.
SPREAD_WARNING_SHARE = 0.6
CONSENSUS_EXAMPLES = 3


class VocabScout(Protocol):
    """The EvidenceStyleScout methods the trial calls."""

    def research_work_style(self, title: str, authors: list[str], series: str | None = None) -> ResearchNote: ...

    def research_author_style(self, name: str) -> ResearchNote: ...

    def research_narrator_style(self, name: str) -> ResearchNote: ...

    def research_edition_style(self, title: str, authors: list[str], narrators: list[str]) -> ResearchNote: ...

    def classify_style_evidence(self, entity: Entity, note: ResearchNote) -> dict | None: ...

    def probe_style_memory(
        self, entity: Entity, title: str | None = None, authors: Sequence[str] = (), name: str | None = None
    ) -> MemoryProbe: ...

    def classify_style_from_memory(
        self, entity: Entity, subject: str, only: Sequence[str] | None = None
    ) -> dict | None: ...


@dataclass(frozen=True)
class TrialItem:
    """One thing to scout.

    Attributes:
        entity: What kind of thing it is.
        key: Display name, unique within the entity.
        title: Work title (work and edition items).
        name: Author or narrator name (author and narrator items).
        authors: Author names (work and edition items).
        series: Series name, if any.
        narrators: Narrator names (work and edition items).
        genre: Genre bucket from the sampling query, if given.
        current_styles: Today's stored free text per field, for the side-by-side.
    """

    entity: Entity
    key: str
    title: str | None = None
    name: str | None = None
    authors: tuple[str, ...] = ()
    series: str | None = None
    narrators: tuple[str, ...] = ()
    genre: str | None = None
    current_styles: dict[str, str] = field(default_factory=dict)

    @property
    def known_names(self) -> KnownNames:
        authors = self.authors or ((self.name,) if self.entity is Entity.AUTHOR and self.name else ())
        narrators = self.narrators or ((self.name,) if self.entity is Entity.NARRATOR and self.name else ())
        return KnownNames(title=self.title, series=self.series, authors=authors, narrators=narrators)

    def research_prompt(self) -> str:
        """The research prompt this item is scouted with."""
        if self.entity is Entity.WORK:
            return research.build_work_research_prompt(self.title or "", list(self.authors), self.series)
        if self.entity is Entity.EDITION:
            return research.build_edition_research_prompt(self.title or "", list(self.authors), list(self.narrators))
        if self.entity is Entity.AUTHOR:
            return research.build_author_research_prompt(self.name or "")
        return research.build_narrator_research_prompt(self.name or "")

    def probe_prompt(self) -> str:
        """The unsearched identity question this item's memory gate asks."""
        if self.entity is Entity.WORK:
            return memory.build_work_probe_prompt(self.title or "", self.authors)
        if self.entity is Entity.EDITION:
            return memory.build_edition_probe_prompt(self.title or "", self.authors)
        if self.entity is Entity.AUTHOR:
            return memory.build_author_probe_prompt(self.name or "")
        return memory.build_narrator_probe_prompt(self.name or "")


@dataclass
class CallRecord:
    """One classification call and what the validator made of it."""

    entity: Entity
    key: str
    run: int
    raw: Any
    validation: ValidationResult
    error: str | None = None
    seconds: float = 0.0

    @property
    def parsed(self) -> bool:
        """The model returned a JSON object."""
        return self.error is None and isinstance(self.raw, dict)

    @property
    def schema_valid(self) -> bool:
        """A JSON object with nothing rejected."""
        return self.parsed and self.validation.is_clean


@dataclass
class ItemResult:
    """Everything the trial did for one item.

    Attributes:
        item: The item.
        note: The research note; None when the research call itself failed.
        research_error: Why the research call failed, if it did.
        runs: Classification runs of ``note``. Empty when the note lacked evidence.
        repeat_note: A second, independent research note (repeat-research subset only).
        repeat_error: Why the second research call failed, if it was asked for and failed.
        repeat_run: One classification of ``repeat_note``.
        probe: The model's unsearched identity answer; None when not asked or it failed.
        probe_error: Why the probe call failed, if it did.
        gate: Whether memory may fill gaps for this item, and why not.
        memory_run: Classification from memory, for every allowed field (trial mode), when
            the gate passed.
        merged: What would be stored: majority-merged evidence tags plus memory fills,
            each with provenance. None when there was not enough evidence.
    """

    item: TrialItem
    note: ResearchNote | None = None
    research_error: str | None = None
    runs: list[CallRecord] = field(default_factory=list)
    repeat_note: ResearchNote | None = None
    repeat_error: str | None = None
    repeat_run: CallRecord | None = None
    probe: MemoryProbe | None = None
    probe_error: str | None = None
    gate: GateVerdict | None = None
    memory_run: CallRecord | None = None
    merged: MergedStyle | None = None

    @property
    def enough_evidence(self) -> bool:
        return self.note is not None and self.note.enough_evidence

    @property
    def shortfall(self) -> str | None:
        """Why nothing was classified, or None when classification ran."""
        if self.note is None:
            return "research call failed"
        return self.note.shortfall


# --- input ---


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    return tuple(str(v) for v in (value or []) if str(v).strip())


def load_items(data: dict[str, Any], limit: int | None = None) -> list[TrialItem]:
    """Turn the input file into trial items.

    Each work becomes a WORK item; a work that lists narrators also becomes an EDITION item
    for its audiobook recording. ``limit`` caps works, authors and narrators separately.
    Works added to the file by hand need only a title and authors. Keys other than
    ``works``, ``authors`` and ``narrators`` are ignored.

    Raises:
        ValueError: The file is not the documented shape.
    """
    if not isinstance(data, dict) or not all(
        isinstance(data.get(k, []), list) for k in ("works", "authors", "narrators")
    ):
        raise ValueError('input must be a JSON object with list values under "works", "authors" and "narrators"')
    items: list[TrialItem] = []
    works = data.get("works", [])[:limit]
    for work in works:
        if not isinstance(work, dict) or not str(work.get("title") or "").strip():
            raise ValueError(f"every work needs a title: {work!r}")
    # Results are keyed by title, and the catalog does hold different books with one title.
    title_counts = Counter(work["title"] for work in works)
    seen: set[str] = set()
    for work in works:
        key = work["title"]
        if title_counts[key] > 1:
            key = f"{key} [{', '.join(_strings(work.get('authors'))) or 'unknown author'}]"
        if key in seen:
            raise ValueError(f"two works share the title and authors {key!r}; remove one from the input")
        seen.add(key)
        common = {
            "title": work["title"],
            "authors": _strings(work.get("authors")),
            "series": work.get("series") or None,
            "narrators": _strings(work.get("narrators")),
            "genre": work.get("genre") or None,
        }
        items.append(TrialItem(Entity.WORK, key, current_styles=dict(work.get("current_styles") or {}), **common))
        if common["narrators"]:
            items.append(TrialItem(Entity.EDITION, f"{key} (audiobook)", **common))
    for entity, section in ((Entity.AUTHOR, "authors"), (Entity.NARRATOR, "narrators")):
        for person in data.get(section, [])[:limit]:
            if not isinstance(person, dict) or not str(person.get("name") or "").strip():
                raise ValueError(f"every entry under {section!r} needs a name: {person!r}")
            items.append(
                TrialItem(
                    entity, person["name"], name=person["name"], current_styles=dict(person.get("current_styles") or {})
                )
            )
    return items


# --- usage ---

_phase = threading.local()


@contextlib.contextmanager
def _in_phase(name: str) -> Iterator[None]:
    previous = getattr(_phase, "name", "other")
    _phase.name = name
    try:
        yield
    finally:
        _phase.name = previous


class UsageTotals:
    """Thread-safe tally of metered calls, split by trial phase (research, classify, embedding)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, str, str], dict[str, int]] = {}

    def record(self, vendor: str, model: str, input_tokens: int, output_tokens: int, *_: Any, **__: Any) -> None:
        phase = getattr(_phase, "name", "other")
        with self._lock:
            row = self._rows.setdefault((phase, vendor, model), {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            row["calls"] += 1
            row["input_tokens"] += int(input_tokens or 0)
            row["output_tokens"] += int(output_tokens or 0)

    def to_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"phase": p, "vendor": v, "model": m, **row} for (p, v, m), row in sorted(self._rows.items())]


@contextlib.contextmanager
def capture_usage() -> Iterator[UsageTotals]:
    """Redirect usage metering into a tally for the duration of a trial run.

    The scouts report token counts through ``record_llm_call``, which writes a ``usage`` row
    for the signed-in user. The trial has no user and must not touch a database, so both
    call sites are pointed at an in-memory tally and restored afterwards.
    """
    from agentic_librarian.scouts import grounded_llm
    from agentic_librarian.scouts import utils as scout_utils

    totals = UsageTotals()
    saved = (grounded_llm.record_llm_call, scout_utils.record_llm_call)
    grounded_llm.record_llm_call = totals.record
    scout_utils.record_llm_call = totals.record
    try:
        yield totals
    finally:
        grounded_llm.record_llm_call, scout_utils.record_llm_call = saved


# --- running ---


def _research_once(scout: VocabScout, item: TrialItem) -> ResearchNote:
    if item.entity is Entity.WORK:
        return scout.research_work_style(item.title or "", list(item.authors), item.series)
    if item.entity is Entity.EDITION:
        return scout.research_edition_style(item.title or "", list(item.authors), list(item.narrators))
    if item.entity is Entity.AUTHOR:
        return scout.research_author_style(item.name or "")
    return scout.research_narrator_style(item.name or "")


def _classify(scout: VocabScout, item: TrialItem, note: ResearchNote, run: int, vocabulary: Vocabulary) -> CallRecord:
    started = time.monotonic()
    raw: Any = None
    error: str | None = None
    try:
        with _in_phase("classify"):
            raw = scout.classify_style_evidence(item.entity, note)
    except Exception as exc:  # noqa: BLE001 — one failed call must not lose the other results
        error = f"{type(exc).__name__}: {exc}"
    validation = validate_scout_output(raw, item.entity, item.known_names, vocabulary, merge.EVIDENCE)
    return CallRecord(item.entity, item.key, run, raw, validation, error, time.monotonic() - started)


def _classify_memory(scout: VocabScout, item: TrialItem, vocabulary: Vocabulary) -> CallRecord:
    started = time.monotonic()
    raw: Any = None
    error: str | None = None
    subject = memory.subject_line(item.entity, item.title, item.authors, item.name, item.narrators)
    try:
        with _in_phase("memory"):
            # Trial mode asks memory about every allowed field, so that evidence and memory
            # can be compared where both answered. Production asks only for the empty ones.
            raw = scout.classify_style_from_memory(item.entity, subject, None)
    except Exception as exc:  # noqa: BLE001 — one failed call must not lose the other results
        error = f"{type(exc).__name__}: {exc}"
    validation = validate_scout_output(raw, item.entity, item.known_names, vocabulary, merge.MEMORY)
    return CallRecord(item.entity, item.key, 1, raw, validation, error, time.monotonic() - started)


def _memory_step(scout: VocabScout, item: TrialItem, result: ItemResult, vocabulary: Vocabulary) -> None:
    """Probe memory, gate it against the research, and classify from memory if it passed."""
    try:
        with _in_phase("probe"):
            result.probe = scout.probe_style_memory(item.entity, item.title, item.authors, item.name)
    except Exception as exc:  # noqa: BLE001 — a failed probe closes the gate, nothing more
        result.probe_error = f"{type(exc).__name__}: {exc}"
    result.gate = memory.memory_gate(item.entity, result.probe, result.note, item.narrators)
    if result.gate.passed:
        result.memory_run = _classify_memory(scout, item, vocabulary)


def _research(scout: VocabScout, item: TrialItem) -> tuple[ResearchNote | None, str | None]:
    try:
        with _in_phase("research"):
            return _research_once(scout, item), None
    except Exception as exc:  # noqa: BLE001 — one failed call must not lose the other results
        return None, f"{type(exc).__name__}: {exc}"


def _run_item(scout: VocabScout, item: TrialItem, runs: int, repeat: bool, vocabulary: Vocabulary) -> ItemResult:
    note, error = _research(scout, item)
    result = ItemResult(item, note, error)
    # No evidence, no tags: classifying an unverified note is how memory-guesses got stored.
    if result.enough_evidence:
        result.runs = [_classify(scout, item, note, run, vocabulary) for run in range(1, runs + 1)]
        _memory_step(scout, item, result, vocabulary)
        accepted, proposed = merge.merge_runs([r.validation for r in result.runs if r.parsed], item.entity, vocabulary)
        from_memory = result.memory_run.validation.accepted if result.memory_run and result.memory_run.parsed else None
        result.merged = merge.combine(accepted, proposed, from_memory, item.entity, vocabulary)
    else:
        # Memory is checked against the research; with no verified research there is
        # nothing to check it against, so it is not even asked.
        result.gate = memory.memory_gate(item.entity, None, note, item.narrators)
    if repeat:
        result.repeat_note, result.repeat_error = _research(scout, item)
        if result.repeat_note is not None and result.repeat_note.enough_evidence:
            result.repeat_run = _classify(scout, item, result.repeat_note, 1, vocabulary)
    return result


def run_trial(
    items: Sequence[TrialItem],
    scout: VocabScout,
    runs: int = merge.CLASSIFY_RUNS,
    repeat_research: int = 0,
    workers: int = 4,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> list[ItemResult]:
    """Research every item once and classify its note ``runs`` times.

    The first ``repeat_research`` WORK items are researched a second time and that second
    note classified once, to measure how much the research step itself varies.
    """
    work_keys = [item.key for item in items if item.entity is Entity.WORK]
    repeat_keys = set(work_keys[: max(0, repeat_research)])

    def job(item: TrialItem) -> ItemResult:
        repeat = item.entity is Entity.WORK and item.key in repeat_keys
        return _run_item(scout, item, runs, repeat, vocabulary)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(job, items))


def classification_records(results: Sequence[ItemResult]) -> list[CallRecord]:
    """Every classification run of the first research note, in (item, run) order."""
    return [record for result in results for record in result.runs]


# --- report maths ---


def _field_key(entity: Entity, field_name: str) -> str:
    return f"{entity.value}:{field_name}"


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def _mean(values: Sequence[float]) -> float | None:
    return sum(values) / len(values) if values else None


def evidence_summary(results: Sequence[ItemResult]) -> dict[str, dict[str, Any]]:
    """Per entity and overall: did search fire, was the subject verified, was there evidence.

    ``search_unknown`` counts notes from a provider that cannot report its searches.
    ``not_enough_evidence`` items were not classified; ``reasons`` says why.
    """
    groups: dict[str, list[ItemResult]] = defaultdict(list)
    for result in results:
        groups[result.item.entity.value].append(result)
        groups["all"].append(result)
    out: dict[str, dict[str, Any]] = {}
    for name, group in groups.items():
        notes = [r.note for r in group if r.note is not None]
        enough = sum(r.enough_evidence for r in group)
        out[name] = {
            "items": len(group),
            "research_errors": sum(r.note is None for r in group),
            "search_fired": sum(n.search_fired is True for n in notes),
            "search_not_fired": sum(n.search_fired is False for n in notes),
            "search_unknown": sum(n.search_fired is None for n in notes),
            "verified": sum(n.verified is True for n in notes),
            "enough_evidence": enough,
            "not_enough_evidence": len(group) - enough,
            "reasons": dict(Counter(r.shortfall for r in group if r.shortfall).most_common()),
            "mean_sources": _mean([n.source_count for n in notes]),
            "mean_queries": _mean([len(n.search_queries) for n in notes if n.search_queries is not None]),
        }
    return out


def call_rates(records: Sequence[CallRecord]) -> dict[str, dict[str, Any]]:
    """Per entity and overall: classification calls, errors, parsed, schema-valid, and rates.

    ``schema_valid_rate`` is over ALL classification calls, so an unparseable answer counts
    against it. Items with no evidence were never classified and are not in these numbers.
    """
    out: dict[str, dict[str, Any]] = {}
    groups: dict[str, list[CallRecord]] = defaultdict(list)
    for record in records:
        groups[record.entity.value].append(record)
        groups["all"].append(record)
    for name, group in groups.items():
        parsed = sum(r.parsed for r in group)
        valid = sum(r.schema_valid for r in group)
        out[name] = {
            "calls": len(group),
            "errors": sum(r.error is not None for r in group),
            "parsed": parsed,
            "schema_valid": valid,
            "parse_rate": _rate(parsed, len(group)),
            "schema_valid_rate": _rate(valid, len(group)),
            "normalised_values": sum(len(r.validation.normalised) for r in group),
        }
    return out


def rejection_counts(records: Sequence[CallRecord]) -> dict[str, dict[str, int]]:
    """Rejections counted by first-broken rule, and by ``entity:field`` then rule."""
    by_rule: Counter[str] = Counter()
    by_field: dict[str, Counter[str]] = defaultdict(Counter)
    for record in records:
        for rejection in record.validation.rejections:
            by_rule[rejection.rule.value] += 1
            by_field[_field_key(record.entity, rejection.field or "(whole response)")][rejection.rule.value] += 1
    return {
        "by_rule": dict(by_rule.most_common()),
        "by_field": {key: dict(counter.most_common()) for key, counter in sorted(by_field.items())},
    }


def empty_field_rates(records: Sequence[CallRecord], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Share of parsed answers that left each field with no accepted and no proposed tag.

    Under the evidence-only rule an empty field is often correct: the note said nothing.
    """
    out: dict[str, Any] = {}
    for entity in Entity:
        parsed = [r for r in records if r.entity is entity and r.parsed]
        for style_field in vocabulary.fields_for(entity):
            empty = sum(not r.validation.tags(style_field.name) for r in parsed)
            out[_field_key(entity, style_field.name)] = {
                "empty": empty,
                "answers": len(parsed),
                "rate": _rate(empty, len(parsed)),
            }
    return out


def proposed_tag_counts(records: Sequence[CallRecord]) -> list[dict[str, Any]]:
    """Each proposed tag with the number of DISTINCT items that suggested it."""
    items: dict[tuple[str, str], set[str]] = defaultdict(set)
    for record in records:
        for field_name, tags in record.validation.proposed.items():
            for tag in tags:
                items[(_field_key(record.entity, field_name), tag)].add(record.key)
    rows = [{"field": f, "tag": t, "items": len(keys), "suggested_by": sorted(keys)} for (f, t), keys in items.items()]
    return sorted(rows, key=lambda row: (-row["items"], row["field"], row["tag"]))


def tag_spread(records: Sequence[CallRecord], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Per field: how many parsed answers carry each approved tag, and the largest share."""
    out: dict[str, Any] = {}
    for entity in Entity:
        parsed = [r for r in records if r.entity is entity and r.parsed]
        for style_field in vocabulary.fields_for(entity):
            counts = Counter(tag for r in parsed for tag in r.validation.accepted.get(style_field.name, []))
            top_tag, top_count = counts.most_common(1)[0] if counts else (None, 0)
            top_share = _rate(top_count, len(parsed))
            out[_field_key(entity, style_field.name)] = {
                "answers": len(parsed),
                "counts": {name: counts[name] for name in style_field.approved_names},
                "unused": [name for name in style_field.approved_names if not counts[name]],
                "top_tag": top_tag,
                "top_share": top_share,
                "dominated": top_share is not None and top_share > SPREAD_WARNING_SHARE,
            }
    return out


def _parsed_runs(results: Sequence[ItemResult], entity: Entity) -> list[tuple[str, list[CallRecord]]]:
    """Items of ``entity`` with at least two parsed classification runs."""
    out = []
    for result in results:
        parsed = [r for r in result.runs if r.parsed]
        if result.item.entity is entity and len(parsed) >= 2:
            out.append((result.item.key, parsed))
    return out


def run_agreement(results: Sequence[ItemResult], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Agreement between classification runs of ONE research note, per field.

    Over items with at least two parsed runs. ``exact_rate`` is the share of items where
    every run gave the same tag set (all-empty agrees). ``mean_jaccard`` averages pairwise
    set overlap, skipping pairs where both runs were empty. ``mean_step_distance`` (scale
    fields) averages how many scale steps apart pairs of runs were, where both answered.
    """
    out: dict[str, Any] = {}
    for entity in Entity:
        per_item = _parsed_runs(results, entity)
        for style_field in vocabulary.fields_for(entity):
            exact = 0
            overlaps: list[float] = []
            steps: list[float] = []
            for _, runs in per_item:
                tag_sets = [r.validation.tags(style_field.name) for r in runs]
                exact += all(set(tags) == set(tag_sets[0]) for tags in tag_sets)
                for a, b in itertools.combinations(tag_sets, 2):
                    overlap = derive.jaccard(a, b)
                    if overlap is not None:
                        overlaps.append(overlap)
                    pa = style_field.position(a[0]) if a else None
                    pb = style_field.position(b[0]) if b else None
                    if pa is not None and pb is not None:
                        steps.append(abs(pa - pb))
            out[_field_key(entity, style_field.name)] = {
                "items": len(per_item),
                "exact_rate": _rate(exact, len(per_item)),
                "mean_jaccard": _mean(overlaps),
                "mean_step_distance": _mean(steps) if style_field.is_scale else None,
            }
    return out


def consensus_sets(tag_sets: Sequence[Sequence[str]]) -> dict[str, list[str]]:
    """What three merge rules keep from several runs' tag lists for one field.

    Returns:
        ``and``: tags every run gave. ``majority``: tags more than half the runs gave
        (2 of 3). ``or``: tags any run gave. Each in first-seen order.
    """
    counts: Counter[str] = Counter()
    for tags in tag_sets:
        for tag in dict.fromkeys(tags):
            counts[tag] += 1
    n = len(tag_sets)
    return {
        "and": [t for t in counts if counts[t] == n],
        "majority": [t for t in counts if counts[t] * 2 > n],
        "or": list(counts),
    }


def consensus_report(results: Sequence[ItemResult], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Per pick-several field: what AND, majority and OR would each keep across the runs.

    Over items with at least two parsed runs. For each rule: the mean number of tags kept,
    the share of items left empty, and how many items would exceed the field's maximum.
    ``examples`` lists the first few items where the three rules disagree.
    """
    out: dict[str, Any] = {}
    for entity in Entity:
        per_item = _parsed_runs(results, entity)
        for style_field in vocabulary.fields_for(entity):
            if style_field.is_scale:
                continue
            kept = {rule: [] for rule in ("and", "majority", "or")}
            examples: list[dict[str, Any]] = []
            for key, runs in per_item:
                sets = consensus_sets([r.validation.tags(style_field.name) for r in runs])
                for rule, tags in sets.items():
                    kept[rule].append(tags)
                if set(sets["and"]) != set(sets["or"]) and len(examples) < CONSENSUS_EXAMPLES:
                    examples.append({"item": key, "runs": len(runs), **sets})
            out[_field_key(entity, style_field.name)] = {
                "items": len(per_item),
                "max_tags": style_field.max_tags,
                "differing_items": sum(set(a) != set(o) for a, o in zip(kept["and"], kept["or"], strict=True)),
                "rules": {
                    rule: {
                        "mean_tags": _mean([len(tags) for tags in lists]),
                        "empty_rate": _rate(sum(not tags for tags in lists), len(lists)),
                        "over_max": sum(len(tags) > style_field.max_tags for tags in lists),
                    }
                    for rule, lists in kept.items()
                },
                "examples": examples,
            }
    return out


def research_repeat_agreement(
    results: Sequence[ItemResult], vocabulary: Vocabulary = SEED_VOCABULARY
) -> dict[str, Any]:
    """How much the answer moves when the RESEARCH step is repeated.

    For each item researched twice, compares run 1 on the first note with the run on the
    second note. ``verdict_changed`` counts items where one note had enough evidence and
    the other did not.
    """
    repeated = [r for r in results if r.repeat_note is not None]
    pairs = [
        (r, first, r.repeat_run)
        for r in repeated
        for first in [next((run for run in r.runs if run.parsed), None)]
        if first is not None and r.repeat_run is not None and r.repeat_run.parsed
    ]
    fields: dict[str, Any] = {}
    for entity in Entity:
        entity_pairs = [(a, b) for r, a, b in pairs if r.item.entity is entity]
        if not entity_pairs:
            continue
        for style_field in vocabulary.fields_for(entity):
            tag_pairs = [
                (a.validation.tags(style_field.name), b.validation.tags(style_field.name)) for a, b in entity_pairs
            ]
            overlaps = [o for o in (derive.jaccard(a, b) for a, b in tag_pairs) if o is not None]
            fields[_field_key(entity, style_field.name)] = {
                "items": len(tag_pairs),
                "exact_rate": _rate(sum(set(a) == set(b) for a, b in tag_pairs), len(tag_pairs)),
                "mean_jaccard": _mean(overlaps),
            }
    return {
        "items_repeated": len(repeated),
        "repeat_failed": sum(r.repeat_error is not None for r in results),
        "items_compared": len(pairs),
        "verdict_changed": sum(r.enough_evidence != r.repeat_note.enough_evidence for r in repeated),
        "fields": fields,
    }


def _final_tags(results: Sequence[ItemResult], entity: Entity) -> dict[str, dict[str, list[str]]]:
    """Readable stored tags (approved, evidence and memory) per item of ``entity``."""
    return {r.item.key: r.merged.readable() for r in results if r.item.entity is entity and r.merged is not None}


def memory_gate_summary(results: Sequence[ItemResult]) -> dict[str, dict[str, Any]]:
    """Per entity and overall: how many items passed the memory gate, and why the rest failed."""
    groups: dict[str, list[ItemResult]] = defaultdict(list)
    for result in results:
        groups[result.item.entity.value].append(result)
        groups["all"].append(result)
    out: dict[str, dict[str, Any]] = {}
    for name, group in groups.items():
        gated = [r for r in group if r.gate is not None]
        out[name] = {
            "items": len(group),
            "probed": sum(r.probe is not None for r in group),
            "declined": sum(r.probe is not None and r.probe.known is not True for r in group),
            "passed": sum(r.gate.passed for r in gated),
            "failed": sum(not r.gate.passed for r in gated),
            "reasons": dict(Counter(r.gate.reason for r in gated if not r.gate.passed).most_common()),
        }
    return out


def coverage_report(results: Sequence[ItemResult], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """How many fields are filled before and after memory, over items that had evidence.

    ``by_entity``: mean fields backed by evidence, mean filled by memory only, mean left
    empty, and how many items are thin (fewer than ``merge.THIN_EVIDENCE_FIELDS`` evidence
    fields). ``by_field``: the share of items with the field filled from evidence alone
    (before) and from either source (after).
    """
    by_entity: dict[str, Any] = {}
    by_field: dict[str, Any] = {}
    for entity in Entity:
        merged = [r.merged for r in results if r.item.entity is entity and r.merged is not None]
        if not merged:
            continue
        coverages = [m.coverage() for m in merged]
        by_entity[entity.value] = {
            "items": len(merged),
            "fields": len(vocabulary.fields_for(entity)),
            "mean_evidence_fields": _mean([c[merge.EVIDENCE] for c in coverages]),
            "mean_memory_fields": _mean([c[merge.MEMORY] for c in coverages]),
            "mean_empty_fields": _mean([c["empty"] for c in coverages]),
            "thin": sum(m.thin for m in merged),
        }
        for style_field in vocabulary.fields_for(entity):
            sources = [m.field_source(style_field.name) for m in merged]
            evidence = sources.count(merge.EVIDENCE)
            from_memory = sources.count(merge.MEMORY)
            by_field[_field_key(entity, style_field.name)] = {
                "items": len(merged),
                "from_evidence": evidence,
                "from_memory": from_memory,
                "filled_before": _rate(evidence, len(merged)),
                "filled_after": _rate(evidence + from_memory, len(merged)),
            }
    return {"by_entity": by_entity, "by_field": by_field}


def disagreement_report(results: Sequence[ItemResult], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Where evidence and memory both answered a field: how often they differ.

    A trial-only measurement (production does not ask memory about a covered field). It
    says how far memory can be trusted on the fields it will fill alone. ``person_differences``
    lists the works where the two named different grammatical persons; both are stored.
    """
    fields: dict[str, Any] = {}
    person_differences: list[dict[str, Any]] = []
    for result in results:
        if result.merged is None or result.memory_run is None or not result.memory_run.parsed:
            continue
        entity = result.item.entity
        evidence, _ = merge.merge_runs([r.validation for r in result.runs if r.parsed], entity, vocabulary)
        for row in merge.disagreements(evidence, result.memory_run.validation.accepted, entity, vocabulary):
            entry = fields.setdefault(
                _field_key(entity, row["field"]), {"both_answered": 0, "differ": 0, "steps": [], "examples": []}
            )
            entry["both_answered"] += 1
            if row.get("steps") is not None:
                entry["steps"].append(row["steps"])
            if not row["same"]:
                entry["differ"] += 1
                if len(entry["examples"]) < CONSENSUS_EXAMPLES:
                    entry["examples"].append(
                        {"item": result.item.key, "evidence": row["evidence"], "memory": row["memory"]}
                    )
        person_differences.extend(
            {"item": result.item.key, **difference} for difference in result.merged.person_differences
        )
    for entry in fields.values():
        entry["differ_rate"] = _rate(entry["differ"], entry["both_answered"])
        entry["mean_steps"] = _mean(entry.pop("steps"))
    return {"fields": dict(sorted(fields.items())), "person_differences": person_differences}


def author_comparison(
    results: Sequence[ItemResult],
    vocabulary: Vocabulary = SEED_VOCABULARY,
    share: float = derive.DEFAULT_SHARE,
    prior_works: int = derive.PRIOR_WORKS,
) -> list[dict[str, Any]]:
    """Scouted, works-only and blended profile side by side, per author.

    Lists every author with at least one tagged sampled work or a classified scouted
    profile. Each side uses the stored result (majority-merged evidence plus memory
    fills). ``derived`` is the
    works-only blend (no prior); ``blended`` is the rule the design proposes. ``fields``
    compares scouted with works-only and flags divergent fields; it is None when either
    side is missing. ``hard_switch_source`` is what the alternative rule would use.
    """
    work_results = _final_tags(results, Entity.WORK)
    author_results = _final_tags(results, Entity.AUTHOR)
    scouted = {name.casefold(): tags for name, tags in author_results.items()}
    display = {name.casefold(): name for name in author_results}
    works_by_author: dict[str, list[str]] = defaultdict(list)
    for result in results:
        item = result.item
        if item.entity is Entity.WORK and item.key in work_results:
            for author in item.authors:
                works_by_author[author.casefold()].append(item.key)
                display.setdefault(author.casefold(), author)

    rows: list[dict[str, Any]] = []
    for folded in sorted(set(works_by_author) | set(scouted)):
        titles = works_by_author.get(folded, [])
        work_tags = [work_results[title] for title in titles]
        direct_tags = scouted.get(folded)
        derived = derive.blend_author_profile(work_tags, None, vocabulary, prior_works, share)
        fields = derive.compare_profiles(derived, direct_tags, vocabulary) if direct_tags and titles else None
        rows.append(
            {
                "author": display[folded],
                "works": titles,
                "scouted": direct_tags,
                "derived": derived,
                "blended": derive.blend_author_profile(work_tags, direct_tags, vocabulary, prior_works, share),
                "fields": fields,
                "divergent_fields": [name for name, row in (fields or {}).items() if row["divergent"]],
                "hard_switch_source": derive.author_profile(work_tags, direct_tags, vocabulary, share).source,
            }
        )
    return rows


def radar_comparison(
    results: Sequence[ItemResult],
    embed: radar.Embedder | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, Any]:
    """Radar scores per sampled work: B (scale position, the design) and optionally A.

    A embeds each work's old stored text and projects it as the Analysis page does today;
    it is computed only when ``embed`` is given.
    """
    fields = radar.radar_fields(vocabulary)
    work_results = _final_tags(results, Entity.WORK)
    anchors = radar.embed_anchors(embed) if embed else None
    rows: list[dict[str, Any]] = []
    for result in results:
        item = result.item
        if item.entity is not Entity.WORK:
            continue
        rows.append(
            {
                "work": item.key,
                "a": radar.score_projection(item.current_styles, embed, anchors, vocabulary) if anchors else None,
                "b": radar.score_position(work_results.get(item.key, {}), vocabulary),
            }
        )
    summary = {}
    for f in fields:
        diffs = [
            abs(row["a"][f.name] - row["b"][f.name])
            for row in rows
            if row["a"] and row["a"][f.name] is not None and row["b"][f.name] is not None
        ]
        summary[f.name] = {"axis": f.radar_axis, "works_compared": len(diffs), "mean_abs_a_minus_b": _mean(diffs)}
    scales = {f.name: [{"tag": n, "position": f.position_score(n)} for n in f.approved_names] for f in fields}
    return {"scales": scales, "summary": summary, "works": rows}


def _note_dict(note: ResearchNote | None) -> dict[str, Any] | None:
    if note is None:
        return None
    return {
        "search_fired": note.search_fired,
        "search_queries": list(note.search_queries) if note.search_queries is not None else None,
        "source_count": note.source_count,
        "grounding_sources": note.grounding_sources,
        "stated_sources": note.stated_sources,
        "verified": note.verified,
        "enough_evidence": note.enough_evidence,
        "shortfall": note.shortfall,
        "attempts": note.attempts,
        "year": note.facts.year,
        "series": note.facts.series,
        "text": note.text,
    }


def _probe_dict(probe: MemoryProbe | None) -> dict[str, Any] | None:
    if probe is None:
        return None
    return {
        "known": probe.known,
        "year": probe.facts.year,
        "series": probe.facts.series,
        "series_position": probe.facts.position,
        "titles": [list(t) for t in probe.facts.titles],
        "narrators": list(probe.facts.narrators),
        "detail": probe.detail,
        "text": probe.text,
    }


def _run_dict(record: CallRecord) -> dict[str, Any]:
    return {
        "run": record.run,
        "error": record.error,
        "parsed": record.parsed,
        "seconds": round(record.seconds, 2),
        "raw": record.raw,
        **record.validation.to_dict(),
    }


def build_report(
    results: Sequence[ItemResult],
    *,
    runs: int,
    usage: Sequence[dict[str, Any]] | Callable[[], list[dict[str, Any]]] = (),
    embed: radar.Embedder | None = None,
    share: float = derive.DEFAULT_SHARE,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Assemble every trial measurement into one JSON-serialisable report.

    Args:
        results: One ``ItemResult`` per item.
        runs: Classification runs requested per item.
        usage: Usage rows, or a callable returning them (read after the radar's embeddings).
        embed: Embedder for radar option A; None to skip A.
        share: Share of works a derived author tag needs.
        vocabulary: Fields and tags.
        seconds: Wall time of the run.
    """
    records = classification_records(results)
    radar_error: str | None = None
    try:
        with _in_phase("embedding"):
            radar_section = radar_comparison(results, embed, vocabulary)
    except Exception as exc:  # noqa: BLE001 — a bad embedding key must not discard paid scout results
        radar_error = f"{type(exc).__name__}: {exc}"
        embed = None
        radar_section = radar_comparison(results, None, vocabulary)
    return {
        "meta": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "runs": runs,
            "backend": os.environ.get("AGENT_BACKEND", "adk"),
            "items": dict(Counter(r.item.entity.value for r in results)),
            "wall_seconds": seconds,
            "derived_share": share,
            "prior_works": derive.PRIOR_WORKS,
            "divergent_steps": derive.DIVERGENT_STEPS,
            "majority_threshold": merge.MAJORITY_THRESHOLD,
            "thin_evidence_fields": merge.THIN_EVIDENCE_FIELDS,
            "radar_a_included": embed is not None,
            "radar_error": radar_error,
        },
        "usage": list(usage() if callable(usage) else usage),
        "evidence": evidence_summary(results),
        "rates": call_rates(records),
        "rejections": rejection_counts(records),
        "empty_fields": empty_field_rates(records, vocabulary),
        "proposed_tags": proposed_tag_counts(records),
        "tag_spread": tag_spread(records, vocabulary),
        "agreement": run_agreement(results, vocabulary),
        "consensus": consensus_report(results, vocabulary),
        "research_repeat": research_repeat_agreement(results, vocabulary),
        "memory_gate": memory_gate_summary(results),
        "coverage": coverage_report(results, vocabulary),
        "evidence_vs_memory": disagreement_report(results, vocabulary),
        "authors": author_comparison(results, vocabulary, share),
        "radar": radar_section,
        "items": [
            {
                "entity": r.item.entity.value,
                "key": r.item.key,
                "genre": r.item.genre,
                "current_styles": r.item.current_styles,
                "research_error": r.research_error,
                "research": _note_dict(r.note),
                "not_enough_evidence": not r.enough_evidence,
                "runs": [_run_dict(run) for run in r.runs],
                "repeat_research": _note_dict(r.repeat_note),
                "repeat_research_error": r.repeat_error,
                "repeat_run": _run_dict(r.repeat_run) if r.repeat_run else None,
                "memory_probe": _probe_dict(r.probe),
                "memory_probe_error": r.probe_error,
                "memory_gate": {"passed": r.gate.passed, "reason": r.gate.reason} if r.gate else None,
                "memory_run": _run_dict(r.memory_run) if r.memory_run else None,
                "stored": r.merged.to_dict() if r.merged else None,
            }
            for r in results
        ],
    }


# --- rendering ---


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _num(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2f}"


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines.extend("| " + " | ".join(_cell(c) for c in row) + " |" for row in rows)
    return [*lines, ""]


def _tags_text(tags: Sequence[str]) -> str:
    return ", ".join(tags) if tags else "—"


def _fired_text(fired: bool | None) -> str:
    return {True: "yes", False: "NO", None: "unknown"}[fired]


def _render_evidence_line(note: dict[str, Any] | None, error: str | None) -> str:
    if note is None:
        return f"Research call failed: {error}"
    queries = "; ".join(note["search_queries"] or []) or "none"
    return (
        f"Search fired: **{_fired_text(note['search_fired'])}** (research calls: {note['attempts']}). "
        f"Sources: {note['source_count']}. Verified: {note['verified']}. Queries: {queries}."
    )


def _stored_text(tags: Sequence[dict[str, Any]]) -> str:
    parts = []
    for tag in tags:
        marks = [
            m
            for m, on in (
                ("memory", tag["provenance"] == "memory"),
                ("proposed", tag["proposed"]),
            )
            if on
        ]
        parts.append(f"{tag['name']} ({', '.join(marks)})" if marks else tag["name"])
    return ", ".join(parts) if parts else "—"


def _render_gate_line(item: dict[str, Any]) -> str | None:
    gate = item["memory_gate"]
    if gate is None:
        return None
    probe = item["memory_probe"]
    said = ""
    if probe:
        said = (
            f" Memory said: known {probe['known']}, year {probe['year']}, series {probe['series'] or 'none'}"
            f"{', detail ' + probe['detail'] if probe['detail'] else ''}."
        )
    stored = item["stored"]
    cover = ""
    if stored:
        c = stored["coverage"]
        cover = (
            f" Fields: {c['evidence']} from evidence, {c['memory']} from memory, {c['empty']} empty"
            f"{' — THIN' if stored['thin'] else ''}."
        )
    return f"Memory gate: **{'passed' if gate['passed'] else 'failed'}** ({gate['reason']}).{said}{cover}"


def _render_items(report: dict[str, Any], vocabulary: Vocabulary) -> list[str]:
    lines = ["## Per item: evidence, old values, new tags", ""]
    for item in report["items"]:
        entity = Entity(item["entity"])
        genre = f" [{item['genre']}]" if item.get("genre") else ""
        lines.extend([f"### {item['entity'].title()}: {item['key']}{genre}", ""])
        lines.extend([_render_evidence_line(item["research"], item["research_error"]), ""])
        runs = item["runs"]
        if item["not_enough_evidence"]:
            reason = item["research"]["shortfall"] if item["research"] else "research call failed"
            lines.extend([f"**Not enough evidence ({reason}): nothing was classified.**", ""])
        gate_line = _render_gate_line(item)
        if gate_line:
            lines.extend([gate_line, ""])
        stored = item["stored"]
        memory_run = item["memory_run"]
        extra = ["Memory said", "Stored"] if stored else []
        header = ["Field", "Stored today", *[f"Run {r['run']}" for r in runs], *extra]
        rows = []
        for style_field in vocabulary.fields_for(entity):
            cells = []
            for r in runs:
                if not r["parsed"]:
                    cells.append(f"(no JSON: {r['error'] or 'unparseable'})")
                    continue
                proposed = [f"{t} (proposed)" for t in r["proposed"].get(style_field.name, [])]
                cells.append(_tags_text([*r["accepted"].get(style_field.name, []), *proposed]))
            if stored:
                said = memory_run["accepted"].get(style_field.name, []) if memory_run and memory_run["parsed"] else None
                cells.append("(not asked)" if said is None else _tags_text(said))
                cells.append(_stored_text(stored["tags"].get(style_field.name, [])))
            rows.append([style_field.name, item["current_styles"].get(style_field.name, "—"), *cells])
        known = {f.name for f in vocabulary.fields_for(entity)}
        rows.extend(
            [f"{name} (dropped field)", text, *["—" for _ in [*runs, *extra]]]
            for name, text in item["current_styles"].items()
            if name not in known
        )
        lines.extend(_table(header, rows))
        notes = [
            f"- Run {r['run']}, `{x['field']}`: {json.dumps(x['value'], ensure_ascii=False)} rejected by **{x['rule']}**"
            for r in runs
            for x in r["rejections"]
        ]
        notes.extend(
            f"- Run {r['run']}, `{n[0]}`: {json.dumps(n[1], ensure_ascii=False)} normalised to {n[2]}"
            for r in runs
            for n in r["normalised"]
        )
        if notes:
            lines.extend([*notes, ""])
    return lines


def _render_cost(report: dict[str, Any]) -> list[str]:
    lines = ["## Cost", ""]
    if report["usage"]:
        lines.extend(
            _table(
                ["Phase", "Vendor", "Model", "Calls", "Input tokens", "Output tokens"],
                [
                    [u["phase"], u["vendor"], u["model"], u["calls"], u["input_tokens"], u["output_tokens"]]
                    for u in report["usage"]
                ],
            )
        )
        lines.append(
            "Research calls are grounded (web search); classify calls are not. Embedding rows count cache "
            "misses only, with input tokens estimated as characters ÷ 4."
        )
    else:
        lines.append("The client reported no token usage.")
    lines.extend([f"Wall time: {_num(report['meta']['wall_seconds'])} seconds.", ""])
    return lines


def _render_consensus(report: dict[str, Any]) -> list[str]:
    lines = [
        "## Merging runs on pick-several fields: AND, majority, OR",
        "",
        "AND keeps tags every run gave, majority keeps tags more than half the runs gave, OR keeps tags any "
        "run gave. Runs here classify the same research note.",
        "",
    ]
    rows = []
    examples: list[str] = []
    for key, c in report["consensus"].items():
        rules = c["rules"]
        rows.append(
            [
                key,
                c["items"],
                c["differing_items"],
                *[f"{_num(rules[r]['mean_tags'])} / {_pct(rules[r]['empty_rate'])}" for r in ("and", "majority", "or")],
                f"{rules['or']['over_max']} (max {c['max_tags']})",
            ]
        )
        examples.extend(
            f"- `{key}`, {e['item']} ({e['runs']} runs): AND {_tags_text(e['and'])} · "
            f"majority {_tags_text(e['majority'])} · OR {_tags_text(e['or'])}"
            for e in c["examples"]
        )
    lines.extend(
        _table(
            [
                "Field",
                "Items",
                "Items where rules differ",
                "AND: mean tags / empty",
                "Majority: mean tags / empty",
                "OR: mean tags / empty",
                "OR over the field maximum",
            ],
            rows,
        )
    )
    if examples:
        lines.extend(["Examples where the rules differ:", "", *examples, ""])
    return lines


def render_markdown(report: dict[str, Any], vocabulary: Vocabulary = SEED_VOCABULARY) -> str:
    """Render the report as Markdown for the owner to read."""
    meta = report["meta"]
    lines = [
        "# Style vocabulary trial (research, then classify)",
        "",
        f"Generated {meta['generated_at']}. One grounded research call per item, then {meta['runs']} ungrounded "
        f"classification runs of that note. Backend `{meta['backend']}`. Items: {meta['items']}.",
        "",
        "## Evidence: did the search fire, and was there enough to classify?",
        "",
    ]
    lines.extend(
        _table(
            [
                "Entity",
                "Items",
                "Search fired",
                "Search did NOT fire",
                "Unknown",
                "Verified",
                "Classified",
                "Not enough evidence",
                "Why",
                "Mean sources",
                "Mean queries",
            ],
            [
                [
                    name,
                    e["items"],
                    e["search_fired"],
                    e["search_not_fired"],
                    e["search_unknown"],
                    e["verified"],
                    e["enough_evidence"],
                    e["not_enough_evidence"],
                    ", ".join(f"{reason} {n}" for reason, n in e["reasons"].items()) or "—",
                    _num(e["mean_sources"]),
                    _num(e["mean_queries"]),
                ]
                for name, e in report["evidence"].items()
            ],
        )
    )
    lines.append(
        "An item is classified only when the search demonstrably ran, the model verified the subject, and at "
        "least one source was used. Unknown means the provider cannot report its searches."
    )
    lines.append("")
    lines.extend(_render_cost(report))

    lines.extend(["## Classification calls", ""])
    lines.extend(
        _table(
            [
                "Entity",
                "Calls",
                "Errors",
                "Parsed",
                "Schema-valid",
                "Parse rate",
                "Schema-valid rate",
                "Values normalised",
            ],
            [
                [
                    name,
                    r["calls"],
                    r["errors"],
                    r["parsed"],
                    r["schema_valid"],
                    _pct(r["parse_rate"]),
                    _pct(r["schema_valid_rate"]),
                    r["normalised_values"],
                ]
                for name, r in report["rates"].items()
            ],
        )
    )
    lines.append(
        "Schema-valid means the answer was a JSON object and the validator rejected nothing in it. A normalised "
        "value had its case, hyphens or spacing corrected to the canonical tag; that is not a rejection."
    )
    lines.append("")

    lines.extend(["## Rejections by rule", ""])
    lines.extend(_table(["Rule", "Count"], list(report["rejections"]["by_rule"].items())))
    lines.extend(
        _table(
            ["Field", "Rules"],
            [
                [f, ", ".join(f"{rule} {n}" for rule, n in rules.items())]
                for f, rules in report["rejections"]["by_field"].items()
            ],
        )
    )

    lines.extend(["## Empty fields, tag spread and run-to-run agreement", ""])
    lines.extend(
        _table(
            [
                "Field",
                "Empty rate",
                "Top tag",
                "Top share",
                "Unused tags",
                "All runs identical",
                "Mean pairwise overlap",
                "Mean steps apart",
            ],
            [
                [
                    key,
                    _pct(report["empty_fields"][key]["rate"]),
                    spread["top_tag"] or "—",
                    _pct(spread["top_share"]) + (" ⚠" if spread["dominated"] else ""),
                    _tags_text(spread["unused"]),
                    _pct(report["agreement"][key]["exact_rate"]),
                    _num(report["agreement"][key]["mean_jaccard"]),
                    _num(report["agreement"][key]["mean_step_distance"]),
                ]
                for key, spread in report["tag_spread"].items()
            ],
        )
    )
    lines.append(
        f"⚠ marks a field where one tag is on more than {SPREAD_WARNING_SHARE:.0%} of answers. Overlap is the "
        "Jaccard overlap of two runs' tag sets. Empty rate and spread are over parsed answers; an empty field "
        "means the evidence said nothing about it."
    )
    lines.append("")
    lines.extend(_render_consensus(report))

    repeat = report["research_repeat"]
    gate = report["memory_gate"]
    lines.extend(["## Memory gate: does the model demonstrably know the subject?", ""])
    lines.extend(
        _table(
            ["Entity", "Items", "Probed", "Declined", "Passed", "Failed", "Why failed"],
            [
                [
                    name,
                    g["items"],
                    g["probed"],
                    g["declined"],
                    g["passed"],
                    g["failed"],
                    "; ".join(f"{reason} ×{n}" for reason, n in g["reasons"].items()) or "—",
                ]
                for name, g in gate.items()
            ],
        )
    )
    lines.append(
        "The model is asked, without search, for identity facts; code compares them with the research note. "
        "Memory fills gaps only where the gate passed."
    )
    lines.append("")

    coverage = report["coverage"]
    lines.extend(["## Coverage before and after memory", ""])
    lines.extend(
        _table(
            ["Entity", "Items with evidence", "Fields", "Mean from evidence", "Mean from memory", "Mean empty", "Thin"],
            [
                [
                    name,
                    c["items"],
                    c["fields"],
                    _num(c["mean_evidence_fields"]),
                    _num(c["mean_memory_fields"]),
                    _num(c["mean_empty_fields"]),
                    c["thin"],
                ]
                for name, c in coverage["by_entity"].items()
            ],
        )
    )
    lines.extend(
        _table(
            ["Field", "Items", "From evidence", "From memory", "Filled before memory", "Filled after memory"],
            [
                [
                    key,
                    c["items"],
                    c["from_evidence"],
                    c["from_memory"],
                    _pct(c["filled_before"]),
                    _pct(c["filled_after"]),
                ]
                for key, c in coverage["by_field"].items()
            ],
        )
    )
    lines.append(
        f"Thin = fewer than {meta['thin_evidence_fields']} fields backed by web evidence. Evidence tags are the "
        f"{meta['majority_threshold']}-of-{meta['runs']} majority of the classification runs (median for scales)."
    )
    lines.append("")

    versus = report["evidence_vs_memory"]
    lines.extend(["## Where evidence and memory both answered", ""])
    lines.append(
        "Memory was asked about every field in this trial so the two can be compared. In production memory is "
        "asked only about fields the evidence left empty, and evidence wins everywhere else."
    )
    lines.append("")
    if versus["fields"]:
        lines.extend(
            _table(
                ["Field", "Both answered", "Differ", "Differ rate", "Mean steps apart"],
                [
                    [key, v["both_answered"], v["differ"], _pct(v["differ_rate"]), _num(v["mean_steps"])]
                    for key, v in versus["fields"].items()
                ],
            )
        )
        examples = [
            f"- `{key}`, {e['item']}: evidence {_tags_text(e['evidence'])} · memory {_tags_text(e['memory'])}"
            for key, v in versus["fields"].items()
            for e in v["examples"]
        ]
        if examples:
            lines.extend(["Examples:", "", *examples, ""])
    else:
        lines.extend(["No field was answered by both.", ""])
    if versus["person_differences"]:
        lines.extend(["Evidence and memory named different grammatical persons (both stored, both read):", ""])
        lines.extend(
            f"- {d['item']}: evidence {_tags_text(d['evidence'])} · memory {_tags_text(d['memory'])}"
            for d in versus["person_differences"]
        )
        lines.append("")

    lines.extend(["## When the research itself is repeated", ""])
    lines.append(
        f"{repeat['items_repeated']} works were researched a second time; {repeat['items_compared']} could be "
        f"compared; the evidence verdict changed for {repeat['verdict_changed']}. "
        f"Second research calls that failed: {repeat['repeat_failed']}."
    )
    lines.append("")
    if repeat["fields"]:
        lines.extend(
            _table(
                ["Field", "Items", "Same tags from both notes", "Mean overlap"],
                [[k, f["items"], _pct(f["exact_rate"]), _num(f["mean_jaccard"])] for k, f in repeat["fields"].items()],
            )
        )

    lines.extend(["## Proposed new tags", ""])
    if report["proposed_tags"]:
        lines.extend(
            _table(
                ["Field", "Tag", "Distinct items", "Suggested by"],
                [[p["field"], p["tag"], p["items"], "; ".join(p["suggested_by"])] for p in report["proposed_tags"]],
            )
        )
    else:
        lines.extend(["None.", ""])

    lines.extend(["## Author profiles: scouted, from works only, and blended", ""])
    lines.append(
        f"Blended = the scouted profile counted as {meta['prior_works']} works alongside the author's tagged "
        f"works: median scale position (lower middle on an even count), and list tags with a blended share of "
        f"at least {meta['derived_share']:.0%}. ⚠ marks a field where scouted and works-only are "
        f"{meta['divergent_steps']} or more scale steps apart, or share no list tag."
    )
    lines.append("")
    if not report["authors"]:
        lines.extend(["No author has a tagged work or a scouted profile in the sample.", ""])
    for author in report["authors"]:
        works = "; ".join(author["works"]) or "none sampled"
        flagged = ", ".join(author["divergent_fields"]) or "none"
        lines.extend(
            [
                f"### {author['author']} ({len(author['works'])} tagged works: {works})",
                "",
                f"Divergent fields: {flagged}. The hard-switch alternative would use: {author['hard_switch_source']}.",
                "",
            ]
        )
        scouted_tags = author["scouted"]
        lines.extend(
            _table(
                ["Field", "Scouted", "Works only", "Blended", "Flag"],
                [
                    [
                        name,
                        _tags_text(scouted_tags.get(name, [])) if scouted_tags else "(not scouted)",
                        _tags_text(author["derived"][name]) if author["works"] else "(no works)",
                        _tags_text(blended),
                        "⚠" if name in author["divergent_fields"] else "",
                    ]
                    for name, blended in author["blended"].items()
                ],
            )
        )

    radar_section = report["radar"]
    lines.extend(["## Radar: scale position (B), with today's projection (A) for comparison", ""])
    if meta["radar_error"]:
        lines.append(f"Embedding failed, so only B is shown: {meta['radar_error']}")
    elif not meta["radar_a_included"]:
        lines.append("A was not computed (run with `--radar-a`).")
    lines.append("")
    field_names = list(radar_section["summary"])
    lines.extend(
        _table(
            ["Field", "Scale positions, low → high", "Works compared", "Mean |A−B|"],
            [
                [
                    name,
                    " · ".join(f"{t['tag']} {_num(t['position'])}" for t in radar_section["scales"][name]),
                    radar_section["summary"][name]["works_compared"],
                    _num(radar_section["summary"][name]["mean_abs_a_minus_b"]),
                ]
                for name in field_names
            ],
        )
    )
    lines.extend(
        _table(
            ["Work", *[f"{name} A / B" for name in field_names]],
            [
                [row["work"], *[" / ".join(_num((row[m] or {}).get(name)) for m in ("a", "b")) for name in field_names]]
                for row in radar_section["works"]
            ],
        )
    )
    lines.extend(_render_items(report, vocabulary))
    return "\n".join(lines).rstrip() + "\n"


# --- command line ---


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Trial the two-step style scout on a sample: one grounded research call per item, then "
        "several ungrounded classification runs of that note. Writes a report. Writes to no database."
    )
    parser.add_argument("input", type=Path, help="JSON file: {works: [...], authors: [...], narrators: [...]}")
    parser.add_argument("--out-dir", type=Path, default=Path("style_trial_out"), help="where to write the report")
    parser.add_argument(
        "--runs",
        type=int,
        default=merge.CLASSIFY_RUNS,
        help=f"classification runs per research note (default {merge.CLASSIFY_RUNS})",
    )
    parser.add_argument(
        "--repeat-research",
        type=int,
        default=5,
        help="research the first N works a second time to measure research variance (default 5; 0 to skip)",
    )
    parser.add_argument("--limit", type=int, default=None, help="cap works, authors and narrators at this many each")
    parser.add_argument("--dry-run", action="store_true", help="make no API calls; print the call plan and prompts")
    parser.add_argument("--radar-a", action="store_true", help="also embed each work's old text for radar option A")
    parser.add_argument("--workers", type=int, default=4, help="items scouted concurrently")
    parser.add_argument(
        "--share", type=float, default=derive.DEFAULT_SHARE, help="share of works for a derived author tag"
    )
    return parser.parse_args(argv)


def _embedding_plan(items: Sequence[TrialItem], include_a: bool) -> int:
    if not include_a:
        return 0
    fields = radar.radar_fields()
    old = sum(
        bool((i.current_styles.get(f.name) or "").strip()) for i in items if i.entity is Entity.WORK for f in fields
    )
    return 2 * len(fields) + old


def _default_scout() -> VocabScout:
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    return EvidenceStyleScout()


def _default_embedder() -> radar.Embedder:
    from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding

    return lambda text: get_cached_embedding(EMBED_MODEL, text)


def main(
    argv: Sequence[str] | None = None,
    scout_factory: Callable[[], VocabScout] = _default_scout,
    embedder_factory: Callable[[], radar.Embedder] = _default_embedder,
) -> int:
    """Run the trial from the command line.

    Args:
        argv: Arguments; defaults to ``sys.argv[1:]``.
        scout_factory: Builds the scout. Only called on a real run.
        embedder_factory: Builds the embedder. Only called when option A is computed.

    Returns:
        Process exit code.
    """
    args = _parse_args(argv)
    items = load_items(json.loads(args.input.read_text(encoding="utf-8")), args.limit)
    counts = Counter(item.entity.value for item in items)
    repeats = min(max(0, args.repeat_research), counts.get("work", 0))
    print(
        f"Items: {dict(counts)}. Grounded research calls: {len(items) + repeats}. "
        f"Classification calls: up to {len(items) * args.runs + repeats} ({args.runs} per item with evidence). "
        f"Memory calls: up to {2 * len(items)} (one probe and, if the gate passes, one classification per item). "
        f"Embedding calls: up to {_embedding_plan(items, args.radar_a)}."
    )

    if args.dry_run:
        seen: set[Entity] = set()
        for item in items:
            if item.entity not in seen:
                seen.add(item.entity)
                print(f"\n--- sample {item.entity.value} research prompt ({item.key}) ---\n{item.research_prompt()}")
        if items:
            sample = style_prompts.build_classify_prompt(items[0].entity, "(the research note goes here)")
            print(f"\n--- sample {items[0].entity.value} classify prompt ---\n{sample}")
            first = items[0]
            print(f"\n--- sample {first.entity.value} memory probe prompt ---\n{first.probe_prompt()}")
        print("Dry run: no API calls made, nothing written.")
        return 0

    started = time.monotonic()
    with capture_usage() as usage:
        results = run_trial(items, scout_factory(), args.runs, args.repeat_research, args.workers)
        report = build_report(
            results,
            runs=args.runs,
            usage=usage.to_list,
            embed=embedder_factory() if args.radar_a else None,
            share=args.share,
            seconds=round(time.monotonic() - started, 1),
        )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # A paid run must never overwrite an earlier one: stamp the name, and open with "x" so
    # two runs landing in the same second fail loudly instead of replacing a report.
    stem = f"style_trial_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    for suffix, body in ((".json", json.dumps(report, indent=2, ensure_ascii=False)), (".md", render_markdown(report))):
        with (args.out_dir / f"{stem}{suffix}").open("x", encoding="utf-8") as handle:
            handle.write(body)
    print(f"Wrote {args.out_dir / (stem + '.md')} and {args.out_dir / (stem + '.json')}")
    return 0
