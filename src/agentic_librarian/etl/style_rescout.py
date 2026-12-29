"""Re-scout the catalog's style tags under a budget (GH #72, #82; ADR-078).

The evidence scout (`style_vocab/pipeline.py`) costs money: one grounded research call per
subject, billed per web search, and up to seven ungrounded calls. This tool runs it over
existing works, authors, narrators and audiobook editions the way an operator can approve:
plan, read the report, apply exactly that report, in as many budgeted runs as it takes.

SCHEMA: this tool runs against the schema AFTER migration `b8c9d0e1f2a3` (ADR-079; the
style tables came with `a7b8c9d0e1f2`, PR #205). It is not a migration gate, so there is no
earlier state it has to tolerate (CLAUDE.md rule 11): its stores write
`style_scout_records.prompt_versions` through `style_vocab/service.py` and its coverage
reads that column. Every selection statement names its columns.

Plan (dry run, read-only, no model call). An entity is selected for one of these reasons,
each a fact stored in a NOT NULL column or the absence of a row, never a guess:

    never_scouted  it has no `style_scout_records` row
    failed_due     it is not well tagged, its latest attempt failed outright (the search
                   did not fire, or the scout raised) and that was more than the
                   failed-search interval ago
    thin_due       its record says `thin` and its last attempt is older than the thin
                   interval (shorter for a work first published recently). A re-scout that
                   found too little evidence again counts here, not as failed: reviews do
                   not appear within a week
    explicit       it is named in an `--ids` file

and, only when asked for with `--reasons thin_older_prompt` (never by default, never in the
sweep):

    thin_older_prompt  its record says `thin` and the version of its research prompt that
                   produced it (`prompt_versions`, ADR-079) is below this checkout's, or was
                   not recorded. For a re-scout after a research prompt changes (GH #214):
                   it ignores the thin interval but keeps the failed-search backoff (an
                   entity whose latest attempt failed outright within the failed-search
                   interval is not listed), and an entity re-scouted with the new prompt no
                   longer qualifies, so a second plan does not pay for it again.
                   Residual: an entity that held tags and whose new-prompt attempt found too
                   little evidence keeps its old record (the service keeps the previous
                   tags and notes only the failure), so it still names the older version
                   and a later plan lists it again; the plan is reviewed before any call.

A structural reason that was asked for wins over `thin_older_prompt`. An entity that is
tagged and not thin is never due, whatever its latest attempt did.

Works with no author, authors with no book, narrators with no recording and editions that
are not audiobooks are never selected: there is nothing to scout them by. The report lists
every selected entity by kind and id with its reason, the worst-case and typical call
counts by phase, and a cost estimate whose assumptions are printed beside it.

Apply consumes exactly a reviewed report:

* It refuses a report whose entity list does not match its own hash (an edited report).
* Reports are local files or Cloud Storage objects (``gs://bucket/object``, `report_store`),
  with the same semantics: a plan never overwrites a report, and an apply reads the exact
  bytes. The dry run prints the report's SHA-256; ``--expect-report-sha256`` (or
  ``STYLE_RESCOUT_EXPECT_REPORT_SHA256``) makes an apply refuse any other file, which is how
  a Cloud Run job with a fixed report path consumes only what the owner approved
  (``--require-report-sha256`` refuses when no pin is set). Apply writes nothing back to the
  report: its progress is the scout records, below.
* An entity that no longer exists, or an edition that is no longer an audiobook, is
  SKIPPED AND REPORTED, not refused. A run takes hours across live traffic and the merge
  tools, so entities will vanish between plan and apply; a vanished entity cannot be
  scouted, costs nothing, and nothing wrong can be written for it. Refusing would force a
  new plan and a new review for the unchanged remainder.
* Budgets: `--max-calls` and `--max-grounded-calls` are required. Before a subject starts,
  its worst case (every research retry, every classify run, the probe and memory) is
  reserved; a subject that does not fit is not started. The run stops cleanly and prints
  what remains. The budgets count CALLS. Search grounding is billed per search QUERY on
  current models, and one call runs several; the report's estimate says how many it
  assumed and the run prints how many the provider reported (an undercount, per the
  provider's own documentation).
* Resumable: progress is the per-entity scout record. An entity whose record shows an
  attempt at or after the report's `generated_at` is done; re-running the same report
  skips it. A run killed mid-entity loses that one entity's calls and nothing else, because
  an entity is stored in one transaction or not at all.
* A provider outage (rate limit, quota or credit exhaustion, server errors, a rejected
  key, timeouts) stops the run instead of spending on the next subject. A transient one is
  retried once after a pause; a rejected key is not retried. Subjects cut off by an outage
  keep no record, so the next run of the same report picks them up.
* One apply at a time: the run holds a session-level advisory lock, and a second apply
  against the same database refuses. Residual: the lock lives on one idle connection; if
  that connection drops, a second operator could start, and the cost is duplicate scouts
  (stores are still serialized per entity by the service).
* No database session is open during a model call, each entity is stored in its own short
  transaction (the service's rule: one `store_scout` per transaction), and an entity that
  live enrichment scouted since the report is skipped at the moment its turn comes.

After a run it recomputes the blended profile of every author it touched and prints
coverage: fields from evidence, from memory and empty, thin counts, proposed tags, and for
each kind how many records each version of its research prompt produced (ADR-079). The
report records the prompt versions the checkout would send; each stored record names the
versions its own scout used.

`--sweep` is the thin-book sweep: plan the entities that are due (failed_due, thin_due),
write the report, and apply it at once under the same budgets. It is the one mode with no
human between plan and apply, for a scheduled job; the selection is the structural one
above and the budgets bound it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import Select, exists, func, select, text
from sqlalchemy.orm import Session

from agentic_librarian.core.provider_errors import status_code_of
from agentic_librarian.db.models import (
    Author,
    Edition,
    Narrator,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    edition_narrators,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.scouts.grounded_llm import RECORD_ABSENT, RECORD_EMPTY
from agentic_librarian.series.stored_title import series_names
from agentic_librarian.style_vocab import merge, pipeline, prompt_store, research, service, settings
from agentic_librarian.style_vocab.pipeline import (
    CLASSIFY,
    MEMORY,
    PROBE,
    RESEARCH,
    WORST_CASE_CALLS,
    WORST_CASE_GROUNDED_CALLS,
    CallCounts,
    ProviderOutageError,
    ScoutFailedError,
    Subject,
    VocabScout,
)
from agentic_librarian.style_vocab.research import SEARCH_DID_NOT_FIRE, MissedSearch
from agentic_librarian.style_vocab.vocabulary import Entity

TOOL_NAME = "style-rescout-72"
FORMAT_VERSION = 1

AUTHOR_ROLE = "Author"
AUDIOBOOK = "audiobook"

KINDS: dict[str, Entity] = {
    "works": Entity.WORK,
    "authors": Entity.AUTHOR,
    "editions": Entity.EDITION,
    "narrators": Entity.NARRATOR,
}
_KIND_OF = {entity: kind for kind, entity in KINDS.items()}
_SINGULAR = {"work": "works", "author": "authors", "edition": "editions", "narrator": "narrators"}

NEVER_SCOUTED = "never_scouted"
FAILED_DUE = "failed_due"
THIN_DUE = "thin_due"
EXPLICIT = "explicit"
THIN_OLDER_PROMPT = "thin_older_prompt"
STRUCTURAL_REASONS = (NEVER_SCOUTED, FAILED_DUE, THIN_DUE)
SWEEP_REASONS = (FAILED_DUE, THIN_DUE)
# What `--reasons` accepts; its default stays STRUCTURAL_REASONS.
PLAN_REASONS = (*STRUCTURAL_REASONS, THIN_OLDER_PROMPT)
REASONS = (*PLAN_REASONS, EXPLICIT)

_RECORD_COLUMN = {
    Entity.WORK: StyleScoutRecord.work_id,
    Entity.AUTHOR: StyleScoutRecord.author_id,
    Entity.NARRATOR: StyleScoutRecord.narrator_id,
    Entity.EDITION: StyleScoutRecord.edition_id,
}

# Session-level, held for a whole apply run on its own connection. Its own namespace (the
# others: 72 style-tag stores, 137 legacy styles, 163 presentations): in the service's 72 a
# 32-bit hashtext collision with one entity's key would make that entity's every store wait
# for the whole run.
APPLY_LOCK_NAMESPACE = 173
APPLY_LOCK = text("SELECT pg_try_advisory_lock(:namespace, hashtext('style-rescout-apply'))")
APPLY_UNLOCK = text("SELECT pg_advisory_unlock(:namespace, hashtext('style-rescout-apply'))")

DEFAULT_CONCURRENCY = 2
DEFAULT_MIN_INTERVAL_SECONDS = 1.0
DEFAULT_OUTAGE_PAUSE_SECONDS = 60.0
# How many times a run pauses and resumes after a transient outage with no success between.
OUTAGE_RETRIES = 1


class RescoutRefusedError(Exception):
    """The tool stopped without scouting anything; the message says why."""


class ReportError(RescoutRefusedError):
    """The report file is not a report this tool wrote, or was edited."""


# --- selection (pure) -------------------------------------------------------------------------------


def _failed_outright(reason: str | None) -> bool:
    """A search that did not fire, or a scout that raised (any reason that is not one of the
    evidence shortfalls a normal scout ends with)."""
    return reason == SEARCH_DID_NOT_FIRE or (reason is not None and reason not in pipeline.EVIDENCE_SHORTFALLS)


@dataclass(frozen=True)
class RecordState:
    """The columns of a scout record the selection reads."""

    scouted_at: datetime
    outcome: str
    outcome_reason: str | None
    thin: bool
    last_failed_at: datetime | None
    last_failure_reason: str | None = None
    # The version of the kind's research prompt the stored scout used; None when unrecorded.
    research_version: int | None = None

    @property
    def last_attempt(self) -> datetime:
        """When the entity was last scouted, successfully or not."""
        return max(self.scouted_at, self.last_failed_at) if self.last_failed_at else self.scouted_at

    @property
    def latest_failed(self) -> bool:
        """The latest attempt failed outright: a search that did not fire, or a scout that raised.

        A re-scout that merely found too little evidence ("not verified", "no sources") is
        not a failure in this sense: more reviews will not appear within a week, so such an
        entity waits the thin interval like any other thin one.
        """
        if self.last_failed_at is not None and self.last_failed_at >= self.scouted_at:
            return _failed_outright(self.last_failure_reason)
        return self.outcome != service.TAGGED and _failed_outright(self.outcome_reason)

    @property
    def well_tagged(self) -> bool:
        """Tagged and not thin: nothing to gain from scouting it again on a schedule."""
        return self.outcome == service.TAGGED and not self.thin


@dataclass(frozen=True)
class Candidate:
    """One scoutable entity as the plan sees it."""

    kind: str
    id: UUID
    label: str
    record: RecordState | None
    recent: bool = False


def due_reason(
    record: RecordState | None, *, now: datetime, intervals: settings.Intervals, recent: bool = False
) -> str | None:
    """Why an entity is due a scout, or None when it is not.

    Args:
        record: Its scout record's state; None when it has none.
        now: The time the plan is made.
        intervals: The configured intervals.
        recent: A work first published within the recent-work window.

    Returns:
        ``never_scouted``, ``failed_due``, ``thin_due`` or None.
    """
    if record is None:
        return NEVER_SCOUTED
    age = now - record.last_attempt
    if record.well_tagged:
        # Includes one whose latest re-scout (asked for by id) failed: its tags stand.
        return None
    if record.latest_failed:
        return FAILED_DUE if age >= timedelta(days=intervals.search_failed_days) else None
    if record.thin:
        days = intervals.thin_recent_days if recent else intervals.thin_older_days
        return THIN_DUE if age >= timedelta(days=days) else None
    return None


def thin_with_older_prompt(
    record: RecordState | None, current_version: int, *, now: datetime, intervals: settings.Intervals
) -> bool:
    """Thin, and produced by a research prompt older than ``current_version`` (or by an
    unrecorded one). Never scouted is not this: it has no prompt to be older.

    The thin interval is ignored, but the failed-search backoff is not: an entity whose
    latest attempt failed outright (a search that did not fire, or a scout that raised) less
    than ``search_failed_days`` ago is not listed, so a prompt change does not override the
    pause after a provider outage or a missed search.
    """
    if record is None or not record.thin:
        return False
    if record.latest_failed and now - record.last_attempt < timedelta(days=intervals.search_failed_days):
        return False
    return record.research_version is None or record.research_version < current_version


def current_research_versions() -> dict[str, int]:
    """This checkout's research prompt version for each kind."""
    return {kind: prompt_store.load(research.RESEARCH_PROMPTS[entity]).version for kind, entity in KINDS.items()}


