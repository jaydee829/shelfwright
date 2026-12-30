"""Take tropes out of use as one reviewed list: plan, report, apply, undo (GH #377, ADR-135).

A batch around the owner's removal (`trope_vocab.service.remove`, no alias): the trope becomes
``rejected``, its links are kept and stop being read, and re-approving it (`service.decide` accept by
the owner) brings it back with them. This tool adds the gate a list of them needs.

WHAT A PLAN SELECTS, by one of two inputs:

* the rule ``genre-mood-words``: an approved trope whose name, ignoring case, spaces and punctuation
  (`ideas.phrases.fold`), equals a genre or a mood that ``--min-works`` (10) or more works carry in
  ``works.genres`` or ``works.moods`` (a work that carries it as both counts once). Structural only:
  ``work_tropes.justification`` is never read to select (bugs.md 2026-06-24: real scout tropes lack
  one too). "Romance of the Three Kingdoms" is not "Romance". ``--except <file>`` (ids or exact names,
  as a list) keeps tropes the rule selects out of it: the owner's exclusions are a file and a fresh plan.
* ``--list <file>``: trope ids or exact names, one a line (``#`` lines and blank lines skipped), for the
  rows the owner decides one by one. An unknown name, a name that matches only in another case, a name
  that another trope shares by the folding rule, an entry listed twice, or a trope that is not approved
  refuses the whole plan.

THE ROW. For each trope: id, name, status, alias target, description, whether it has an embedding (an
undo's accept needs one, so a trope without one is refused at plan time), its links (all; justified;
on works that carry its word as a genre or mood; justified on works that do not), and the operation
(``remove``). Beside it, ``why``: the word and how many works carry it.

THE GATE (CLAUDE.md rules 6 and 7). ``plan`` reads in one REPEATABLE READ, READ ONLY transaction and
writes the JSON report (local or ``gs://``, never overwritten) with a Markdown table beside it. The
report carries its inputs, the catalog's size, the time, the works the plan would leave with no
approved trope, and a fingerprint over the inputs, every row (``why`` included) and those works. The
table's first lines name the report's SHA-256; the two are written together or not at all (a local
report whose table failed is taken back). ``apply --report <r> --expect-report-sha256 <sha> --backup-id <id>`` in ONE
transaction: this tool's advisory lock, the trope decision lock, writers held off ``works``,
``tropes`` and ``work_tropes``; then every reviewed row is made again from the database and compared
field by field, and the rule (or the list) is run again and must select exactly the reviewed tropes.
ANY difference refuses the whole run and is named: a trope gone, renamed, its status, alias,
description or a link count changed, a trope already rejected (drift, not a no-op), one the rule now
selects or no longer selects, a different set of works left with no approved trope. Then each row goes through `service.remove`, which logs one decision a
trope; the reason names the report's fingerprint, so the undo can tell its own removals. What was
written is read back before the commit, and an "applied" record is written beside the report.

UNDO. ``undo --report <r> --expect-report-sha256 <sha>``: structural facts decide, per trope: the same id
and name, still rejected with no alias, and its last decision this report's removal. Links a later import
added to a removed row, or a description it filled, are reported and re-approved with it, not refused:
the scout lookup and the fallback writer link a removed row by its exact name. A trope that fails a
structural fact (accepted by hand, renamed, aliased, removed again) is left and listed, and the rest are
re-approved in one transaction; the "undone" record names both, so it says exactly what this undo did.
With nothing to re-approve the undo refuses. ``undo --dry-run`` prints the same lists from a read-only
snapshot, takes no lock and writes nothing, so a partial undo is seen before it commits.

An error at COMMIT leaves the state unknown: the tool says so (exit 2) and how to tell from the decisions
log for that operation (a fresh plan tells only for an apply of a --rule report). The backup id and the fingerprint are printed before the apply starts
and again after it, so they are on screen if the record cannot be written.

The backup id. Every house runbook takes an on-demand backup before an apply that changes production
data; the house tools check only the report's SHA-256. This tool also refuses to apply without
``--backup-id`` and writes it into the applied record, so the record says where to go back to. It is
recorded, not checked against Cloud SQL.

SCHEMA (rule 11). This branch alters no model: the tool runs at head and is no migration gate, so
there is no earlier schema it must tolerate. Every statement names its columns.

Residuals:
- An idea search running while the apply commits can still list a removed name for up to the names
  cache's age (`ideas/names.py`, five minutes) in each process.
- A work whose only real tropes were removed shows no trope and is not re-enriched: the deep-pass
  check counts links of every status (`api/internal.py`, ADR-088). The plan counts such works.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Trope, TropeDecision, Work, WorkTrope
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.etl.merge_repair import (
    LOCK_TIMEOUT,
    READ_ONLY_SNAPSHOT,
    TRANSACTION_READ_ONLY,
    DriftError,
    PlanError,
    RepairRefusedError,
    ReportError,
    check_report_pin,
    location,
    read_text,
)
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.ideas.phrases import fold
from agentic_librarian.trope_vocab import service

TOOL_NAME = "trope-cleanup-377"
FORMAT_VERSION = 1

REMOVE = "remove"
OPERATIONS = {REMOVE: "Status rejected, no alias, links kept: unread until the owner re-approves it."}

GENRE_MOOD_RULE = "genre_mood_words"
LIST_RULE = "list"
RULE_CHOICES = {"genre-mood-words": GENRE_MOOD_RULE}
DEFAULT_MIN_WORKS = 10

# Advisory-lock class of this tool's apply and undo (204 is the decisions', 301-303 the series tools').
LOCK_NAMESPACE = 377
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('trope-cleanup-apply'))")
# Writers of what a plan reads wait until this commits; readers do not. In the write path's order
# (etl/persist.py: the work, then its tropes, then the links).
LOCK_TABLES = text("LOCK TABLE works, tropes, work_tropes IN SHARE ROW EXCLUSIVE MODE")


# --- what a plan is made from ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TropeFacts:
    """A trope as the plan sees it."""

    id: UUID
    name: str
    status: str
    alias_to: UUID | None
    description: str | None
    has_embedding: bool


@dataclass(frozen=True)
class Catalog:
    """The rows a plan is made from.

    Attributes:
        tropes: Every trope, in any status, by id.
        works: Every work's (genres, moods), by id.
        links: (trope id, work id, has a justification) of every link.
    """

    tropes: Mapping[UUID, TropeFacts]
    works: Mapping[UUID, tuple[Sequence[str], Sequence[str]]]
    links: Sequence[tuple[UUID, UUID, bool]]


# --- the row --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    """One trope of a plan: what the apply consumes and compares with the database (all but ``why``)."""

    operation: str
    trope_id: str
    name: str
    status: str
    alias_to: str | None
    description: str | None
    has_embedding: bool
    links: int
    justified_links: int
    links_on_works_with_the_word: int
    justified_links_on_works_without_the_word: int
    why: Mapping[str, Any] = field(default_factory=dict, compare=False)

    def to_json(self) -> dict[str, Any]:
        out = asdict(self)
        out["why"] = dict(self.why)
        return out

    def facts(self) -> dict[str, Any]:
        """Every field but ``why``: what must be the same in the database."""
        return {f.name: getattr(self, f.name) for f in fields(self) if f.name != "why"}

    @classmethod
    def from_json(cls, item: Any, *, check_operation: bool = True) -> Row:
        """A row as written by `to_json`.

        Raises:
            ReportError: Malformed, or an operation this tool does not have.
        """
        names = {f.name for f in fields(cls)}
        if not isinstance(item, dict) or set(item) != names:
            raise ReportError(f"a row is malformed: {item!r}")
        if check_operation and item["operation"] not in OPERATIONS:
            raise ReportError(
                f"row {item.get('name')!r} has operation {item['operation']!r}; this tool only does "
                f"{', '.join(OPERATIONS)}. The report was edited: run a new plan."
            )
        counts = (
            "links",
            "justified_links",
            "links_on_works_with_the_word",
            "justified_links_on_works_without_the_word",
        )
        if any(not isinstance(item[name], int) or isinstance(item[name], bool) for name in counts):
            raise ReportError(f"a row's counts are malformed: {item!r}")
        if not isinstance(item["why"], dict) or not isinstance(item["has_embedding"], bool):
            raise ReportError(f"a row is malformed: {item!r}")
        try:
            UUID(item["trope_id"])
        except (TypeError, ValueError, AttributeError) as error:
            raise ReportError(f"a row's trope id is not a UUID: {item['trope_id']!r}") from error
        return cls(**item)


# --- the plan (pure) ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class WordCount:
    """How many works carry a folded word as a genre, as a mood, and as either."""

    genre_works: int = 0
    mood_works: int = 0
    works_with_the_word: int = 0


@dataclass
class Plan:
    """What an apply does, and what the reviewer reads beside it."""

    inputs: dict[str, Any]
    rows: list[Row]
    catalog_size: dict[str, int]
    left_without_trope: tuple[str, ...] = ()


def genre_mood_inputs(min_works: int = DEFAULT_MIN_WORKS, exceptions: Sequence[str] = ()) -> dict[str, Any]:
    """The genre-and-mood rule's inputs: its threshold, and the trope ids or exact names the owner keeps
    out of it (``--except``), as written.

    Raises:
        PlanError: The threshold is below 1.
    """
    if isinstance(min_works, bool) or not isinstance(min_works, int) or min_works < 1:
        raise PlanError(f"--min-works must be a whole number of at least 1, not {min_works!r}")
    inputs: dict[str, Any] = {"rule": GENRE_MOOD_RULE, "min_works": min_works}
    if exceptions:
        inputs["except"] = list(exceptions)
    return inputs


def list_inputs(entries: Sequence[str]) -> dict[str, Any]:
    """The explicit list's inputs: the entries as written."""
    return {"rule": LIST_RULE, "entries": list(entries)}


