"""Sample trial of the style vocabulary: scout, validate, measure, report.

Operator tool behind ``scripts/style_trial.py``. It reads a JSON file and writes a Markdown
and a JSON report. It opens no database session: usage metering is redirected into the
report for the length of the run (see ``capture_usage``), because the metering hook would
otherwise try to write a ``usage`` row.

The report maths are pure functions over ``CallRecord`` lists so they can be tested with a
fake LLM.
"""

from __future__ import annotations

import argparse
import contextlib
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

from agentic_librarian.style_vocab import derive, radar
from agentic_librarian.style_vocab import prompts as style_prompts
from agentic_librarian.style_vocab.validation import KnownNames, ValidationResult, validate_scout_output
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

# One tag on more than this share of a field's answers means the field barely discriminates.
SPREAD_WARNING_SHARE = 0.6


class VocabScout(Protocol):
    """The four StyleScout methods the trial calls."""

    def scout_work_vocab(
        self, title: str, authors: list[str], series: str | None = None, grounded: bool = True
    ) -> dict | None: ...

    def scout_author_vocab(self, name: str, grounded: bool = True) -> dict | None: ...

    def scout_narrator_vocab(self, name: str, grounded: bool = True) -> dict | None: ...

    def scout_edition_vocab(
        self, title: str, authors: list[str], narrators: list[str], grounded: bool = True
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
        current_styles: Today's stored free text per field, for the side-by-side.
    """

    entity: Entity
    key: str
    title: str | None = None
    name: str | None = None
    authors: tuple[str, ...] = ()
    series: str | None = None
    narrators: tuple[str, ...] = ()
    current_styles: dict[str, str] = field(default_factory=dict)

    @property
    def known_names(self) -> KnownNames:
        authors = self.authors or ((self.name,) if self.entity is Entity.AUTHOR and self.name else ())
        narrators = self.narrators or ((self.name,) if self.entity is Entity.NARRATOR and self.name else ())
        return KnownNames(title=self.title, series=self.series, authors=authors, narrators=narrators)

    def prompt(self) -> str:
        """The prompt this item is scouted with."""
        if self.entity is Entity.WORK:
            return style_prompts.build_work_prompt(self.title or "", list(self.authors), self.series)
        if self.entity is Entity.EDITION:
            return style_prompts.build_edition_prompt(self.title or "", list(self.authors), list(self.narrators))
        if self.entity is Entity.AUTHOR:
            return style_prompts.build_author_prompt(self.name or "")
        return style_prompts.build_narrator_prompt(self.name or "")


@dataclass
class CallRecord:
    """One scout call and what the validator made of it."""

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


# --- input ---


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value.strip() else ()
    return tuple(str(v) for v in (value or []) if str(v).strip())


def load_items(data: dict[str, Any], limit: int | None = None) -> list[TrialItem]:
    """Turn the input file into trial items.

    Each work becomes a WORK item; a work that lists narrators also becomes an EDITION item
    for its audiobook recording. ``limit`` caps works, authors and narrators separately.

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


# --- running ---


def _scout_once(scout: VocabScout, item: TrialItem, grounded: bool) -> dict | None:
    if item.entity is Entity.WORK:
        return scout.scout_work_vocab(item.title or "", list(item.authors), item.series, grounded=grounded)
    if item.entity is Entity.EDITION:
        return scout.scout_edition_vocab(item.title or "", list(item.authors), list(item.narrators), grounded=grounded)
    if item.entity is Entity.AUTHOR:
        return scout.scout_author_vocab(item.name or "", grounded=grounded)
    return scout.scout_narrator_vocab(item.name or "", grounded=grounded)


def _call(scout: VocabScout, item: TrialItem, run: int, grounded: bool, vocabulary: Vocabulary) -> CallRecord:
    started = time.monotonic()
    raw: Any = None
    error: str | None = None
    try:
        raw = _scout_once(scout, item, grounded)
    except Exception as exc:  # noqa: BLE001 — one failed call must not lose the other results
        error = f"{type(exc).__name__}: {exc}"
    validation = validate_scout_output(raw, item.entity, item.known_names, vocabulary)
    return CallRecord(item.entity, item.key, run, raw, validation, error, time.monotonic() - started)


def run_trial(
    items: Sequence[TrialItem],
    scout: VocabScout,
    runs: int = 2,
    grounded: bool = True,
    workers: int = 4,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> list[CallRecord]:
    """Scout every item ``runs`` times. Records come back in (item, run) order."""
    jobs = [(item, run) for item in items for run in range(1, runs + 1)]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(lambda job: _call(scout, job[0], job[1], grounded, vocabulary), jobs))


class UsageTotals:
    """Thread-safe tally of metered LLM and embedding calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, str], dict[str, int]] = {}

    def record(self, vendor: str, model: str, input_tokens: int, output_tokens: int, *_: Any, **__: Any) -> None:
        with self._lock:
            row = self._rows.setdefault((vendor, model), {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            row["calls"] += 1
            row["input_tokens"] += int(input_tokens or 0)
            row["output_tokens"] += int(output_tokens or 0)

    def to_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [{"vendor": v, "model": m, **row} for (v, m), row in sorted(self._rows.items())]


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


# --- report maths ---


def _field_key(entity: Entity, field_name: str) -> str:
    return f"{entity.value}:{field_name}"


def _rate(part: int, whole: int) -> float | None:
    return part / whole if whole else None


def call_rates(records: Sequence[CallRecord]) -> dict[str, dict[str, Any]]:
    """Per entity and overall: calls, errors, parsed, schema-valid, and the two rates.

    ``schema_valid_rate`` is over ALL calls, so an unparseable answer counts against it.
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
    """Share of parsed answers that left each field with no accepted and no proposed tag."""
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


def _first_two_parsed(records: Sequence[CallRecord]) -> dict[tuple[Entity, str], list[CallRecord]]:
    by_item: dict[tuple[Entity, str], list[CallRecord]] = defaultdict(list)
    for record in sorted(records, key=lambda r: r.run):
        if record.parsed and len(by_item[(record.entity, record.key)]) < 2:
            by_item[(record.entity, record.key)].append(record)
    return {key: pair for key, pair in by_item.items() if len(pair) == 2}


def run_agreement(records: Sequence[CallRecord], vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, Any]:
    """Run-to-run agreement per field, over items with two parsed runs.

    ``exact_rate`` is the share of items whose two runs gave the same tag set (two empty
    answers agree). ``mean_jaccard`` averages set overlap over items where at least one run
    answered. ``mean_step_distance`` (scale fields) averages how many scale steps apart the
    two runs were, over items where both runs answered.
    """
    pairs = _first_two_parsed(records)
    out: dict[str, Any] = {}
    for entity in Entity:
        entity_pairs = [pair for (e, _), pair in pairs.items() if e is entity]
        for style_field in vocabulary.fields_for(entity):
            exact = 0
            overlaps: list[float] = []
            steps: list[int] = []
            for first, second in entity_pairs:
                a, b = first.validation.tags(style_field.name), second.validation.tags(style_field.name)
                exact += set(a) == set(b)
                overlap = derive.jaccard(a, b)
                if overlap is not None:
                    overlaps.append(overlap)
                pa = style_field.position(a[0]) if a else None
                pb = style_field.position(b[0]) if b else None
                if pa is not None and pb is not None:
                    steps.append(abs(pa - pb))
            out[_field_key(entity, style_field.name)] = {
                "items": len(entity_pairs),
                "exact_rate": _rate(exact, len(entity_pairs)),
                "mean_jaccard": sum(overlaps) / len(overlaps) if overlaps else None,
                "mean_step_distance": (sum(steps) / len(steps) if steps else None) if style_field.is_scale else None,
            }
    return out


def _first_parsed(records: Sequence[CallRecord], entity: Entity) -> dict[str, CallRecord]:
    out: dict[str, CallRecord] = {}
    for record in sorted(records, key=lambda r: r.run):
        if record.entity is entity and record.parsed:
            out.setdefault(record.key, record)
    return out


def author_comparison(
    items: Sequence[TrialItem],
    records: Sequence[CallRecord],
    vocabulary: Vocabulary = SEED_VOCABULARY,
    share: float = derive.DEFAULT_SHARE,
    min_works: int = derive.DEFAULT_MIN_WORKS,
) -> list[dict[str, Any]]:
    """Derived-from-works versus directly scouted profile, for authors with >= 2 sampled works.

    Each side uses the first parsed run. An author who was not scouted directly (or whose
    scout failed) is still listed, with ``scouted`` and ``fields`` set to None.
    """
    work_results = _first_parsed(records, Entity.WORK)
    scouted = _first_parsed(records, Entity.AUTHOR)
    works_by_author: dict[str, list[str]] = defaultdict(list)
    display: dict[str, str] = {}
    for item in items:
        if item.entity is Entity.WORK and item.key in work_results:
            for author in item.authors:
                works_by_author[author.casefold()].append(item.key)
                display.setdefault(author.casefold(), author)
    scouted_by_fold = {name.casefold(): record for name, record in scouted.items()}

    rows: list[dict[str, Any]] = []
    for folded, titles in sorted(works_by_author.items()):
        if len(titles) < 2:
            continue
        derived = derive.derive_author_profile(
            [work_results[title].validation.accepted for title in titles], vocabulary, share, min_works
        )
        direct = scouted_by_fold.get(folded)
        rows.append(
            {
                "author": display[folded],
                "works": titles,
                "derived": derived,
                "scouted": direct.validation.accepted if direct else None,
                "fields": derive.compare_profiles(derived, direct.validation.accepted, vocabulary) if direct else None,
            }
        )
    return rows


def _mean_abs_diff(rows: Sequence[dict[str, Any]], field_name: str, left: str, right: str) -> float | None:
    diffs = [
        abs(row[left][field_name] - row[right][field_name])
        for row in rows
        if row.get(left) and row.get(right) and row[left][field_name] is not None and row[right][field_name] is not None
    ]
    return sum(diffs) / len(diffs) if diffs else None


def radar_comparison(
    items: Sequence[TrialItem],
    records: Sequence[CallRecord],
    embed: radar.Embedder | None = None,
    include_a: bool = False,
    include_c: bool = False,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> dict[str, Any]:
    """Radar scores per sampled work under A (projection), B (position) and C (calibrated).

    B needs nothing. C embeds the anchors and every scale tag once. A additionally embeds
    each work's old stored text for the eight radar fields. A and C need ``embed``.
    """
    fields = radar.radar_fields(vocabulary)
    work_results = _first_parsed(records, Entity.WORK)
    anchors = radar.embed_anchors(embed) if embed and (include_a or include_c) else None
    calibration = radar.calibrate_scale_positions(embed, anchors, vocabulary) if anchors and include_c else None

    rows: list[dict[str, Any]] = []
    for item in items:
        if item.entity is not Entity.WORK:
            continue
        record = work_results.get(item.key)
        tags = record.validation.accepted if record else {}
        rows.append(
            {
                "work": item.key,
                "a": radar.score_projection(item.current_styles, embed, anchors, vocabulary)
                if anchors and include_a
                else None,
                "b": radar.score_position(tags, vocabulary),
                "c": radar.score_calibrated(tags, calibration, vocabulary) if calibration else None,
            }
        )
    summary = {
        f.name: {
            "axis": f.radar_axis,
            "mean_abs_a_minus_b": _mean_abs_diff(rows, f.name, "a", "b"),
            "mean_abs_b_minus_c": _mean_abs_diff(rows, f.name, "b", "c"),
            "mean_abs_a_minus_c": _mean_abs_diff(rows, f.name, "a", "c"),
            "c_monotonic": radar.is_monotonic(calibration[f.name], f) if calibration else None,
        }
        for f in fields
    }
    scale_table = {
        f.name: [
            {
                "tag": name,
                "b_position": f.position_score(name),
                "c_calibrated": calibration[f.name][name] if calibration else None,
            }
            for name in f.approved_names
        ]
        for f in fields
    }
    return {"scales": scale_table, "summary": summary, "works": rows}


def build_report(
    items: Sequence[TrialItem],
    records: Sequence[CallRecord],
    *,
    grounded: bool,
    runs: int,
    usage: Sequence[dict[str, Any]] | Callable[[], list[dict[str, Any]]] = (),
    embed: radar.Embedder | None = None,
    include_a: bool = False,
    include_c: bool = False,
    share: float = derive.DEFAULT_SHARE,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    seconds: float | None = None,
) -> dict[str, Any]:
    """Assemble every trial measurement into one JSON-serialisable report."""
    by_item: dict[tuple[Entity, str], list[CallRecord]] = defaultdict(list)
    for record in records:
        by_item[(record.entity, record.key)].append(record)
    # Radar first: its embedding calls must land in the usage tally before it is read.
    radar_error: str | None = None
    try:
        radar_section = radar_comparison(items, records, embed, include_a, include_c, vocabulary)
    except Exception as exc:  # noqa: BLE001 — a bad embedding key must not discard paid scout results
        radar_error = f"{type(exc).__name__}: {exc}"
        embed = None
        radar_section = radar_comparison(items, records, None, False, False, vocabulary)
    return {
        "meta": {
            "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "grounded": grounded,
            "runs": runs,
            "backend": os.environ.get("AGENT_BACKEND", "adk"),
            "items": dict(Counter(item.entity.value for item in items)),
            "wall_seconds": seconds,
            "derived_share": share,
            "derived_min_works": derive.DEFAULT_MIN_WORKS,
            "radar_a_included": include_a and embed is not None,
            "radar_c_included": include_c and embed is not None,
            "radar_error": radar_error,
        },
        "usage": list(usage() if callable(usage) else usage),
        "rates": call_rates(records),
        "rejections": rejection_counts(records),
        "empty_fields": empty_field_rates(records, vocabulary),
        "proposed_tags": proposed_tag_counts(records),
        "tag_spread": tag_spread(records, vocabulary),
        "agreement": run_agreement(records, vocabulary),
        "authors": author_comparison(items, records, vocabulary, share),
        "radar": radar_section,
        "items": [
            {
                "entity": item.entity.value,
                "key": item.key,
                "current_styles": item.current_styles,
                "runs": [
                    {
                        "run": r.run,
                        "error": r.error,
                        "parsed": r.parsed,
                        "seconds": round(r.seconds, 2),
                        "raw": r.raw,
                        **r.validation.to_dict(),
                    }
                    for r in by_item[(item.entity, item.key)]
                ],
            }
            for item in items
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


def _render_items(report: dict[str, Any], vocabulary: Vocabulary) -> list[str]:
    lines = ["## Old values next to new tags", ""]
    for item in report["items"]:
        entity = Entity(item["entity"])
        lines.append(f"### {item['entity'].title()}: {item['key']}")
        lines.append("")
        runs = item["runs"]
        header = ["Field", "Stored today", *[f"Run {r['run']}" for r in runs]]
        rows = []
        for style_field in vocabulary.fields_for(entity):
            cells = []
            for r in runs:
                if not r["parsed"]:
                    cells.append(f"(no JSON: {r['error'] or 'unparseable'})")
                    continue
                proposed = [f"{t} (proposed)" for t in r["proposed"].get(style_field.name, [])]
                cells.append(_tags_text([*r["accepted"].get(style_field.name, []), *proposed]))
            rows.append([style_field.name, item["current_styles"].get(style_field.name, "—"), *cells])
        known = {f.name for f in vocabulary.fields_for(entity)}
        rows.extend(
            [f"{name} (dropped field)", text, *["—" for _ in runs]]
            for name, text in item["current_styles"].items()
            if name not in known
        )
        lines.extend(_table(header, rows))
        rejected = [
            f"- Run {r['run']}, `{x['field']}`: {json.dumps(x['value'], ensure_ascii=False)} rejected by **{x['rule']}**"
            for r in runs
            for x in r["rejections"]
        ]
        if rejected:
            lines.extend([*rejected, ""])
    return lines


def render_markdown(report: dict[str, Any], vocabulary: Vocabulary = SEED_VOCABULARY) -> str:
    """Render the report as Markdown for the owner to read."""
    meta = report["meta"]
    lines = [
        "# Style vocabulary trial",
        "",
        f"Generated {meta['generated_at']}. Mode: **{'grounded' if meta['grounded'] else 'ungrounded'}**, "
        f"{meta['runs']} runs per item, backend `{meta['backend']}`. Items: {meta['items']}.",
        "",
        "## Calls and cost",
        "",
    ]
    lines.extend(
        _table(
            ["Entity", "Calls", "Errors", "Parsed", "Schema-valid", "Parse rate", "Schema-valid rate"],
            [
                [
                    name,
                    r["calls"],
                    r["errors"],
                    r["parsed"],
                    r["schema_valid"],
                    _pct(r["parse_rate"]),
                    _pct(r["schema_valid_rate"]),
                ]
                for name, r in report["rates"].items()
            ],
        )
    )
    lines.append("Schema-valid means the answer was a JSON object and the validator rejected nothing in it.")
    lines.append("")
    if report["usage"]:
        lines.extend(
            _table(
                ["Vendor", "Model", "Calls", "Input tokens", "Output tokens"],
                [[u["vendor"], u["model"], u["calls"], u["input_tokens"], u["output_tokens"]] for u in report["usage"]],
            )
        )
        lines.append("Embedding rows count cache misses only, with input tokens estimated as characters ÷ 4.")
    else:
        lines.append("The client reported no token usage.")
    lines.append(f"Wall time: {_num(meta['wall_seconds'])} seconds.")
    lines.append("")

    lines.extend(["## Rejections by rule", ""])
    lines.extend(_table(["Rule", "Count"], list(report["rejections"]["by_rule"].items())) or [])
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
                "Same in both runs",
                "Mean overlap",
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
        f"⚠ marks a field where one tag is on more than {SPREAD_WARNING_SHARE:.0%} of answers. "
        "Mean overlap is the Jaccard overlap of the two runs' tag sets. Empty rate and spread are over parsed answers."
    )
    lines.append("")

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

    lines.extend(["## Author profile: derived from works versus scouted directly", ""])
    lines.append(
        f"Derived = median scale position (lower middle on an even count) and tags on at least "
        f"{meta['derived_share']:.0%} of the author's sampled works (minimum {meta['derived_min_works']})."
    )
    lines.append("")
    if not report["authors"]:
        lines.extend(["No author has two or more sampled works.", ""])
    for author in report["authors"]:
        lines.extend([f"### {author['author']} ({len(author['works'])} works: {'; '.join(author['works'])})", ""])
        if author["fields"] is None:
            lines.extend(
                _table(
                    ["Field", "Derived", "Scouted"],
                    [[f, _tags_text(t), "(not scouted)"] for f, t in author["derived"].items()],
                )
            )
            continue
        lines.extend(
            _table(
                ["Field", "Derived", "Scouted", "Same", "Steps apart / overlap"],
                [
                    [
                        f,
                        _tags_text(row["derived"]),
                        _tags_text(row["scouted"]),
                        "yes" if row["match"] else "no",
                        _num(row.get("step_distance", row.get("jaccard"))),
                    ]
                    for f, row in author["fields"].items()
                ],
            )
        )

    radar_section = report["radar"]
    lines.extend(["## Radar scoring: A (projection of old text), B (scale position), C (calibrated tag)", ""])
    if meta["radar_error"]:
        lines.append(f"Embedding failed, so only B is shown: {meta['radar_error']}")
    if not meta["radar_a_included"]:
        lines.append("A was not computed (run with `--radar-a`).")
    if not meta["radar_c_included"]:
        lines.append("C was not computed (run without `--no-radar-c`).")
    lines.append("")
    lines.extend(
        _table(
            [
                "Field",
                "Scale, low → high: tag (B / C)",
                "C keeps the scale order",
                "Mean |A−B|",
                "Mean |B−C|",
                "Mean |A−C|",
            ],
            [
                [
                    name,
                    " · ".join(
                        f"{t['tag']} ({_num(t['b_position'])} / {_num(t['c_calibrated'])})"
                        for t in radar_section["scales"][name]
                    ),
                    {True: "yes", False: "NO", None: "n/a"}[s["c_monotonic"]],
                    _num(s["mean_abs_a_minus_b"]),
                    _num(s["mean_abs_b_minus_c"]),
                    _num(s["mean_abs_a_minus_c"]),
                ]
                for name, s in radar_section["summary"].items()
            ],
        )
    )
    field_names = list(radar_section["summary"])
    lines.extend(
        _table(
            ["Work", *[f"{name} A / B / C" for name in field_names]],
            [
                [
                    row["work"],
                    *[" / ".join(_num((row[m] or {}).get(name)) for m in ("a", "b", "c")) for name in field_names],
                ]
                for row in radar_section["works"]
            ],
        )
    )
    lines.extend(_render_items(report, vocabulary))
    return "\n".join(lines).rstrip() + "\n"


# --- command line ---


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Trial the style vocabulary on a sample. Reads a JSON file, calls the scout, writes a report. "
        "Writes to no database."
    )
    parser.add_argument("input", type=Path, help="JSON file: {works: [...], authors: [...], narrators: [...]}")
    parser.add_argument("--out-dir", type=Path, default=Path("style_trial_out"), help="where to write the report")
    parser.add_argument("--runs", type=int, default=2, help="scout calls per item (default 2, to measure stability)")
    parser.add_argument("--limit", type=int, default=None, help="cap works, authors and narrators at this many each")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--grounded", dest="grounded", action="store_true", default=True, help="scout with web search (default)"
    )
    mode.add_argument("--ungrounded", dest="grounded", action="store_false", help="scout from model knowledge only")
    parser.add_argument(
        "--dry-run", action="store_true", help="make no API calls; print the call plan and sample prompts"
    )
    parser.add_argument("--radar-a", action="store_true", help="also embed each work's old text for radar option A")
    parser.add_argument(
        "--no-radar-c", dest="radar_c", action="store_false", help="skip calibrating scale tags (option C)"
    )
    parser.add_argument("--workers", type=int, default=4, help="concurrent scout calls")
    parser.add_argument(
        "--share", type=float, default=derive.DEFAULT_SHARE, help="share of works for a derived author tag"
    )
    return parser.parse_args(argv)


def _embedding_plan(items: Sequence[TrialItem], include_a: bool, include_c: bool) -> int:
    fields = radar.radar_fields()
    anchors = 2 * len(fields) if include_a or include_c else 0
    tags = sum(len(f.approved_names) for f in fields) if include_c else 0
    old = (
        sum(
            bool((i.current_styles.get(f.name) or "").strip()) for i in items if i.entity is Entity.WORK for f in fields
        )
        if include_a
        else 0
    )
    return anchors + tags + old


def _default_scout() -> VocabScout:
    from agentic_librarian.scouts.metadata_scout import StyleScout

    return StyleScout()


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
        embedder_factory: Builds the embedder. Only called when option A or C is computed.

    Returns:
        Process exit code.
    """
    args = _parse_args(argv)
    items = load_items(json.loads(args.input.read_text(encoding="utf-8")), args.limit)
    counts = Counter(item.entity.value for item in items)
    scout_calls = len(items) * args.runs
    embed_calls = _embedding_plan(items, args.radar_a, args.radar_c)
    mode = "grounded" if args.grounded else "ungrounded"
    print(
        f"Items: {dict(counts)}. Scout calls: {scout_calls} ({mode}, {args.runs} per item). Embedding calls: up to {embed_calls}."
    )

    if args.dry_run:
        seen: set[Entity] = set()
        for item in items:
            if item.entity not in seen:
                seen.add(item.entity)
                print(f"\n--- sample {item.entity.value} prompt ({item.key}) ---\n{item.prompt()}")
        print("Dry run: no API calls made, nothing written.")
        return 0

    started = time.monotonic()
    with capture_usage() as usage:
        records = run_trial(items, scout_factory(), args.runs, args.grounded, args.workers)
        embed = embedder_factory() if (args.radar_a or args.radar_c) else None
        report = build_report(
            items,
            records,
            grounded=args.grounded,
            runs=args.runs,
            usage=usage.to_list,
            embed=embed,
            include_a=args.radar_a,
            include_c=args.radar_c,
            share=args.share,
            seconds=round(time.monotonic() - started, 1),
        )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    # A paid run must never overwrite an earlier one: stamp the name, and open with "x" so
    # two runs landing in the same second fail loudly instead of replacing a report.
    stem = f"style_trial_{mode}_{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    for suffix, body in ((".json", json.dumps(report, indent=2, ensure_ascii=False)), (".md", render_markdown(report))):
        with (args.out_dir / f"{stem}{suffix}").open("x", encoding="utf-8") as handle:
            handle.write(body)
    print(f"Wrote {args.out_dir / (stem + '.md')} and {args.out_dir / (stem + '.json')}")
    return 0