@dataclass(frozen=True)
class PlannedEntity:
    """One entity the report names."""

    kind: str
    id: str
    reason: str
    label: str = ""

    @property
    def entity(self) -> Entity:
        return KINDS[self.kind]

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.id}"


def _interleave(by_kind: dict[str, list[PlannedEntity]]) -> list[PlannedEntity]:
    """Round-robin across kinds, so a limited plan is a mix and not the first kind only."""
    queues = [list(by_kind.get(kind, ())) for kind in KINDS]
    out: list[PlannedEntity] = []
    index = 0
    while any(queues):
        queue = queues[index % len(queues)]
        if queue:
            out.append(queue.pop(0))
        index += 1
    return out


def select_entities(
    candidates: Iterable[Candidate],
    *,
    now: datetime,
    intervals: settings.Intervals,
    only: Sequence[str] = tuple(KINDS),
    reasons: Sequence[str] = STRUCTURAL_REASONS,
    explicit: Sequence[tuple[str, UUID]] | None = None,
    limit: int | None = None,
    research_versions: Mapping[str, int] | None = None,
) -> list[PlannedEntity]:
    """Decide what a plan lists. No database access (beyond reading the prompt files).

    Args:
        candidates: Every scoutable entity.
        now: The time the plan is made.
        intervals: The configured intervals.
        only: Kinds to include.
        reasons: Reasons to include (ignored for an explicit list).
        explicit: When given, exactly these (kind, id) pairs are selected, whatever their
            record says.
        limit: At most this many in all, taken round-robin across kinds in id order.
        research_versions: The current research prompt version per kind, for
            ``thin_older_prompt``; defaults to this checkout's files.

    Returns:
        The selected entities, in the order apply will take them.

    Raises:
        RescoutRefusedError: An explicit id is not a scoutable entity of that kind.
    """
    by_key = {(c.kind, c.id): c for c in candidates}
    by_kind: dict[str, list[PlannedEntity]] = {kind: [] for kind in KINDS}
    if explicit is not None:
        unknown = [f"{kind}:{entity_id}" for kind, entity_id in explicit if (kind, entity_id) not in by_key]
        if unknown:
            raise RescoutRefusedError(
                "these ids are not scoutable entities of the kind given (missing, a work with no author, "
                "an author with no book, a narrator with no recording, or an edition that is not an "
                "audiobook): " + ", ".join(sorted(unknown))
            )
        for kind, entity_id in dict.fromkeys(explicit):
            if kind in only:
                candidate = by_key[(kind, entity_id)]
                by_kind[kind].append(PlannedEntity(kind, str(entity_id), EXPLICIT, candidate.label))
    else:
        current = research_versions if research_versions is not None else current_research_versions()
        for candidate in by_key.values():
            if candidate.kind not in only:
                continue
            reason = due_reason(candidate.record, now=now, intervals=intervals, recent=candidate.recent)
            if (
                reason not in reasons
                and THIN_OLDER_PROMPT in reasons
                and thin_with_older_prompt(candidate.record, current[candidate.kind], now=now, intervals=intervals)
            ):
                reason = THIN_OLDER_PROMPT
            if reason in reasons:
                by_kind[candidate.kind].append(
                    PlannedEntity(candidate.kind, str(candidate.id), reason, candidate.label)
                )
    for entities in by_kind.values():
        entities.sort(key=lambda e: e.id)
    ordered = _interleave(by_kind)
    return ordered if limit is None else ordered[: max(0, limit)]