def parse_list(content: str) -> tuple[str, ...]:
    """The list file: a trope id or an exact name a line. Lines that begin with ``#`` and blank lines
    are skipped; a name may hold a ``#`` elsewhere."""
    return tuple(line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#"))


def word_counts(catalog: Catalog) -> dict[str, WordCount]:
    """Every folded genre and mood word with how many works carry it."""
    genre, mood, either = Counter(), Counter(), Counter()
    for genres, moods in catalog.works.values():
        g = {fold(tag) for tag in genres or () if fold(tag)}
        m = {fold(tag) for tag in moods or () if fold(tag)}
        genre.update(g)
        mood.update(m)
        either.update(g | m)
    return {word: WordCount(genre[word], mood[word], either[word]) for word in either}


def _select_rule(catalog: Catalog, inputs: Mapping[str, Any]) -> dict[UUID, dict[str, Any]]:
    counts = word_counts(catalog)
    chosen: dict[UUID, dict[str, Any]] = {}
    for trope in catalog.tropes.values():
        word = fold(trope.name)
        count = counts.get(word)
        if trope.status == service.APPROVED and count and count.works_with_the_word >= inputs["min_works"]:
            chosen[trope.id] = {"word": word, **asdict(count)}
    if "except" in inputs:
        kept, problems = _resolve(catalog, inputs["except"] or ())
        problems += [
            f"except entry {entry!r}: {catalog.tropes[trope_id].name!r} is not selected by the rule"
            for trope_id, entry in kept.items()
            if trope_id not in chosen
        ]
        if not inputs["except"]:
            problems.append("the --except file names no trope")
        if problems:
            raise PlanError("the exceptions cannot be planned; nothing was planned:\n  " + "\n  ".join(problems))
        for trope_id in kept:
            del chosen[trope_id]
    return chosen


def _resolve(catalog: Catalog, entries: Sequence[str]) -> tuple[dict[UUID, str], list[str]]:
    """Trope ids or exact names to tropes, by id: (resolved, what does not resolve). An unknown id or name, a
    name that differs only in case or punctuation, a name another trope shares by the folding rule and an
    entry listed twice do not resolve."""
    by_name = {trope.name: trope for trope in catalog.tropes.values()}
    by_fold: dict[str, list[TropeFacts]] = defaultdict(list)
    for trope in catalog.tropes.values():
        by_fold[fold(trope.name)].append(trope)
    resolved: dict[UUID, str] = {}
    problems: list[str] = []
    for number, entry in enumerate(entries, start=1):
        trope: TropeFacts | None = None
        try:
            trope_id = UUID(entry)
        except ValueError:
            trope_id = None
        if trope_id is not None:
            trope = catalog.tropes.get(trope_id)
            if trope is None:
                problems.append(f"entry {number}: no trope has id {entry}")
                continue
        else:
            near = sorted(by_fold.get(fold(entry), ()), key=lambda t: (t.name, str(t.id)))
            trope = by_name.get(entry)
            if trope is None:
                if near:
                    listed = "; ".join(f"{t.name!r} ({t.id})" for t in near)
                    problems.append(f"entry {number}: {entry!r} differs from {listed} in case or punctuation only")
                else:
                    problems.append(f"entry {number}: no trope is named {entry!r}")
                continue
            if len(near) > 1:
                listed = "; ".join(f"{t.name!r} ({t.id})" for t in near)
                problems.append(f"entry {number}: {entry!r} is ambiguous, more than one trope folds to it: {listed}")
                continue
        if trope.id in resolved:
            problems.append(f"entry {number}: {trope.name!r} ({trope.id}) is listed twice")
            continue
        resolved[trope.id] = entry
    return resolved, problems


def _select_list(catalog: Catalog, entries: Sequence[str]) -> dict[UUID, dict[str, Any]]:
    if not entries:
        raise PlanError("the list names no trope")
    resolved, problems = _resolve(catalog, entries)
    chosen: dict[UUID, dict[str, Any]] = {}
    for trope_id, entry in resolved.items():
        trope = catalog.tropes[trope_id]
        if trope.status != service.APPROVED:
            problems.append(f"entry {entry!r}: {trope.name!r} is {trope.status}; only an approved trope can be removed")
            continue
        chosen[trope_id] = {"entry": entry}
    if problems:
        raise PlanError("the list cannot be planned; nothing was planned:\n  " + "\n  ".join(problems))
    return chosen


def select_tropes(catalog: Catalog, inputs: Mapping[str, Any]) -> dict[UUID, dict[str, Any]]:
    """The tropes the inputs select, each with why.

    Raises:
        PlanError: Inputs of no known rule, or a list that does not resolve.
    """
    if inputs.get("rule") == GENRE_MOOD_RULE:
        return _select_rule(catalog, inputs)
    if inputs.get("rule") == LIST_RULE:
        return _select_list(catalog, inputs.get("entries") or ())
    raise PlanError(f"unknown rule {inputs.get('rule')!r}")


def _link_counts(catalog: Catalog) -> dict[UUID, list[int]]:
    """Per trope: [all, justified, on works with its word, justified on works without it]."""
    tags = {
        work_id: {fold(tag) for tag in (*(genres or ()), *(moods or ()))}
        for work_id, (genres, moods) in catalog.works.items()
    }
    words = {trope_id: fold(trope.name) for trope_id, trope in catalog.tropes.items()}
    counts: dict[UUID, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for trope_id, work_id, justified in catalog.links:
        has_word = words.get(trope_id) in tags.get(work_id, ())
        count = counts[trope_id]
        count[0] += 1
        count[1] += justified
        count[2] += has_word
        count[3] += justified and not has_word
    return counts


def build_row(catalog: Catalog, trope_id: UUID, why: Mapping[str, Any], counts=None) -> Row | None:
    """The row of a trope as the catalog has it now; None when the trope does not exist."""
    trope = catalog.tropes.get(trope_id)
    if trope is None:
        return None
    links = (counts if counts is not None else _link_counts(catalog)).get(trope_id, [0, 0, 0, 0])
    return Row(
        REMOVE,
        str(trope.id),
        trope.name,
        trope.status,
        None if trope.alias_to is None else str(trope.alias_to),
        trope.description,
        trope.has_embedding,
        *links,
        why=dict(why),
    )


def _sorted(rows: Iterable[Row]) -> list[Row]:
    return sorted(rows, key=lambda row: (row.name.casefold(), row.trope_id))


def make_plan(catalog: Catalog, inputs: Mapping[str, Any]) -> Plan:
    """Select and describe. Pure: the same catalog and inputs always give the same plan.

    Raises:
        PlanError: The inputs do not resolve, or a selected trope has no embedding.
    """
    chosen = select_tropes(catalog, inputs)
    counts = _link_counts(catalog)
    rows = _sorted(build_row(catalog, trope_id, why, counts) for trope_id, why in chosen.items())
    if bare := [f"{row.name!r} ({row.trope_id})" for row in rows if not row.has_embedding]:
        raise PlanError(
            "these tropes have no embedding, so an undo could not re-approve them without an embedding call: "
            f"{', '.join(bare)}. Remove them by hand (`trope_vocabulary.py remove`) or leave them out."
        )
    approved = {t.id for t in catalog.tropes.values() if t.status == service.APPROVED}
    return Plan(
        dict(inputs),
        rows,
        {
            "works": len(catalog.works),
            "tropes": len(catalog.tropes),
            "approved_tropes": len(approved),
            "links": len(catalog.links),
        },
        works_left_without(catalog, chosen),
    )


def works_left_without(catalog: Catalog, removed: Iterable[UUID]) -> tuple[str, ...]:
    """The works that link an approved trope now and would link none once ``removed`` are removed."""
    approved = {t.id for t in catalog.tropes.values() if t.status == service.APPROVED}
    kept = approved - set(removed)
    before, after = set(), set()
    for trope_id, work_id, _justified in catalog.links:
        if trope_id in approved:
            before.add(work_id)
        if trope_id in kept:
            after.add(work_id)
    return tuple(sorted(str(work_id) for work_id in before - after))


# --- drift ----------------------------------------------------------------------------------------------


def _differences(reviewed: Row, now: Row | None) -> list[str]:
    if now is None:
        return [f"{reviewed.name!r} ({reviewed.trope_id}) no longer exists"]
    was, is_ = reviewed.facts(), now.facts()
    changed = [f"{name}: {was[name]!r} -> {is_[name]!r}" for name in was if was[name] != is_[name]]
    return [f"{reviewed.name!r} ({reviewed.trope_id}): {'; '.join(changed)}"] if changed else []


def _refuse(lines: Sequence[str]) -> None:
    if lines:
        raise FieldDriftError(lines)


class FieldDriftError(DriftError):
    """A `DriftError` that names fields, not tokens."""

    def __init__(self, lines: Sequence[str]) -> None:
        RepairRefusedError.__init__(
            self,
            "\n".join(
                [
                    "the database has drifted from the report; nothing was changed.",
                    *(f"  {line}" for line in lines),
                    "Run a new plan and review that report.",
                ]
            ),
        )
        self.added, self.gone = (), ()


def check_apply(report: Report, catalog: Catalog) -> list[Row]:
    """The reviewed rows when the catalog still gives exactly them.

    Raises:
        DriftError: Any row differs from the database, or the inputs now select other tropes.
    """
    counts = _link_counts(catalog)
    lines = []
    for row in report.rows:
        lines += _differences(row, build_row(catalog, UUID(row.trope_id), row.why, counts))
    try:
        fresh = set(select_tropes(catalog, report.inputs))
    except PlanError as error:
        lines.append(f"the inputs no longer resolve: {error}")
    else:
        reviewed = {UUID(row.trope_id) for row in report.rows}
        for trope_id in sorted(fresh - reviewed, key=str):
            lines.append(f"now selected, not in the report: {catalog.tropes[trope_id].name!r} ({trope_id})")
        for trope_id in sorted(reviewed - fresh, key=str):
            name = catalog.tropes[trope_id].name if trope_id in catalog.tropes else "?"
            lines.append(f"in the report, no longer selected: {name!r} ({trope_id})")
    left = works_left_without(catalog, [UUID(row.trope_id) for row in report.rows])
    if left != report.left_without_trope:
        lines.append(
            f"works left with no approved trope: {len(report.left_without_trope)} in the report, {len(left)} now "
            f"(now: {', '.join(left) or 'none'})"
        )
    _refuse(lines)
    return list(report.rows)


@dataclass(frozen=True)
class UndoPlan:
    """What an undo does.

    Attributes:
        rows: The tropes it re-approves: each still as this report's apply left it in its structure.
        left: (row, why) of the tropes it leaves as they are.
        grown: Per re-approved trope, what changed since the apply that does not hold it back (links a later
            import added to the removed row, a description it filled).
    """

    rows: list[Row]
    left: list[tuple[Row, str]]
    grown: list[str]


def check_undo(report: Report, catalog: Catalog, last: Mapping[UUID, tuple[str, str, str]]) -> UndoPlan:
    """Which tropes an undo re-approves. Structural facts only decide: the same id and name, status still
    rejected with no alias, and the trope's last decision this report's removal. Links added to a removed row
    since the apply, or a description filled, are reported (`UndoPlan.grown`), not refused: the scout lookup and
    the fallback writer still link a removed row by its exact name, and a re-approved trope holding those links
    is what it would hold had it stayed approved. A trope that fails a structural fact is left as it is and
    listed; the rest are re-approved.

    Args:
        report: The applied report.
        catalog: The catalog now.
        last: Each trope's last logged decision: (decision, decided_by, reason).

    Raises:
        RepairRefusedError: Not one trope can be re-approved. Nothing was changed.
    """
    counts = _link_counts(catalog)
    reason = removal_reason(report)
    plan = UndoPlan([], [], [])
    for row in report.rows:
        trope_id = UUID(row.trope_id)
        now = build_row(catalog, trope_id, row.why, counts)
        decided = last.get(trope_id)
        if now is None:
            plan.left.append((row, "no longer exists"))
        elif now.name != row.name:
            plan.left.append((row, f"renamed to {now.name!r}"))
        elif decided != (service.REMOVE, service.OWNER, reason):
            what = "none" if decided is None else f"{decided[0]} by {decided[1]}"
            plan.left.append((row, f"its last decision is not this report's removal (it is: {what})"))
        elif now.status != service.REJECTED or now.alias_to is not None:
            plan.left.append((row, f"is {now.status} with alias {now.alias_to} since the apply"))
        else:
            plan.rows.append(row)
            was, is_ = row.facts(), now.facts()
            changed = [
                f"{name}: {was[name]!r} -> {is_[name]!r}"
                for name in was
                if name not in ("status", "alias_to") and was[name] != is_[name]
            ]
            if changed:
                plan.grown.append(f"{row.name!r} ({row.trope_id}): {'; '.join(changed)}")
    if not plan.rows:
        lines = [f"{row.name!r} ({row.trope_id}): {why}" for row, why in plan.left]
        raise RepairRefusedError(
            "no trope of the report can be re-approved; nothing was changed:\n  " + "\n  ".join(lines)
        )
    return plan


def removal_reason(report: Report) -> str:
    """The reason each removal logs: it names the report, so its undo knows its own removals."""
    if report.inputs.get("rule") == GENRE_MOOD_RULE:
        why = f"a genre or mood word on {report.inputs['min_works']} or more works"
    else:
        why = "listed by the owner"
    return f"GH #377 trope clean-up, report {report.fingerprint[:16]}: {why}."


def undo_reason(report: Report) -> str:
    return f"GH #377 trope clean-up undone, report {report.fingerprint[:16]}."


# --- report ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply or an undo."""

    generated_at: str
    database: str
    inputs: dict[str, Any]
    rows: tuple[Row, ...]
    fingerprint: str
    left_without_trope: tuple[str, ...] = ()


def fingerprint(inputs: Mapping[str, Any], rows: Iterable[Row], left_without_trope: Iterable[str] = ()) -> str:
    """SHA-256 over the inputs, every row (``why`` included) and the works the plan leaves with no approved
    trope, in a canonical form."""
    import hashlib

    canonical = json.dumps(
        {
            "inputs": inputs,
            "rows": [row.to_json() for row in _sorted(rows)],
            "works_left_without_an_approved_trope": sorted(left_without_trope),
        },
        separators=(",", ":"),
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _summary(plan: Plan) -> dict[str, Any]:
    return {
        "operations": len(plan.rows),
        "links": sum(row.links for row in plan.rows),
        "justified_links": sum(row.justified_links for row in plan.rows),
        "links_on_works_with_the_word": sum(row.links_on_works_with_the_word for row in plan.rows),
        "justified_links_on_works_without_the_word": sum(
            row.justified_links_on_works_without_the_word for row in plan.rows
        ),
        "works_left_without_an_approved_trope": len(plan.left_without_trope),
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str) -> str:
    """Render the report the owner reviews and ``apply`` reads back."""
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "inputs": plan.inputs,
        "catalog": plan.catalog_size,
        "summary": _summary(plan),
        "operations": OPERATIONS,
        "works_left_without_an_approved_trope": list(plan.left_without_trope),
        "fingerprint": fingerprint(plan.inputs, plan.rows, plan.left_without_trope),
        "rows": [row.to_json() for row in plan.rows],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: Not this tool's report, malformed, or its rows or inputs do not match its own
            fingerprint (an edited report).
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a trope clean-up report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (
        ("generated_at", str),
        ("database", str),
        ("inputs", dict),
        ("rows", list),
        ("summary", dict),
        ("fingerprint", str),
        ("works_left_without_an_approved_trope", list),
    ):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    rows = [Row.from_json(item) for item in payload["rows"]]
    if len({row.trope_id for row in rows}) != len(rows):
        raise ReportError("a trope is listed more than once")
    left = payload["works_left_without_an_approved_trope"]
    if not all(isinstance(work_id, str) for work_id in left):
        raise ReportError("the report's 'works_left_without_an_approved_trope' is malformed")
    if payload["fingerprint"] != fingerprint(payload["inputs"], rows, left):
        raise ReportError(
            "the rows, inputs or works left bare do not match the report's own fingerprint: the report was edited after it was "
            "written. Run a new plan and review that report."
        )
    if payload["summary"].get("operations") != len(rows):
        raise ReportError(f"summary.operations is {payload['summary'].get('operations')!r}, not {len(rows)}")
    return Report(
        payload["generated_at"],
        payload["database"],
        payload["inputs"],
        tuple(rows),
        payload["fingerprint"],
        tuple(sorted(left)),
    )


def _cell(value: object) -> str:
    return " ".join(str(value).replace("\\", "\\\\").replace("|", r"\|").split())


def reading_list(plan: Plan, *, generated_at: str, database: str, report_sha256: str = "") -> str:
    """The same rows for a person to read: one line a trope. Its first lines name the SHA-256 of the report
    it was written with, which is what an apply pins."""
    if plan.inputs["rule"] == GENRE_MOOD_RULE:
        rule = f"the trope's name is a genre or mood on {plan.inputs['min_works']} or more works"
        if plan.inputs.get("except"):
            rule += f", less the owner's {len(plan.inputs['except'])} exceptions"
    else:
        rule = f"the owner's list of {len(plan.inputs['entries'])} entries"
    summary = _summary(plan)
    head = (
        "Trope",
        "Works linking it",
        "Justified",
        "On works with the word",
        "Justified, work lacks the word",
        "Genre or mood on works",
        "Genre on works",
        "Description",
        "Trope id",
    )
    lines = [
        "# Tropes to take out of use (GH #377)",
        "",
        f"Report SHA-256: `{report_sha256}` (the JSON beside this table; an apply pins it).",
        "",
        f"Plan of {generated_at} against `{database}`. Nothing was changed.",
        "",
        f"Selected by: {rule}. Each is to be removed: status rejected, no alias, links kept "
        "(unread; re-approving it brings them back).",
        "",
        f"{summary['operations']} tropes, {summary['links']} links ({summary['justified_links']} justified; "
        f"{summary['justified_links_on_works_without_the_word']} justified on works that do not carry the word). "
        f"Works left with no approved trope: {summary['works_left_without_an_approved_trope']}. "
        f"Catalog: {plan.catalog_size['works']} works, {plan.catalog_size['approved_tropes']} approved tropes.",
        "",
        f"| {' | '.join(head)} |",
        f"|{'|'.join(['---'] * len(head))}|",
    ]
    for row in plan.rows:
        cells = (
            row.name,
            row.links,
            row.justified_links,
            row.links_on_works_with_the_word,
            row.justified_links_on_works_without_the_word,
            row.why.get("works_with_the_word", row.why.get("entry", "")),
            row.why.get("genre_works", ""),
            (row.description or "")[:90],
            row.trope_id,
        )
        lines.append(f"| {' | '.join(_cell(value) for value in cells)} |")
    return "\n".join(lines) + "\n"


def _beside(where: str, suffix: str) -> str:
    return re.sub(r"\.json$", "", where) + suffix


def _refuse_taken(where: str) -> None:
    target = report_store.parse_location(where)
    if isinstance(target, Path) and target.exists():
        raise RepairRefusedError(f"{target} already exists; choose a new report name (reports are never overwritten)")


def write_plan(plan: Plan, where: str, *, generated_at: str, database: str) -> bytes:
    """Write the report and its table; never over another file. Returns the report's bytes.

    Raises:
        RepairRefusedError: Either file exists already, or a write failed.
    """
    where = location(where)
    readable = _beside(where, ".md")
    _refuse_taken(where)
    _refuse_taken(readable)
    data = serialize_report(plan, generated_at=generated_at, database=database).encode("utf-8")
    table = reading_list(
        plan, generated_at=generated_at, database=database, report_sha256=report_store.sha256(data)
    ).encode("utf-8")
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    try:
        report_store.create(readable, table)
    except report_store.ReportStoreError as error:
        # The two fail together: a report without its table is not one the owner read. A local report is
        # this run's own file (created exclusively) and is taken back; Cloud Storage has no delete here.
        target = report_store.parse_location(where)
        if isinstance(target, Path):
            target.unlink(missing_ok=True)
            raise RepairRefusedError(
                f"the table could not be written, so the report was taken back: {error}"
            ) from error
        raise RepairRefusedError(
            f"the table could not be written: {error}. The report at {where} has no table: do not approve it; "
            "plan again under a new name."
        ) from error
    return data


# --- database -------------------------------------------------------------------------------------------


def tropes_select() -> Select:
    return select(Trope.id, Trope.name, Trope.status, Trope.alias_to, Trope.description, Trope.embedding.is_not(None))


def works_select() -> Select:
    return select(Work.id, Work.genres, Work.moods)


def links_select() -> Select:
    return select(WorkTrope.trope_id, WorkTrope.work_id, WorkTrope.justification.is_not(None))


def last_decisions_select(trope_ids: Sequence[UUID]) -> Select:
    """Each trope's last logged decision: (trope id, decision, decided_by, reason)."""
    return (
        select(TropeDecision.trope_id, TropeDecision.decision, TropeDecision.decided_by, TropeDecision.reason)
        .where(TropeDecision.trope_id.in_(list(trope_ids)))
        .distinct(TropeDecision.trope_id)
        .order_by(TropeDecision.trope_id, TropeDecision.decided_at.desc(), TropeDecision.id.desc())
    )


def load_last_decisions(session: Session, trope_ids: Sequence[UUID]) -> dict[UUID, tuple[str, str, str]]:
    """Each trope's last logged decision: (decision, decided_by, reason), by trope id."""
    return {
        trope_id: (decision, decided_by, reason)
        for trope_id, decision, decided_by, reason in session.execute(last_decisions_select(trope_ids))
    }


def load_catalog(session: Session) -> Catalog:
    """Read the rows a plan is made from."""
    tropes = {row[0]: TropeFacts(*row) for row in session.execute(tropes_select())}
    works = {work_id: (tuple(g or ()), tuple(m or ())) for work_id, g, m in session.execute(works_select())}
    links = [(t, w, bool(j)) for t, w, j in session.execute(links_select())]
    return Catalog(tropes, works, links)


def _require_schema(session: Session) -> None:
    if not service.has_review_columns(session):
        raise RepairRefusedError(f"tropes have no review columns (migration {service.MIGRATION}); nothing was read")


def _take_locks(session: Session) -> None:
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another trope clean-up apply or undo is running; nothing was changed")
    _require_schema(session)
    try:
        # The decision lock first: a decision in flight holds it and then writes `tropes`.
        service.lock_decisions(session)
        session.execute(LOCK_TABLES)
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error


def _read_back(session: Session, rows: Sequence[Row], status: str, before: Catalog) -> None:
    after = load_catalog(session)
    wrong = []
    old, new = _link_counts(before), _link_counts(after)
    for row in rows:
        trope = after.tropes.get(UUID(row.trope_id))
        if trope is None or trope.status != status or trope.alias_to is not None:
            wrong.append(row.name)
        elif old.get(trope.id) != new.get(trope.id):
            wrong.append(f"{row.name} (its links)")
    if sorted(before.links) != sorted(after.links):
        wrong.append("the links of other tropes")
    if wrong:
        raise RepairRefusedError(f"these do not read back as written: {', '.join(wrong)}; rolled back")


def apply_report(session: Session, report: Report) -> list[service.DecisionResult]:
    """Remove exactly the reviewed tropes, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Another apply is running, a lock was not had in time, the catalog has drifted
            from the report (`DriftError`), the service refused a removal, or the result did not read back.
            Nothing was changed.
    """
    _take_locks(session)
    catalog = load_catalog(session)
    rows = check_apply(report, catalog)
    reason = removal_reason(report)
    results = []
    try:
        for row in rows:
            results.append(service.remove(session, UUID(row.trope_id), reason=reason))
    except service.DecisionError as error:
        raise RepairRefusedError(f"the removal was refused; nothing was changed: {error}") from error
    _read_back(session, rows, service.REJECTED, catalog)
    return results


def apply_undo(session: Session, report: Report) -> UndoPlan:
    """Re-approve what this report's apply removed and is still as it left it (`check_undo`). The caller
    commits on return.

    Raises:
        RepairRefusedError: As `apply_report`, or not one trope can be re-approved. Nothing was changed.
    """
    _take_locks(session)
    catalog = load_catalog(session)
    plan = check_undo(report, catalog, load_last_decisions(session, [UUID(row.trope_id) for row in report.rows]))
    reason = undo_reason(report)
    try:
        for row in plan.rows:
            service.decide(session, UUID(row.trope_id), service.ACCEPT, decided_by=service.OWNER, reason=reason)
    except service.DecisionError as error:
        raise RepairRefusedError(f"the re-approval was refused; nothing was changed: {error}") from error
    _read_back(session, plan.rows, service.APPROVED, catalog)
    return plan


# --- CLI ------------------------------------------------------------------------------------------------


def _plan(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    if args.list:
        if args.exceptions:
            raise RepairRefusedError("--except goes with --rule; a --list names its tropes itself")
        inputs = list_inputs(parse_list(read_text(args.list, "list file")))
    else:
        exceptions = parse_list(read_text(args.exceptions, "exceptions file")) if args.exceptions else ()
        if args.exceptions and not exceptions:
            raise PlanError(f"the --except file {args.exceptions} names no trope (only comments or blank lines)")
        inputs = genre_mood_inputs(args.min_works, exceptions)
    where = location(args.report)
    _refuse_taken(where)
    _refuse_taken(_beside(where, ".md"))
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the plan's transaction is not READ ONLY; nothing was read")
        _require_schema(session)
        catalog = load_catalog(session)
        session.rollback()
    plan = make_plan(catalog, inputs)
    said = {"generated_at": datetime.now(UTC).isoformat(), "database": database_label(db_manager.engine)}
    data = write_plan(plan, where, **said)
    summary = _summary(plan)
    print("Trope clean-up (GH #377) - plan (nothing was changed)")
    print(f"Database: {said['database']}")
    print(f"Inputs: {json.dumps(inputs, ensure_ascii=False)}")
    print(f"Tropes to remove: {summary['operations']} ({summary['links']} links, all kept)")
    for row in plan.rows:
        print(f"  {row.name!r}  links {row.links}  justified {row.justified_links}  {row.trope_id}")
    print(f"Works left with no approved trope: {summary['works_left_without_an_approved_trope']}")
    print(f"Fingerprint: {fingerprint(plan.inputs, plan.rows, plan.left_without_trope)}")
    print(f"Report written to: {where}")
    print(f"The same as a table to read: {_beside(where, '.md')}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print("Review it, then: apply --report <that location> --expect-report-sha256 <that SHA-256> --backup-id <id>")


def _reviewed(db_manager: DatabaseManager, args: argparse.Namespace) -> tuple[Report, str]:
    where = location(args.report)
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    sha = report_store.sha256(data)
    print(f"Report: {where}  SHA-256 {sha}")
    check_report_pin(sha, args.expect_report_sha256)
    try:
        report = parse_report(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error
    target = database_label(db_manager.engine)
    print(f"Database: {target}")
    print(f"Report of {report.generated_at} against {report.database}, {len(report.rows)} tropes")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was changed. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: using a report generated against {report.database} (--accept-report-database).")
    return report, sha


def _record(where: str, payload: Mapping[str, Any]) -> None:
    try:
        report_store.create(where, (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    except report_store.ReportStoreError as error:
        print(f"WARNING: committed, but the record could not be written to {where}: {error}")
        return
    print(f"Record written to: {where}")


class CommitUnknownError(Exception):
    """The database failed at COMMIT: the change may or may not have landed."""


def _unknown_how_to_tell(what: str, report: Report) -> str:
    """How to tell whether a run whose COMMIT failed landed: by the decisions log, which holds for every
    operation and input (a fresh plan tells only for a landed apply of a --rule report)."""
    if what == "undo":
        return (
            f"It landed if the report's tropes are approved again and their last decision is an `accept` with the "
            f"reason {undo_reason(report)!r}; `undo --dry-run` then refuses with nothing to re-approve. If their last "
            f"decision is still the `remove` of this report, it did not."
        )
    return (
        f"It landed if the report's tropes are rejected and their last decision is a `remove` whose reason holds "
        f"'report {report.fingerprint[:16]}:' (runbook section 4); if they are still approved, it did not. For a "
        "--rule report a fresh plan also tells: 0 tropes selected means it landed. For a --list report the fresh "
        "plan refuses once it landed (those tropes are no longer approved): read the decisions."
    )


@contextmanager
def _committing(db_manager: DatabaseManager, what: str, report: Report):
    """A session that commits on leaving; an error at the COMMIT itself is `CommitUnknownError`."""
    reached = False
    try:
        with db_manager.get_session() as session:
            yield session
            reached = True
    except DBAPIError as error:
        if reached:
            raise CommitUnknownError(
                f"the database failed at COMMIT, so the state is unknown: {error.orig}. "
                + _unknown_how_to_tell(what, report)
            ) from error
        raise


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    report, sha = _reviewed(db_manager, args)
    record = _beside(location(args.report), ".applied.json")
    _refuse_taken(record)
    backup = args.backup_id.strip()
    # Said before anything is written, so the backup is on the operator's screen whatever happens next.
    print(f"Backup id: {backup}")
    print(f"Fingerprint: {report.fingerprint}")
    with _committing(db_manager, "apply", report) as session:
        results = apply_report(session, report)
    print(f"APPLIED, and read back as written: {len(results)} tropes removed, their links kept.")
    print(f"Backup id: {backup}")
    print(f"Fingerprint: {report.fingerprint}")
    _record(
        record,
        {
            "tool": TOOL_NAME,
            "applied": True,
            "report_sha256": sha,
            "fingerprint": report.fingerprint,
            "backup_id": backup,
            "database": report.database,
            "applied_at": datetime.now(UTC).isoformat(),
            "reason": removal_reason(report),
            "tropes": [{"trope_id": row.trope_id, "name": row.name} for row in report.rows],
        },
    )


def _print_undo(plan: UndoPlan) -> None:
    """The lists an undo and its dry run both print, line for line."""
    for row in plan.rows:
        print(f"  approved again: {row.name!r} ({row.trope_id})")
    for line in plan.grown:
        print(f"  changed since the apply (approved with it): {line}")
    if plan.left:
        print(f"LEFT AS THEY ARE: {len(plan.left)} tropes of the report:")
    for row, why in plan.left:
        print(f"  {row.name!r} ({row.trope_id}): {why}")


def _undo_dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    """What the undo would do now, in a read-only snapshot: no lock taken, nothing written, no record."""
    report, _sha = _reviewed(db_manager, args)
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry run's transaction is not READ ONLY; nothing was read")
        _require_schema(session)
        catalog = load_catalog(session)
        last = load_last_decisions(session, [UUID(row.trope_id) for row in report.rows])
        session.rollback()
    plan = check_undo(report, catalog, last)
    print(f"UNDO DRY RUN (nothing was changed): {len(plan.rows)} tropes would be approved again.")
    _print_undo(plan)
    print("The undo itself may differ if the catalog changes before it runs; it decides again under its locks.")


def _undo(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    if args.dry_run:
        _undo_dry_run(db_manager, args)
        return
    report, sha = _reviewed(db_manager, args)
    record = _beside(location(args.report), ".undone.json")
    _refuse_taken(record)
    print(f"Fingerprint: {report.fingerprint}")
    with _committing(db_manager, "undo", report) as session:
        plan = apply_undo(session, report)
    print(f"UNDONE: {len(plan.rows)} tropes approved again, with their links.")
    _print_undo(plan)
    _record(
        record,
        {
            "tool": TOOL_NAME,
            "undone": True,
            "report_sha256": sha,
            "fingerprint": report.fingerprint,
            "database": report.database,
            "undone_at": datetime.now(UTC).isoformat(),
            "reason": undo_reason(report),
            "tropes": [{"trope_id": row.trope_id, "name": row.name} for row in plan.rows],
            "changed_since_the_apply": list(plan.grown),
            "left": [{"trope_id": row.trope_id, "name": row.name, "why": why} for row, why in plan.left],
        },
    )


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(description="GH #377: take tropes out of use as one reviewed list.")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help="write the report; change nothing")
    source = plan.add_mutually_exclusive_group(required=True)
    source.add_argument("--rule", choices=sorted(RULE_CHOICES), help="select by a named rule")
    source.add_argument("--list", help="a file (local or gs://) of trope ids or exact names, one a line")
    plan.add_argument("--min-works", type=int, default=DEFAULT_MIN_WORKS, help="genre-mood-words: the threshold")
    plan.add_argument(
        "--except",
        dest="exceptions",
        help="with --rule: a file of trope ids or exact names the rule selects and the owner keeps",
    )
    plan.add_argument("--report", required=True, help="the report to create (never overwritten); .md beside it")
    for name, what in (("apply", "remove exactly the tropes in --report"), ("undo", "re-approve them")):
        sub = commands.add_parser(name, help=what)
        sub.add_argument("--report", required=True)
        sub.add_argument("--expect-report-sha256", help="required: the approved report's SHA-256")
        sub.add_argument("--accept-report-database", help="the report's 'database', when it is this one")
        if name == "apply":
            sub.add_argument("--backup-id", help="required: the id of the backup taken before this apply")
        else:
            sub.add_argument(
                "--dry-run", action="store_true", help="print what the undo would do now; read-only, no record"
            )
    return parser


def _check_arguments(args: argparse.Namespace) -> None:
    if args.command in ("apply", "undo") and not args.expect_report_sha256:
        raise RepairRefusedError(f"{args.command} needs --expect-report-sha256 <the approved report's SHA-256>")
    if args.command == "apply" and not (args.backup_id or "").strip():
        raise RepairRefusedError("apply needs --backup-id <the id of the backup taken for it> (runbook step 3)")


def main(argv: Sequence[str] | None = None, *, db_manager: DatabaseManager | None = None) -> int:
    """Operator entry point.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed), 2 when the database
        failed at COMMIT (the state is unknown).
    """
    args = build_parser().parse_args(argv)
    db_manager = db_manager or DatabaseManager()
    try:
        if db_manager.engine.dialect.name != "postgresql":
            raise RepairRefusedError("this tool only runs against PostgreSQL")
        _check_arguments(args)
        if args.command == "apply":
            _apply(db_manager, args)
        elif args.command == "undo":
            _undo(db_manager, args)
        else:
            _plan(db_manager, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except CommitUnknownError as unknown:
        print(f"UNKNOWN: {unknown}")
        return 2
    except DBAPIError as error:
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 0


if __name__ == "__main__":
    import sys

    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