# --- estimate ---------------------------------------------------------------------------------------


def estimate(count: int, cost: settings.CostAssumptions) -> dict[str, Any]:
    """Calls and cost of scouting ``count`` entities. The cost figures are ASSUMPTIONS
    multiplied out (`settings.CostAssumptions`), not measurements.

    Returns:
        Worst-case and typical calls by phase; the billed grounding units assumed (grounded
        prompts on Gemini 2.5, search queries on Gemini 3 and newer); dollars with no free
        allowance and with one free period's allowance unused; and how many free periods
        (days or months) the units would take if nothing else used the allowance.
    """
    worst = {
        RESEARCH: count * WORST_CASE_GROUNDED_CALLS,
        CLASSIFY: count * merge.CLASSIFY_RUNS,
        PROBE: count,
        MEMORY: count,
    }
    typical = {RESEARCH: count, CLASSIFY: count * merge.CLASSIFY_RUNS, PROBE: count, MEMORY: count}

    def dollars(calls: dict[str, int]) -> dict[str, Any]:
        per_call = 1.0 if cost.grounding_unit == settings.PROMPT else cost.queries_per_research_call
        units = calls[RESEARCH] * per_call
        ungrounded = calls[CLASSIFY] + calls[PROBE] + calls[MEMORY]
        tokens = (
            calls[RESEARCH]
            * (
                cost.research_input_tokens * cost.research_input_per_million
                + cost.research_output_tokens * cost.research_output_per_million
            )
            + ungrounded
            * (
                cost.classify_input_tokens * cost.classify_input_per_million
                + cost.classify_output_tokens * cost.classify_output_per_million
            )
        ) / 1_000_000
        grounding_full = units * cost.grounding_price_per_1000 / 1000
        grounding_after_free = max(0.0, units - cost.grounding_free_units) * cost.grounding_price_per_1000 / 1000
        free = cost.grounding_free_units
        return {
            "grounding_unit": cost.grounding_unit,
            "billed_grounding_units_assumed": round(units, 1),
            "tokens_usd": round(tokens, 2),
            "grounding_usd_no_free_allowance": round(grounding_full, 2),
            "grounding_usd_after_one_free_period": round(grounding_after_free, 2),
            "free_periods_to_cover": math.ceil(units / free) if free else None,
            "free_period": cost.grounding_free_period,
            "total_usd_no_free_allowance": round(tokens + grounding_full, 2),
            "total_usd_after_one_free_period": round(tokens + grounding_after_free, 2),
        }

    return {
        "entities": count,
        "worst_case": {
            "calls_by_phase": worst,
            "calls": count * WORST_CASE_CALLS,
            "grounded_calls": worst[RESEARCH],
            **dollars(worst),
        },
        "typical": {
            "calls_by_phase": typical,
            "calls": sum(typical.values()),
            "grounded_calls": typical[RESEARCH],
            **dollars(typical),
        },
        "assumptions": {
            "note": "assumed prices and sizes, not measurements; the pilot batch's printed usage replaces them",
            **{name: getattr(cost, name) for name in cost.__dataclass_fields__},
        },
    }


# --- report -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact: everything an apply may scout."""

    generated_at: str
    database: str
    entities: tuple[PlannedEntity, ...]
    selection: dict[str, Any] = field(default_factory=dict)

    @property
    def generated(self) -> datetime:
        return datetime.fromisoformat(self.generated_at)


def entities_sha256(entities: Sequence[PlannedEntity]) -> str:
    """SHA-256 over the (kind, id, reason) of every entity, in order."""
    canonical = json.dumps([[e.kind, e.id, e.reason] for e in entities], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def summarize(entities: Sequence[PlannedEntity]) -> dict[str, Any]:
    """Counts by kind and by reason."""
    by_kind = Counter(e.kind for e in entities)
    by_reason = Counter(e.reason for e in entities)
    return {
        "entities": len(entities),
        "by_kind": {kind: by_kind.get(kind, 0) for kind in KINDS},
        "by_reason": {reason: by_reason.get(reason, 0) for reason in REASONS},
    }


def serialize_report(report: Report, cost: settings.CostAssumptions | None = None) -> str:
    """Render the report as the JSON file an operator reviews and `--apply` reads back."""
    stated = settings.intervals()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": report.generated_at,
        "database": report.database,
        "selection": report.selection,
        "settings": {
            "research_model": settings.research_model(),
            "classify_model": settings.classify_model(),
            "intervals": {name: getattr(stated, name) for name in stated.__dataclass_fields__},
            # What this checkout would send; each stored record names what it actually used.
            "prompt_versions": prompt_store.current_versions(),
        },
        "summary": summarize(report.entities),
        "estimate": estimate(len(report.entities), cost or settings.cost_assumptions()),
        "entities_sha256": entities_sha256(report.entities),
        "entities": [{"kind": e.kind, "id": e.id, "reason": e.reason, "label": e.label} for e in report.entities],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: The text is not a report from this tool, an entity is malformed or
            listed twice, or the entity list does not match the recorded hash or count.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a style re-scout report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (("generated_at", str), ("database", str), ("entities", list), ("summary", dict)):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    try:
        generated = datetime.fromisoformat(payload["generated_at"])
    except ValueError as error:
        raise ReportError(f"generated_at is not a timestamp: {payload['generated_at']!r}") from error
    if generated.tzinfo is None:
        raise ReportError("generated_at carries no time zone")

    entities = []
    for index, raw in enumerate(payload["entities"]):
        if not isinstance(raw, dict):
            raise ReportError(f"entity {index} is not an object")
        kind, entity_id, reason = raw.get("kind"), raw.get("id"), raw.get("reason")
        if kind not in KINDS:
            raise ReportError(f"entity {index} has an unknown kind {kind!r}")
        if reason not in REASONS:
            raise ReportError(f"entity {index} has an unknown reason {reason!r}")
        try:
            canonical = str(UUID(entity_id))
        except (ValueError, TypeError, AttributeError) as error:
            raise ReportError(f"entity {index} id is not a UUID: {entity_id!r}") from error
        if canonical != entity_id:
            raise ReportError(f"entity {index} id is not a canonical UUID: {entity_id!r}")
        label = raw.get("label")
        entities.append(PlannedEntity(kind, entity_id, reason, label if isinstance(label, str) else ""))
    repeated = sorted(key for key, count in Counter(e.key for e in entities).items() if count > 1)
    if repeated:
        raise ReportError(f"entities listed more than once: {', '.join(repeated)}")
    if payload["summary"].get("entities") != len(entities):
        raise ReportError(
            f"summary.entities is {payload['summary'].get('entities')!r} but the report lists {len(entities)}"
        )
    if payload.get("entities_sha256") != entities_sha256(entities):
        raise ReportError(
            "the entity list does not match the report's own hash: the report was edited after it was "
            "written. Run a new dry run and review that report."
        )
    selection = payload.get("selection")
    return Report(
        generated_at=payload["generated_at"],
        database=payload["database"],
        entities=tuple(entities),
        selection=selection if isinstance(selection, dict) else {},
    )


def format_plan_summary(report: Report, cost: settings.CostAssumptions | None = None) -> str:
    """The dry run's printed summary."""
    summary = summarize(report.entities)
    figures = estimate(len(report.entities), cost or settings.cost_assumptions())
    worst, typical = figures["worst_case"], figures["typical"]
    lines = [
        "Style re-scout - dry run (nothing was scouted, no model call was made)",
        f"Database: {report.database}",
        f"Generated at: {report.generated_at}",
        f"Research model: {settings.research_model()}   Classify model: {settings.classify_model()}",
        "Prompt versions: "
        + ", ".join(f"{name} v{version}" for name, version in prompt_store.current_versions().items()),
        f"Entities selected: {summary['entities']}",
    ]
    lines.extend(f"  {kind}: {count}" for kind, count in summary["by_kind"].items())
    lines.append("By reason:")
    lines.extend(f"  {reason}: {count}" for reason, count in summary["by_reason"].items() if count)
    lines.extend(
        [
            f"Calls, worst case: {worst['calls']} ({worst['grounded_calls']} grounded)  by phase {worst['calls_by_phase']}",
            f"Calls, typical:    {typical['calls']} ({typical['grounded_calls']} grounded)  by phase {typical['calls_by_phase']}",
            "Estimated cost (ASSUMED prices and sizes; see 'estimate.assumptions' in the report):",
            f"  grounding is billed per {typical['grounding_unit']}; the free allowance is per "
            f"{typical['free_period']} and shared with production enrichment",
            f"  typical:    ${typical['total_usd_no_free_allowance']:.2f} with no free grounding, "
            f"${typical['total_usd_after_one_free_period']:.2f} if one {typical['free_period']}'s allowance is unused "
            f"({typical['billed_grounding_units_assumed']:.0f} billed {typical['grounding_unit']}s assumed; "
            f"{typical['free_periods_to_cover']} {typical['free_period']}(s) of allowance)",
            f"  worst case: ${worst['total_usd_no_free_allowance']:.2f} with no free grounding "
            f"({worst['billed_grounding_units_assumed']:.0f} billed {worst['grounding_unit']}s assumed)",
        ]
    )
    return "\n".join(lines)


# --- database: plan ---------------------------------------------------------------------------------

_RECORD_COLUMNS = (
    StyleScoutRecord.scouted_at,
    StyleScoutRecord.outcome,
    StyleScoutRecord.outcome_reason,
    StyleScoutRecord.thin,
    StyleScoutRecord.last_failed_at,
    StyleScoutRecord.last_failure_reason,
)


def parse_research_version(value: str | None) -> int | None:
    """A stored ``prompt_versions`` value as a positive integer; None when absent or not one."""
    return int(value) if value is not None and value.isdigit() and int(value) > 0 else None


def _research_version_column(entity: Entity):
    return StyleScoutRecord.prompt_versions[research.RESEARCH_PROMPTS[entity]].astext.label("research_version")


def _record_state(row) -> RecordState | None:
    if row.scouted_at is None:
        return None
    return RecordState(
        row.scouted_at,
        row.outcome,
        row.outcome_reason,
        row.thin,
        row.last_failed_at,
        row.last_failure_reason,
        parse_research_version(row.research_version),
    )


def _has_author():
    return exists().where(WorkContributor.work_id == Work.id, WorkContributor.role == AUTHOR_ROLE)


def candidate_statements() -> dict[str, Any]:
    """One statement per kind: every scoutable entity with its scout record's state."""
    return {
        "works": select(
            Work.id,
            Work.title.label("label"),
            Work.original_publication_year.label("year"),
            *_RECORD_COLUMNS,
            _research_version_column(Entity.WORK),
        )
        .outerjoin(StyleScoutRecord, StyleScoutRecord.work_id == Work.id)
        .where(_has_author()),
        "authors": select(
            Author.id, Author.name.label("label"), *_RECORD_COLUMNS, _research_version_column(Entity.AUTHOR)
        )
        .outerjoin(StyleScoutRecord, StyleScoutRecord.author_id == Author.id)
        .where(exists().where(WorkContributor.author_id == Author.id, WorkContributor.role == AUTHOR_ROLE)),
        "editions": select(
            Edition.id,
            Work.title.label("label"),
            Work.original_publication_year.label("year"),
            *_RECORD_COLUMNS,
            _research_version_column(Entity.EDITION),
        )
        .join(Work, Work.id == Edition.work_id)
        .outerjoin(StyleScoutRecord, StyleScoutRecord.edition_id == Edition.id)
        .where(Edition.format == AUDIOBOOK, _has_author()),
        "narrators": select(
            Narrator.id, Narrator.name.label("label"), *_RECORD_COLUMNS, _research_version_column(Entity.NARRATOR)
        )
        .outerjoin(StyleScoutRecord, StyleScoutRecord.narrator_id == Narrator.id)
        .where(exists().where(edition_narrators.c.narrator_id == Narrator.id)),
    }


def load_candidates(session: Session, *, now: datetime, intervals: settings.Intervals) -> list[Candidate]:
    """Every scoutable entity in the catalog. Read-only."""
    out: list[Candidate] = []
    newest = now.year - intervals.recent_work_years
    for kind, statement in candidate_statements().items():
        for row in session.execute(statement):
            year = getattr(row, "year", None)
            out.append(
                Candidate(kind, row.id, row.label or "", _record_state(row), recent=year is not None and year >= newest)
            )
    return out


def database_label(engine) -> str:
    """Host, port and database name: no user name or password.

    A Unix-socket URL (Cloud Run's Cloud SQL connection: no host, ``?host=/cloudsql/<instance>``)
    is labelled by its socket directory, which names the instance.
    """
    url = engine.url
    if url.host is None:
        socket = url.query.get("host")
        if isinstance(socket, tuple):
            socket = socket[0] if socket else None
        if socket:
            return f"{socket}/{url.database}"
    return f"{url.host}:{url.port}/{url.database}"


def parse_ids_file(ids_text: str) -> list[tuple[str, UUID]]:
    """Read an explicit id list: one ``kind:uuid`` per line; blank lines and # comments ignored.

    Raises:
        RescoutRefusedError: A line is not ``kind:uuid`` with a known kind.
    """
    out: list[tuple[str, UUID]] = []
    for number, raw in enumerate(ids_text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        kind, _, value = line.partition(":")
        kind = _SINGULAR.get(kind.strip().lower(), kind.strip().lower())
        try:
            entity_id = UUID(value.strip())
        except ValueError as error:
            raise RescoutRefusedError(f"ids file line {number} is not kind:uuid: {raw!r}") from error
        if kind not in KINDS:
            raise RescoutRefusedError(f"ids file line {number} has an unknown kind: {raw!r}")
        out.append((kind, entity_id))
    return out


def build_report(
    db_manager: DatabaseManager,
    *,
    now: datetime,
    only: Sequence[str] = tuple(KINDS),
    reasons: Sequence[str] = STRUCTURAL_REASONS,
    explicit: Sequence[tuple[str, UUID]] | None = None,
    limit: int | None = None,
) -> Report:
    """Plan: select what to scout. Read-only, no model call.

    Returns:
        The report to write and review.
    """
    stated = settings.intervals()
    with db_manager.get_session() as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        candidates = load_candidates(session, now=now, intervals=stated)
    entities = select_entities(
        candidates, now=now, intervals=stated, only=only, reasons=reasons, explicit=explicit, limit=limit
    )
    selection = {
        "only": list(only),
        "reasons": [EXPLICIT] if explicit is not None else list(reasons),
        "limit": limit,
        "explicit_ids": explicit is not None,
    }
    return Report(now.isoformat(), database_label(db_manager.engine), tuple(entities), selection)


# --- database: apply --------------------------------------------------------------------------------


@dataclass
class Budget:
    """Call budgets. A subject's worst case is reserved before it starts and released,
    less what it used, when it ends, so the totals can never pass the maximums."""

    max_calls: int
    max_grounded_calls: int
    used_calls: int = 0
    used_grounded: int = 0
    in_flight: int = 0

    def can_start(self) -> bool:
        reserved = self.in_flight + 1
        return (
            self.used_calls + reserved * WORST_CASE_CALLS <= self.max_calls
            and self.used_grounded + reserved * WORST_CASE_GROUNDED_CALLS <= self.max_grounded_calls
        )

    def start(self) -> None:
        self.in_flight += 1

    def finish(self, calls: CallCounts) -> None:
        self.in_flight -= 1
        self.used_calls += calls.total
        self.used_grounded += calls.grounded


SCOUTED = "scouted"
FAILED = "failed"
ALREADY_DONE = "already_done"
MISSING = "missing"
OUTAGE = "outage"


@dataclass
class EntityOutcome:
    """What happened to one entity in a run."""

    entity: PlannedEntity
    status: str
    detail: str = ""
    calls: CallCounts = field(default_factory=CallCounts)
    stored: service.StoreResult | None = None
    transient: bool = True
    authors: tuple[UUID, ...] = ()
    # Research calls whose search did not fire (the edition-retry experiment, ADR-080).
    missed_attempts: tuple[MissedSearch, ...] = ()


@dataclass
class ApplyResult:
    """What a run did.

    Attributes:
        outcomes: One per entity the run reached.
        remaining: Entities of the report not reached (budget or outage).
        stopped: Why the run ended early: ``budget``, ``outage`` or None when it finished.
        stop_detail: The outage's message.
        calls: Model calls made, by phase.
        recomputed_authors: Authors whose blended profile was recomputed at the end.
    """

    outcomes: list[EntityOutcome] = field(default_factory=list)
    remaining: list[PlannedEntity] = field(default_factory=list)
    stopped: str | None = None
    stop_detail: str = ""
    calls: CallCounts = field(default_factory=CallCounts)
    recomputed_authors: int = 0
    recompute_error: str | None = None

    def count(self, status: str) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == status)


def _attempted_since(session: Session, entity: Entity, entity_id: UUID, since: datetime) -> bool:
    column = _RECORD_COLUMN[entity]
    row = session.execute(
        select(StyleScoutRecord.scouted_at, StyleScoutRecord.last_failed_at).where(column == entity_id)
    ).first()
    if row is None:
        return False
    return row.scouted_at >= since or (row.last_failed_at is not None and row.last_failed_at >= since)


def load_subject(session: Session, entity: Entity, entity_id: UUID) -> Subject | None:
    """The names the prompts need, read now. None when the entity cannot be scouted any
    more: it is gone, a work has lost its authors, or an edition is not an audiobook."""
    if entity is Entity.AUTHOR:
        name = session.execute(select(Author.name).where(Author.id == entity_id)).scalar_one_or_none()
        return None if name is None else Subject(entity, entity_id, name=name)
    if entity is Entity.NARRATOR:
        name = session.execute(select(Narrator.name).where(Narrator.id == entity_id)).scalar_one_or_none()
        return None if name is None else Subject(entity, entity_id, name=name)
    work_id = entity_id
    narrators: tuple[str, ...] = ()
    if entity is Entity.EDITION:
        row = session.execute(select(Edition.work_id, Edition.format).where(Edition.id == entity_id)).first()
        if row is None or row.format != AUDIOBOOK:
            return None
        work_id = row.work_id
        narrators = tuple(
            session.execute(
                select(Narrator.name)
                .join(edition_narrators, edition_narrators.c.narrator_id == Narrator.id)
                .where(edition_narrators.c.edition_id == entity_id)
                .order_by(Narrator.name)
            ).scalars()
        )
    title = session.execute(select(Work.title).where(Work.id == work_id)).scalar_one_or_none()
    authors = tuple(
        session.execute(
            select(Author.name)
            .join(WorkContributor, WorkContributor.author_id == Author.id)
            .where(WorkContributor.work_id == work_id, WorkContributor.role == AUTHOR_ROLE)
            .order_by(Author.name)
        ).scalars()
    )
    if title is None or not authors:
        return None
    series = tuple(series_names(session, work_id))
    return Subject(entity, entity_id, title=title, authors=authors, narrators=narrators, series=series)


def _authors_touched(session: Session, entity: Entity, entity_id: UUID) -> tuple[UUID, ...]:
    if entity is Entity.AUTHOR:
        return (entity_id,)
    if entity is Entity.WORK:
        return tuple(
            session.execute(
                select(WorkContributor.author_id).where(
                    WorkContributor.work_id == entity_id, WorkContributor.role == AUTHOR_ROLE
                )
            ).scalars()
        )
    return ()


def scout_entity(
    db_manager: DatabaseManager, scout: VocabScout, planned: PlannedEntity, *, since: datetime
) -> EntityOutcome:
    """Scout and store one entity. Opens short sessions before and after the scout, none
    during it. Never raises: the outcome says what happened."""
    entity, entity_id = planned.entity, UUID(planned.id)
    calls = CallCounts()
    try:
        with db_manager.get_session() as session:
            subject = load_subject(session, entity, entity_id)
            if subject is None:
                return EntityOutcome(planned, MISSING, "no longer exists, or can no longer be scouted")
            # Live enrichment, or an earlier run of this report, may have got here first.
            if _attempted_since(session, entity, entity_id, since):
                return EntityOutcome(planned, ALREADY_DONE)
            # Read per entity, so a tag accepted or removed during a long run applies to the
            # next entity (ADR-085). With the seeded tags only it equals the seed.
            vocabulary = service.load_vocabulary(session)
        result = pipeline.scout_subject(scout, subject, vocabulary=vocabulary, calls=calls)
        with db_manager.get_session() as session:
            stored = service.store_scout(
                session, entity, entity_id, result.merged, result.evidence, vocabulary=vocabulary
            )
            authors = _authors_touched(session, entity, entity_id)
        return EntityOutcome(
            planned, SCOUTED, stored.outcome, calls, stored, authors=authors, missed_attempts=result.missed_attempts
        )
    except ProviderOutageError as error:
        # No record: the subject was not scouted, and the next run must take it again.
        code = status_code_of(error.__cause__)
        return EntityOutcome(planned, OUTAGE, str(error), calls, transient=code not in (400, 401, 403))
    except service.StyleStoreError as error:
        return EntityOutcome(planned, MISSING, str(error), calls)
    except Exception as error:  # noqa: BLE001 - one entity's failure must not end the run
        reason = str(error) if isinstance(error, ScoutFailedError) else f"{type(error).__name__}: {error}"
        try:
            with db_manager.get_session() as session:
                service.record_scout_failure(session, entity, entity_id, reason)
        except Exception as second:  # noqa: BLE001
            reason = f"{reason} (and the failure could not be recorded: {second})"
        return EntityOutcome(planned, FAILED, reason, calls)


def apply_report(
    db_manager: DatabaseManager,
    report: Report,
    scout: VocabScout,
    budget: Budget,
    *,
    concurrency: int = DEFAULT_CONCURRENCY,
    min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
    outage_pause: float = DEFAULT_OUTAGE_PAUSE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[EntityOutcome], None] | None = None,
) -> ApplyResult:
    """Scout the report's entities until they are done, the budget is spent or the provider fails.

    Args:
        db_manager: The database.
        report: The reviewed report.
        scout: The scout (or a fake).
        budget: The call budgets for THIS run.
        concurrency: Subjects scouted at once.
        min_interval: Seconds between starting two subjects.
        outage_pause: Seconds to wait before the one retry after a transient outage.
        sleep: Injectable for tests.
        progress: Called with each outcome as it lands.

    Returns:
        What the run did and what remains.

    Raises:
        RescoutRefusedError: Another apply holds the lock.
    """
    result = ApplyResult()
    since = report.generated
    queue = list(report.entities)
    lock_connection = db_manager.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        if not lock_connection.execute(APPLY_LOCK, {"namespace": APPLY_LOCK_NAMESPACE}).scalar():
            raise RescoutRefusedError(
                "another style re-scout apply is running against this database; nothing was scouted"
            )
        tally_lock = threading.Lock()
        pauses_left = OUTAGE_RETRIES
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
            running: dict[Future, PlannedEntity] = {}
            retry: list[PlannedEntity] = []
            stopping = False
            while True:
                # `not retry`: once an outage is seen nothing new starts until the pause is over.
                while (
                    queue and not stopping and not retry and len(running) < max(1, concurrency) and budget.can_start()
                ):
                    planned = queue.pop(0)
                    budget.start()
                    running[pool.submit(scout_entity, db_manager, scout, planned, since=since)] = planned
                    if min_interval > 0 and queue:
                        sleep(min_interval)
                if not running:
                    if retry and not stopping:
                        # Every in-flight subject has landed; pause once, then take the
                        # outage's subjects again before anything else.
                        sleep(outage_pause)
                        queue = [*retry, *queue]
                        retry = []
                        continue
                    break
                done, _pending = wait(list(running), return_when=FIRST_COMPLETED)
                for future in done:
                    running.pop(future)
                    outcome: EntityOutcome = future.result()
                    with tally_lock:
                        budget.finish(outcome.calls)
                        result.calls.merge(outcome.calls)
                    if outcome.status == OUTAGE:
                        if outcome.transient and pauses_left > 0 and not stopping:
                            retry.append(outcome.entity)
                        else:
                            stopping = True
                            result.stopped = OUTAGE
                            result.stop_detail = outcome.detail
                            queue.insert(0, outcome.entity)
                        continue
                    if outcome.status == SCOUTED:
                        pauses_left = OUTAGE_RETRIES
                    result.outcomes.append(outcome)
                    if progress:
                        progress(outcome)
                if retry and not running and not stopping:
                    pauses_left -= 1
            if stopping:
                queue = [*retry, *queue]
        result.remaining = queue
        if queue and result.stopped is None:
            result.stopped = "budget"
        try:
            result.recomputed_authors = recompute_profiles(
                db_manager, {author for outcome in result.outcomes for author in outcome.authors}
            )
        except Exception as error:  # noqa: BLE001 - the paid run's tally must still be printed
            # Every store already recomputed its authors; this pass is only the closing one.
            result.recompute_error = f"{type(error).__name__}: {error}"
    finally:
        try:
            lock_connection.execute(APPLY_UNLOCK, {"namespace": APPLY_LOCK_NAMESPACE})
        finally:
            # A session-level lock outlives a connection that is merely handed back to the
            # pool. Should the unlock above have failed, discarding the connection for
            # real is what releases it.
            lock_connection.invalidate()
            lock_connection.close()
    return result


def recompute_profiles(db_manager: DatabaseManager, author_ids: Iterable[UUID]) -> int:
    """Recompute the blended profile of each author, one short transaction each.

    `store_scout` already recomputes on every store; this is the run's own closing pass,
    so the profiles reflect everything the run stored whatever order it landed in.
    """
    count = 0
    for author_id in sorted(set(author_ids), key=str):
        with db_manager.get_session() as session:
            if session.execute(select(Author.id).where(Author.id == author_id)).first() is None:
                continue
            service.recompute_author_profile(session, author_id)
            count += 1
    return count


UNRECORDED = "unrecorded"


def _version_order(version: str | None) -> tuple[bool, int, str]:
    """Numeric versions in order, then anything else, then the unrecorded."""
    numeric = version is not None and version.isdigit()
    return (version is None, int(version) if numeric else 0, version or "")


def research_version_counts(entity: Entity) -> Select:
    """(research prompt version as text or NULL, records) for one kind of entity.

    Grouped in a subquery: `prompt_versions ->> :key` in both the select and the GROUP BY
    would bind the key twice, and Postgres refuses the GROUP BY as a different expression.
    """
    key = research.RESEARCH_PROMPTS[entity]
    versions = (
        select(StyleScoutRecord.prompt_versions[key].astext.label("version"))
        .where(_RECORD_COLUMN[entity].is_not(None))
        .subquery()
    )
    return select(versions.c.version, func.count()).group_by(versions.c.version)


def coverage_statistics(session: Session) -> dict[str, Any]:
    """Catalog-wide coverage from the scout records, by kind. Read-only.

    Each kind also counts its records by the version of its research prompt (ADR-079);
    ``unrecorded`` is a record stored before prompts were versioned, or by a scout that
    raised before producing a result.
    """
    by_kind: dict[str, Any] = {}
    for kind, entity in KINDS.items():
        column = _RECORD_COLUMN[entity]
        row = session.execute(
            select(
                func.count().label("records"),
                func.count().filter(StyleScoutRecord.outcome == service.TAGGED).label("tagged"),
                func.count().filter(StyleScoutRecord.outcome != service.TAGGED).label("not_enough_evidence"),
                func.count().filter(StyleScoutRecord.thin.is_(True)).label("thin"),
                func.count().filter(StyleScoutRecord.last_failed_at.is_not(None)).label("last_attempt_failed"),
                func.coalesce(func.sum(StyleScoutRecord.evidence_fields), 0).label("fields_from_evidence"),
                func.coalesce(func.sum(StyleScoutRecord.memory_fields), 0).label("fields_from_memory"),
                func.coalesce(func.sum(StyleScoutRecord.empty_fields), 0).label("fields_empty"),
            ).where(column.is_not(None))
        ).one()
        by_kind[kind] = {name: int(value) for name, value in row._mapping.items()}
        counts = sorted(
            session.execute(research_version_counts(entity)).all(), key=lambda pair: _version_order(pair[0])
        )
        by_kind[kind]["research_prompt_versions"] = {
            (UNRECORDED if version is None else version): int(records) for version, records in counts
        }
    proposed = session.execute(
        select(func.count()).select_from(StyleVocabularyTag).where(StyleVocabularyTag.status == service.PROPOSED)
    ).scalar_one()
    return {"by_kind": by_kind, "proposed_tags_in_vocabulary": int(proposed)}


def missed_search_tally(result: ApplyResult) -> dict[str, dict[str, Any]]:
    """Research calls whose search did not fire, by kind (kinds with none are left out).

    Answers whether the misses are real (an empty record: the tool reported no search) or a
    missing record (absent, often with redirect links in the answer: the model saw results).
    """
    tally: dict[str, dict[str, Any]] = {}
    for outcome in result.outcomes:
        if not outcome.missed_attempts:
            continue
        row = tally.setdefault(
            outcome.entity.kind,
            {
                "entities": 0,
                "missed_attempts": 0,
                "record_absent": 0,
                "record_empty": 0,
                "record_unreported": 0,
                "with_redirect_links": 0,
                "by_answer_format": Counter(),
            },
        )
        row["entities"] += 1
        for missed in outcome.missed_attempts:
            row["missed_attempts"] += 1
            if missed.grounding_record == RECORD_ABSENT:
                row["record_absent"] += 1
            elif missed.grounding_record == RECORD_EMPTY:
                row["record_empty"] += 1
            else:
                row["record_unreported"] += 1
            row["with_redirect_links"] += missed.redirect_links > 0
            row["by_answer_format"][missed.answer_format] += 1
    for row in tally.values():
        row["by_answer_format"] = dict(sorted(row["by_answer_format"].items()))
    return dict(sorted(tally.items()))


def _missed_search_lines(result: ApplyResult) -> list[str]:
    tally = missed_search_tally(result)
    if not tally:
        return ["Missed searches (research calls with no search record): none"]
    lines = ["Missed searches (research calls with no search record), by kind:"]
    for kind, row in tally.items():
        formats = ", ".join(f"{name} {n}" for name, n in row["by_answer_format"].items())
        lines.append(
            f"  {kind}: {row['missed_attempts']} missed calls in {row['entities']} entities; record absent "
            f"{row['record_absent']}, empty {row['record_empty']}, unreported {row['record_unreported']}; "
            f"with redirect links {row['with_redirect_links']}; answers {formats}"
        )
    return lines


def format_outcome_line(outcome: EntityOutcome) -> str:
    """One entity's progress line, with its missed searches when it had any."""
    line = f"  {outcome.status:13} {outcome.entity.key}  {outcome.detail}"
    if outcome.missed_attempts:
        line += "  missed search: " + "; ".join(
            f"call {m.attempt} record {m.grounding_record or 'unreported'}, {m.answer_format}, "
            f"{m.redirect_links} redirect links"
            for m in outcome.missed_attempts
        )
    return line


def format_apply_summary(result: ApplyResult, budget: Budget, coverage: dict[str, Any]) -> str:
    """The apply's printed summary: what was done, what it cost in calls, what remains."""
    scouted = [o for o in result.outcomes if o.status == SCOUTED]
    stored = [o.stored for o in scouted if o.stored is not None]
    fields = Counter()
    for item in stored:
        if item.outcome == service.TAGGED:
            fields.update({k: item.coverage.get(k, 0) for k in ("evidence", "memory", "empty")})
    lines = [
        f"Scouted: {len(scouted)}  "
        f"(tagged {sum(1 for s in stored if s.outcome == service.TAGGED)}, "
        f"not enough evidence {sum(1 for s in stored if s.outcome == service.NOT_ENOUGH_EVIDENCE)}, "
        f"kept previous tags {sum(1 for s in stored if s.outcome == service.KEPT_PREVIOUS)})",
        f"Failed (noted on the scout record): {result.count(FAILED)}",
        f"Skipped, already done since the report: {result.count(ALREADY_DONE)}",
        f"Skipped, no longer exists or cannot be scouted: {result.count(MISSING)}",
        f"This run's tagged entities: fields from evidence {fields['evidence']}, from memory {fields['memory']}, "
        f"empty {fields['empty']}; thin {sum(1 for s in stored if s.outcome == service.TAGGED and s.thin)}; "
        f"proposed tags created {sum(len(s.created_proposals) for s in stored)}",
        f"Calls: {result.calls.total} of {budget.max_calls} "
        f"({result.calls.grounded} grounded of {budget.max_grounded_calls})  by phase {result.calls.by_phase}",
        f"Search queries the provider reported: {result.calls.search_queries} "
        "(billing can be higher: the provider's list leaves out uncited queries)",
        f"Author profiles recomputed: {result.recomputed_authors}",
        *_missed_search_lines(result),
    ]
    if result.recompute_error:
        lines.append(
            f"  the closing recompute failed ({result.recompute_error}); every store already recomputed its "
            "own authors, so profiles are current unless a store raced another"
        )
    for outcome in result.outcomes:
        if outcome.status in (FAILED, MISSING):
            lines.append(f"  {outcome.status}: {outcome.entity.key}  {outcome.detail}")
    lines.append("Catalog coverage now:")
    for kind, row in coverage["by_kind"].items():
        lines.append(
            f"  {kind}: {row['records']} scouted ({row['tagged']} tagged, {row['not_enough_evidence']} not enough "
            f"evidence), {row['thin']} thin, fields evidence/memory/empty "
            f"{row['fields_from_evidence']}/{row['fields_from_memory']}/{row['fields_empty']}"
        )
        if row.get("research_prompt_versions"):
            counts = ", ".join(
                f"before versioning {n}" if version == UNRECORDED else f"v{version} {n}"
                for version, n in row["research_prompt_versions"].items()
            )
            lines.append(f"    {research.RESEARCH_PROMPTS[KINDS[kind]]}: {counts}")
    lines.append(f"  proposed tags awaiting a decision: {coverage['proposed_tags_in_vocabulary']}")
    if result.stopped == OUTAGE:
        lines.append(f"STOPPED EARLY - provider outage: {result.stop_detail}")
    elif result.stopped == "budget":
        lines.append("STOPPED AT THE BUDGET: the next entity's worst case did not fit.")
    if result.remaining:
        lines.append(f"Remaining in this report: {len(result.remaining)}. Run the same --apply again to continue.")
        by_kind = Counter(e.kind for e in result.remaining)
        lines.append("  " + ", ".join(f"{kind} {by_kind[kind]}" for kind in KINDS if by_kind[kind]))
    else:
        lines.append("Nothing remains in this report.")
    return "\n".join(lines)


# --- CLI --------------------------------------------------------------------------------------------


# A plan's --report may carry this; it becomes the plan's UTC time, so a scheduled job with
# fixed arguments writes a new report each run (a report is never overwritten).
STAMP = "{stamp}"
STAMP_FORMAT = "%Y%m%dT%H%M%SZ"
# Read by --apply only. A Cloud Run job sets the approved SHA-256 here, and its fixed args
# carry --require-report-sha256, so a job whose pin was wiped refuses instead of applying
# whatever sits at its report path.
REPORT_SHA256_ENV = "STYLE_RESCOUT_EXPECT_REPORT_SHA256"
ACCEPT_DATABASE_ENV = "STYLE_RESCOUT_ACCEPT_REPORT_DATABASE"
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def plan_location(value: str, now: datetime) -> str:
    """The report location a plan writes: ``{stamp}`` replaced by the plan's UTC time."""
    return value.replace(STAMP, now.astimezone(UTC).strftime(STAMP_FORMAT))


def check_report_pin(actual_sha256: str, expected: str | None, *, required: bool) -> None:
    """Refuse unless the report is byte for byte the one the owner approved.

    Args:
        actual_sha256: SHA-256 of the report bytes this run read.
        expected: The approved SHA-256 (flag or environment), or None when none is set.
        required: The run may not apply an unpinned report (a Cloud Run job).

    Raises:
        RescoutRefusedError: No pin where one is required, a pin that is not a SHA-256
            (a job not yet pointed at an approved report), or a different file.
    """
    if expected is None:
        if required:
            raise RescoutRefusedError(
                f"this run applies only an approved report, and no approved SHA-256 is set (--expect-report-sha256 "
                f"or {REPORT_SHA256_ENV}); nothing was scouted"
            )
        return
    pinned = expected.strip().lower()
    if not _SHA256_HEX.fullmatch(pinned):
        raise RescoutRefusedError(
            f"the approved report SHA-256 {expected!r} is not a SHA-256 (64 hex digits): no report is approved "
            "for this run; nothing was scouted"
        )
    if pinned != actual_sha256:
        raise RescoutRefusedError(
            f"the report's SHA-256 is {actual_sha256}, not the approved {pinned}: the file changed since it was "
            "approved. Nothing was scouted. Review the file at that location, then approve its SHA-256."
        )


def check_database(target: str, report_database: str, accepted: str | None) -> str | None:
    """Refuse a report planned against another database.

    One database is reachable under several addresses: an operator's Cloud SQL proxy
    (``localhost:5433/...``) and Cloud Run's socket (``/cloudsql/<instance>/...``). The
    owner may say a report's address is this database by naming it exactly.

    Returns:
        A note to print when the addresses differ and the owner accepted the report's.

    Raises:
        RescoutRefusedError: The addresses differ and the report's was not accepted.
    """
    if target == report_database:
        return None
    if accepted is not None and accepted == report_database:
        return (
            f"NOTE: the report was generated against {report_database}, not {target}; applying it because "
            "--accept-report-database names that address as this database."
        )
    raise RescoutRefusedError(
        f"the report was generated against {report_database}, not {target}; nothing was scouted. If that is "
        f"this database through another address (a local proxy, Cloud Run's socket), pass "
        f"--accept-report-database '{report_database}'"
    )


def _location(value: str) -> str:
    try:
        report_store.parse_location(value)
    except ValueError as error:
        raise RescoutRefusedError(str(error)) from error
    return value


def _write_report(report: Report, location: str) -> str:
    """Write a new report (never over an existing one) and return its SHA-256."""
    data = serialize_report(report).encode("utf-8")
    try:
        report_store.create(location, data)
    except report_store.ReportStoreError as error:
        raise RescoutRefusedError(str(error)) from error
    return report_store.sha256(data)


def _plan(db_manager: DatabaseManager, args: argparse.Namespace, reasons: Sequence[str]) -> tuple[Report, str, str]:
    """Plan and write the report. Returns it, where it was written and its SHA-256."""
    explicit = None
    if args.ids:
        try:
            explicit = parse_ids_file(report_store.read(_location(args.ids)).decode("utf-8"))
        except (report_store.ReportStoreError, UnicodeDecodeError) as error:
            raise RescoutRefusedError(f"cannot read the ids file at {args.ids}: {error}") from error
    now = datetime.now(UTC)
    location = _location(plan_location(args.report, now))
    report = build_report(db_manager, now=now, only=args.only, reasons=reasons, explicit=explicit, limit=args.limit)
    return report, location, _write_report(report, location)


def _read_report(args: argparse.Namespace) -> Report:
    """Read the report an apply consumes, and check it is the approved file."""
    if STAMP in args.report:
        raise RescoutRefusedError(f"--apply needs the exact report; {STAMP} is only for a plan's new report")
    location = _location(args.report)
    try:
        data = report_store.read(location)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {location}: {error}") from error
    sha = report_store.sha256(data)
    print(f"Report: {location}  SHA-256 {sha}")
    expected = args.expect_report_sha256
    if expected is None:
        expected = os.environ.get(REPORT_SHA256_ENV)
    check_report_pin(sha, expected, required=args.require_report_sha256)
    try:
        report_text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ReportError(f"the report at {location} is not UTF-8 text ({error})") from error
    return parse_report(report_text)


def _budget(args: argparse.Namespace) -> Budget:
    """The run's budgets, refused before anything is planned or scouted when absent or too small."""
    for name in ("max_calls", "max_grounded_calls"):
        if getattr(args, name) is None:
            raise RescoutRefusedError(f"--{name.replace('_', '-')} is required to apply: a paid run has no default")
    budget = Budget(args.max_calls, args.max_grounded_calls)
    if not budget.can_start():
        raise RescoutRefusedError(
            f"the budgets do not cover one entity's worst case ({WORST_CASE_CALLS} calls, "
            f"{WORST_CASE_GROUNDED_CALLS} grounded); nothing was scouted"
        )
    return budget


def _run_apply(
    db_manager: DatabaseManager, report: Report, args: argparse.Namespace, scout_factory: Callable[[], VocabScout]
) -> ApplyResult:
    budget = _budget(args)
    target = database_label(db_manager.engine)
    print(f"Style re-scout - apply ({len(report.entities)} entities in the report)")
    print(f"Database: {target}")
    print(f"Report generated at {report.generated_at} against {report.database}")
    # A paid run consumes the report reviewed for THIS database, nothing else.
    accepted = getattr(args, "accept_report_database", None)
    if accepted is None:
        accepted = os.environ.get(ACCEPT_DATABASE_ENV)
    note = check_database(target, report.database, accepted)
    if note:
        print(note)

    def progress(outcome: EntityOutcome) -> None:
        print(format_outcome_line(outcome), flush=True)

    from agentic_librarian.style_vocab.trial import capture_usage

    # The scouts meter each call against the signed-in user; this tool has none, so the
    # counts go to an in-memory tally that is printed instead of a `usage` row.
    with capture_usage() as usage:
        result = apply_report(
            db_manager,
            report,
            scout_factory(),
            budget,
            concurrency=args.concurrency,
            min_interval=args.min_interval,
            progress=progress,
        )
    with db_manager.get_session() as session:
        coverage = coverage_statistics(session)
    print(format_apply_summary(result, budget, coverage))
    for row in usage.to_list():
        print(f"Tokens {row['model']}: {row['calls']} calls, {row['input_tokens']} in, {row['output_tokens']} out")
    return result


def _default_scout() -> VocabScout:
    from agentic_librarian.style_vocab.scout import EvidenceStyleScout

    return EvidenceStyleScout.from_settings()


def build_parser() -> argparse.ArgumentParser:
    """The command line; the Cloud Run jobs' fixed arguments are checked against it."""
    parser = argparse.ArgumentParser(
        description="Re-scout style tags for the catalog under a call budget. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; scout nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Scout exactly the entities in --report.")
    mode.add_argument(
        "--sweep",
        action="store_true",
        help="Thin-book sweep: plan the entities that are due (failed_due, thin_due), write --report, and apply "
        "it at once. No review between plan and apply; the budgets bound it.",
    )
    parser.add_argument(
        "--report",
        required=True,
        help="A local path or a gs://bucket/object URI. Dry run and sweep: the JSON report to create (must not "
        f"exist; {STAMP} in it becomes the plan's UTC time). Apply: the reviewed report.",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        choices=list(KINDS),
        default=list(KINDS),
        help="Plan: kinds to include (default: all four).",
    )
    parser.add_argument(
        "--reasons",
        nargs="+",
        choices=list(PLAN_REASONS),
        default=list(STRUCTURAL_REASONS),
        help=f"Plan: reasons to include (default: {', '.join(STRUCTURAL_REASONS)}). {THIN_OLDER_PROMPT}: thin "
        "entities whose research prompt is older than this checkout's, whatever the thin interval (opt-in).",
    )
    parser.add_argument(
        "--ids", help="Plan: a file (local path or gs:// URI) of kind:uuid lines; exactly these are selected."
    )
    parser.add_argument(
        "--limit", type=int, help="Plan: at most this many entities, taken round-robin across the kinds."
    )
    parser.add_argument("--max-calls", type=int, help="Apply: the most model calls this run may make. Required.")
    parser.add_argument(
        "--max-grounded-calls", type=int, help="Apply: the most grounded (search) calls this run may make. Required."
    )
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY, help="Apply: subjects at once.")
    parser.add_argument(
        "--min-interval",
        type=float,
        default=DEFAULT_MIN_INTERVAL_SECONDS,
        help="Apply: seconds between starting two subjects.",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help=f"Apply: refuse unless the report's bytes have this SHA-256 (the dry run prints it). Default: "
        f"{REPORT_SHA256_ENV} when set.",
    )
    parser.add_argument(
        "--require-report-sha256",
        action="store_true",
        help="Apply: refuse when no approved SHA-256 is set (the Cloud Run job's fixed arguments carry this).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply: the report's 'database' value, when that address is this same database reached another way "
        f"(a local proxy vs Cloud Run's socket). Default: {ACCEPT_DATABASE_ENV} when set.",
    )
    return parser


def main(argv: list[str] | None = None, scout_factory: Callable[[], VocabScout] | None = None) -> int:
    """Operator entry point.

    Args:
        argv: Command-line arguments; defaults to `sys.argv[1:]`.
        scout_factory: Builds the scout; tests pass a fake. Defaults to the configured
            evidence scout.

    Returns:
        0 when the run did what was asked (including stopping at its budget), 1 when it
        refused, 2 when a provider outage stopped it.
    """
    args = build_parser().parse_args(argv)

    db_manager = DatabaseManager()
    try:
        if db_manager.engine.dialect.name != "postgresql":
            raise RescoutRefusedError("this tool only runs against PostgreSQL")
        if not args.apply and (
            args.expect_report_sha256 is not None
            or args.require_report_sha256
            or args.accept_report_database is not None
        ):
            raise RescoutRefusedError(
                "--expect-report-sha256, --require-report-sha256 and --accept-report-database are for --apply only"
            )
        if args.apply:
            result = _run_apply(db_manager, _read_report(args), args, scout_factory or _default_scout)
        elif args.sweep:
            if args.ids or args.reasons != list(STRUCTURAL_REASONS):
                # The unattended mode is safe because it takes only what is due.
                raise RescoutRefusedError("--sweep selects only what is due: --ids and --reasons are not allowed")
            _budget(args)
            report, location, sha = _plan(db_manager, args, SWEEP_REASONS)
            print(format_plan_summary(report))
            print(f"Report written to: {location}  SHA-256 {sha}")
            if not report.entities:
                print("Nothing is due: nothing to scout.")
                return 0
            result = _run_apply(db_manager, report, args, scout_factory or _default_scout)
        else:
            report, location, sha = _plan(db_manager, args, args.reasons)
            print(format_plan_summary(report))
            print(f"Report written to: {location}")
            print(f"Report SHA-256: {sha}")
            print(
                "Review it, then scout exactly this report with: --apply --report <that location> "
                "--expect-report-sha256 <that SHA-256> --max-calls N --max-grounded-calls M"
            )
            return 0
    except RescoutRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 2 if result.stopped == OUTAGE else 0


if __name__ == "__main__":
    # The production image ships the installed package, not scripts/: a Cloud Run job runs
    # `python -m agentic_librarian.etl.style_rescout`.
    sys.exit(main())
