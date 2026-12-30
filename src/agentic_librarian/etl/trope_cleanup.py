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

MOVES (``plan --moves <file> [--leave <file>]``, the ADR-135 amendment of 30 Dec 2026). A genre-named row that
holds one real trope ("Dystopian": an oppressive society) is not renamed in place: the genre word would be free to
come back as a new trope, and its unjustified links (the book's genre word stored a second time) would be relabelled.
It is MOVED, a line ``Source name => Target name [| description]``:

1. the target is an approved trope: an existing one used as it is, or one this apply creates (description from
   the line, else the source's; embedding from its NAME, see `embed_name`, made before any session opens);
2. every justified link of the source (justification non-empty after trim) is added to the target with its
   justification and score, unless the leave file (``source name<TAB or |>work id``) names it or the target links
   that work already (left, and reported with why);
3. the source is removed as any report removes a trope (`service.remove`): its links, the moved ones too, stay
   stored and unread, so its undo and its history stay whole.

The report states one operation per LINK (work, source, target id or new target name, its text, ``move`` or
``leave`` and why), the shape GH #405's reassigning of single links will reuse. A plan refuses as a whole,
naming every problem: a malformed or repeated line; a source that does not resolve to one approved trope or is
named twice; a target that is rejected or proposed, that folds to its source, to another line's target spelled
otherwise or to an existing trope spelled otherwise, that another line removes, whose name the trope cleaner would
change, or whose folded name is a genre or mood on ``--min-works`` or more works (the rule would select it again);
a description for a target that exists; a leave line for a work the source does not link. The apply rebuilds the
whole plan from the database under the locks and refuses on any difference in a row, a target or a link; it
creates each new target ``proposed`` and approves it through `service.decide` (an ``accept`` by the owner: its
creation is in the decisions log, with no new decision kind and no migration), inserts the moved links, removes
the sources, and reads back every link of the table (before plus exactly the moved ones) before the commit. The
applied record lists the tropes created, with their ids, and the links added.

The undo of a move report takes a link off its target only while that (work, target) link holds the justification
and score the apply wrote: (work, target) is the table's key and the apply refused a work the target already
linked, so such a link is the one the apply added; the applied record, when readable, is cross-checked against
the report and the database and never widens what is taken. It re-approves each source as the removal undo does,
and takes a target this report created out of use (`service.remove`: rejected, kept, its decisions kept) when
nothing else is left on it and no trope aliases it; otherwise it is left approved and said. A move whose source or target
fails a structural fact is left whole and listed.

An error at COMMIT leaves the state unknown: the tool says so (exit 2) and how to tell from the decisions
log for that operation (a fresh plan tells only for an apply of a --rule report). The backup id and the fingerprint are printed before the apply starts
and again after it, so they are on screen if the record cannot be written.

The backup id. Every house runbook takes an on-demand backup before an apply that changes production
data; the house tools check only the report's SHA-256. This tool also refuses to apply without
``--backup-id`` and writes it into the applied record, so the record says where to go back to. It is
recorded, not checked against Cloud SQL.

SCHEMA (rule 11). Neither this tool's first branch nor the moves alter a model: the tool runs at head and is no migration gate, so
there is no earlier schema it must tolerate. Every statement names its columns.

Residuals:
- An idea search running while the apply commits can still list a removed name for up to the names
  cache's age (`ideas/names.py`, five minutes) in each process.
- A work whose only real tropes were removed shows no trope and is not re-enriched: the deep-pass
  check counts links of every status (`api/internal.py`, ADR-088). The plan counts such works.
- Moves: the plan makes no embedding call, so it cannot say how near a new name is to an approved trope; the
  owner judges the name. A target taken out of use by an undo is an owner's removal: a scout's proposal spelled
  like it is then rejected without a model call, as for any removed trope.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import Delete, Select, delete, insert, select, text, tuple_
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
from agentic_librarian.etl.tag_cleaning import clean_trope_name
from agentic_librarian.ideas.phrases import fold
from agentic_librarian.trope_vocab import service

TOOL_NAME = "trope-cleanup-377"
FORMAT_VERSION = 1

REMOVE = "remove"
OPERATIONS = {REMOVE: "Status rejected, no alias, links kept: unread until the owner re-approves it."}

GENRE_MOOD_RULE = "genre_mood_words"
LIST_RULE = "list"
MOVES_RULE = "moves"
RULE_CHOICES = {"genre-mood-words": GENRE_MOOD_RULE}
DEFAULT_MIN_WORKS = 10

# A move report's per-link operations (the shape GH #405's reassigning reuses: one link, one target).
MOVE, LEAVE = "move", "leave"
UNJUSTIFIED = "unjustified"
ON_THE_LEAVE_LIST = "on_the_leave_list"
ALREADY_ON_THE_TARGET = "already_on_the_target"
ALREADY_MOVED_HERE = "already_moved_here_by_this_plan"
LINK_ACTIONS: dict[str, tuple[str | None, ...]] = {
    MOVE: (None,),
    LEAVE: (UNJUSTIFIED, ON_THE_LEAVE_LIST, ALREADY_ON_THE_TARGET, ALREADY_MOVED_HERE),
}
LINK_FIELDS = (
    "action",
    "why",
    "work_id",
    "title",
    "source_trope_id",
    "source_name",
    "target_trope_id",
    "target_name",
    "justification",
    "relevance_score",
)
TARGET_FIELDS = ("name", "trope_id", "new", "status", "description", "has_embedding", "links")
_ARROW = "=>"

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
class LinkDetail:
    """One link with what a move carries over and the owner reads: its score, its text, the book's title."""

    trope_id: UUID
    work_id: UUID
    relevance_score: float
    justification: str | None
    title: str | None


@dataclass(frozen=True)
class Catalog:
    """The rows a plan is made from.

    Attributes:
        tropes: Every trope, in any status, by id.
        works: Every work's (genres, moods), by id.
        links: (trope id, work id, has a justification) of every link.
        details: For a move plan only, every link of the tropes its files name (`add_details`), by trope id.
    """

    tropes: Mapping[UUID, TropeFacts]
    works: Mapping[UUID, tuple[Sequence[str], Sequence[str]]]
    links: Sequence[tuple[UUID, UUID, bool]]
    details: Mapping[UUID, Sequence[LinkDetail]] = field(default_factory=dict)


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
    # A move plan only: each target (TARGET_FIELDS) and every link of each source (LINK_FIELDS).
    targets: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)


def _min_works(min_works: int) -> int:
    if isinstance(min_works, bool) or not isinstance(min_works, int) or min_works < 1:
        raise PlanError(f"--min-works must be a whole number of at least 1, not {min_works!r}")
    return min_works


def genre_mood_inputs(min_works: int = DEFAULT_MIN_WORKS, exceptions: Sequence[str] = ()) -> dict[str, Any]:
    """The genre-and-mood rule's inputs: its threshold, and the trope ids or exact names the owner keeps
    out of it (``--except``), as written.

    Raises:
        PlanError: The threshold is below 1.
    """
    inputs: dict[str, Any] = {"rule": GENRE_MOOD_RULE, "min_works": _min_works(min_works)}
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


def _lines(content: str) -> Iterable[tuple[int, str]]:
    # A leading byte order mark (Windows editors write one) is not part of the first name.
    for number, raw in enumerate(content.removeprefix("﻿").splitlines(), start=1):
        line = raw.strip()
        if line and not line.startswith("#"):
            yield number, line


def _refuse_file(what: str, problems: Sequence[str]) -> None:
    if problems:
        raise PlanError(f"the {what} cannot be read; nothing was planned:\n  " + "\n  ".join(problems))


def parse_moves(content: str) -> tuple[dict[str, Any], ...]:
    """The moves file: ``Source name => Target name`` a line, optionally `` | description`` for a new target.
    Lines that begin with ``#`` and blank lines are skipped.

    Raises:
        PlanError: Naming every malformed or repeated line, or a file that names no move.
    """
    moves: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: dict[tuple, int] = {}
    for number, line in _lines(content):
        arrows = line.count(_ARROW)
        if arrows != 1:
            problems.append(
                f"line {number}: more than one '=>': {line!r}"
                if arrows
                else f"line {number}: not 'Source name => Target name': {line!r}"
            )
            continue
        source, rest = (part.strip() for part in line.split(_ARROW))
        target, bar, description = (part.strip() for part in rest.partition("|"))
        if not source:
            problems.append(f"line {number}: no source name")
        elif not target:
            problems.append(f"line {number}: no target name")
        elif bar and not description:
            problems.append(f"line {number}: an empty description after '|'")
        else:
            entry = {"source": source, "target": target, "description": description if bar else None}
            key = tuple(entry.values())
            if key in seen:
                problems.append(f"line {number}: the same as line {seen[key]}")
            else:
                seen[key] = number
                moves.append(entry)
    _refuse_file("moves file", problems)
    if not moves:
        raise PlanError("the moves file names no move (only comments or blank lines)")
    return tuple(moves)


def parse_leave(content: str) -> tuple[dict[str, str], ...]:
    """The leave file: ``source name<TAB or |>work id`` a line, a link the owner keeps off the target.

    Raises:
        PlanError: Naming every malformed or repeated line.
    """
    entries: list[dict[str, str]] = []
    problems: list[str] = []
    seen: dict[tuple[str, str], int] = {}
    for number, line in _lines(content):
        separator = "\t" if "\t" in line else "|" if "|" in line else None
        source, _, work = (part.strip() for part in line.rpartition(separator)) if separator else ("", "", "")
        if not source:
            problems.append(f"line {number}: not 'source name<TAB or |>work id': {line!r}")
            continue
        try:
            work_id = str(UUID(work))
        except ValueError:
            problems.append(f"line {number}: {work!r} is not a work id")
            continue
        if (source, work_id) in seen:
            problems.append(f"line {number}: the same as line {seen[source, work_id]}")
            continue
        seen[source, work_id] = number
        entries.append({"source": source, "work_id": work_id})
    _refuse_file("leave file", problems)
    return tuple(entries)


def moves_inputs(
    moves: Sequence[Mapping[str, Any]], leave: Sequence[Mapping[str, str]] = (), min_works: int = DEFAULT_MIN_WORKS
) -> dict[str, Any]:
    """A move plan's inputs: the moves and the leave list as parsed, and the genre rule's threshold (a target
    the rule would select is refused).

    Raises:
        PlanError: The threshold is below 1.
    """
    return {
        "rule": MOVES_RULE,
        "min_works": _min_works(min_works),
        "moves": [dict(move) for move in moves],
        "leave": [dict(entry) for entry in leave],
    }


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


def _entry_trope_id(catalog: Catalog, entry: Any) -> UUID | None:
    """The trope an entry names: an id in any spelling `UUID` reads (case, hyphens), else an exact name; None."""
    try:
        trope_id = UUID(entry)
    except (TypeError, ValueError, AttributeError):
        return next((trope.id for trope in catalog.tropes.values() if trope.name == entry), None)
    return trope_id if trope_id in catalog.tropes else None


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


def _shape_problem(name: str) -> str | None:
    """Why a name is not one the house would store as a trope name, or None."""
    if " ".join(name.split()) != name:
        return "spaces at its ends or doubled inside"
    if _ARROW in name or "|" in name:
        return "it holds '=>' or '|'"
    cleaned = clean_trope_name(name)
    if cleaned != [name]:
        return f"the trope cleaner would make it {cleaned!r}"
    return None


def _move_problems(
    catalog: Catalog, inputs: Mapping[str, Any], sources: Mapping[str, UUID], min_works: int
) -> tuple[list[str], set[tuple[UUID, UUID]]]:
    """What the catalog refuses in a move plan's targets and leave list, and the (source, work) links to leave."""
    by_name = {trope.name: trope for trope in catalog.tropes.values()}
    by_fold: dict[str, list[TropeFacts]] = defaultdict(list)
    for trope in catalog.tropes.values():
        by_fold[fold(trope.name)].append(trope)
    counts = word_counts(catalog)
    moves = inputs["moves"]
    # By the trope each source resolves to, never the entry as written: an entry may be an id (review of #406).
    resolved = {
        number: catalog.tropes[sources[m["source"]]] for number, m in enumerate(moves, 1) if m["source"] in sources
    }
    source_ids = {trope.id: number for number, trope in resolved.items()}
    source_folds = {fold(trope.name): number for number, trope in resolved.items()}
    source_folds.update({fold(m["source"]): n for n, m in enumerate(moves, 1) if fold(m["source"]) not in source_folds})
    spellings: dict[str, tuple[str, int]] = {}
    descriptions: dict[str, tuple[str, int]] = {}
    problems: list[str] = []
    for number, move in enumerate(moves, start=1):
        source = catalog.tropes.get(sources[move["source"]]) if move["source"] in sources else None
        if source is not None and source.status != service.APPROVED:
            problems.append(f"move {number}: {source.name!r} is {source.status}; only an approved trope can be moved")
        target, folded = move["target"], fold(move["target"])
        if shape := _shape_problem(target):
            problems.append(f"move {number}: target {target!r} is not a clean trope name ({shape})")
        if folded in {fold(move["source"]), fold(resolved[number].name) if number in resolved else None}:
            problems.append(f"move {number}: target {target!r} is the same as its source after folding")
        count = counts.get(folded)
        if count and count.works_with_the_word >= min_works:
            problems.append(
                f"move {number}: target {target!r} is a genre or mood on {count.works_with_the_word} works "
                f"(at least {min_works}: the genre rule would select it again)"
            )
        existing = by_name.get(target)
        other = source_ids.get(existing.id) if existing is not None else None
        if other is None:
            other = source_folds.get(folded)
        if other not in (None, number):
            problems.append(f"move {number}: target {target!r} is itself moved by move {other}")
        first = spellings.setdefault(folded, (target, number))
        if first[0] != target:
            problems.append(
                f"move {number}: target {target!r} is the same target as move {first[1]} spelled another way "
                f"({first[0]!r}); spell it the same"
            )
        if existing is not None:
            if existing.status != service.APPROVED:
                problems.append(
                    f"move {number}: target {target!r} is {existing.status}; only an approved trope can take links "
                    "(choose another name, or decide that trope first)"
                )
            if move["description"] is not None:
                problems.append(
                    f"move {number}: target {target!r} already exists and is used as it is; drop the description"
                )
        else:
            if near := sorted(by_fold.get(folded, ()), key=lambda t: (t.name, str(t.id))):
                listed = "; ".join(f"{t.name!r} ({t.id}, {t.status})" for t in near)
                problems.append(
                    f"move {number}: target {target!r} differs from the existing trope {listed} in case or "
                    "punctuation only; name it exactly"
                )
            if move["description"] is not None:
                given = descriptions.setdefault(target, (move["description"], number))
                if given[0] != move["description"]:
                    problems.append(f"move {number}: target {target!r} has another description in move {given[1]}")
    leave: set[tuple[UUID, UUID]] = set()
    # A leave line names its source as the moves file wrote it, or by the trope's name the table shows.
    named = {move["source"]: sources.get(move["source"]) for move in moves}
    named.update({trope.name: trope.id for trope in resolved.values() if trope.name not in named})
    for number, entry in enumerate(inputs.get("leave") or (), start=1):
        if entry.get("source") in named:
            source_id = named[entry["source"]]
            if source_id is None:
                continue  # its source is refused above
        elif (source_id := _entry_trope_id(catalog, entry.get("source"))) not in source_ids:
            problems.append(f"leave {number}: {entry.get('source')!r} is not a source of the moves file")
            continue
        try:
            work_id = UUID(entry.get("work_id"))
        except (TypeError, ValueError, AttributeError):
            problems.append(f"leave {number}: {entry.get('work_id')!r} is not a work id")
            continue
        if not any(link.work_id == work_id for link in catalog.details.get(source_id, ())):
            problems.append(f"leave {number}: {entry['source']!r} links no work {work_id}")
            continue
        leave.add((source_id, work_id))
    return problems, leave


def _build_moves(
    catalog: Catalog, inputs: Mapping[str, Any]
) -> tuple[dict[UUID, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """A move plan: (the sources, by id, with why; the targets; every link of every source with its operation).

    Raises:
        PlanError: Naming every problem: a source that does not resolve to one approved trope or is named twice,
            a target that is not approved, that the genre rule would select, that equals its source or another
            target spelled otherwise, that another move removes, or whose name is not clean; a leave line for a
            work the source does not link.
    """
    moves = list(inputs.get("moves") or ())
    if not moves:
        raise PlanError("the moves file names no move")
    resolved, problems = _resolve(catalog, [move["source"] for move in moves])
    sources = {entry: trope_id for trope_id, entry in resolved.items()}
    more, leave = _move_problems(catalog, inputs, sources, inputs["min_works"])
    problems += more
    if problems:
        raise PlanError("the moves cannot be planned; nothing was planned:\n  " + "\n  ".join(problems))

    by_name = {trope.name: trope for trope in catalog.tropes.values()}
    targets: dict[str, dict[str, Any]] = {}
    for move in moves:
        name = move["target"]
        if name in targets:
            continue
        existing = by_name.get(name)
        if existing is not None:
            targets[name] = {
                "name": name,
                "trope_id": str(existing.id),
                "new": False,
                "status": existing.status,
                "description": existing.description,
                "has_embedding": existing.has_embedding,
                "links": len(catalog.details.get(existing.id, ())),
            }
        else:
            given = next((m["description"] for m in moves if m["target"] == name and m["description"]), None)
            targets[name] = {
                "name": name,
                "trope_id": None,
                "new": True,
                "status": None,
                "description": given if given is not None else catalog.tropes[sources[move["source"]]].description,
                "has_embedding": False,
                "links": 0,
            }

    links: list[dict[str, Any]] = []
    moved_here: dict[str, set[UUID]] = defaultdict(set)
    # Sorted, so that of two sources moving the same book into one target the same one always wins.
    for move in sorted(moves, key=lambda m: (m["target"], m["source"])):
        source_id, target = sources[move["source"]], targets[move["target"]]
        on_target = (
            {link.work_id for link in catalog.details.get(UUID(target["trope_id"]), ())}
            if target["trope_id"]
            else set()
        )
        for link in sorted(catalog.details.get(source_id, ()), key=lambda d: str(d.work_id)):
            if not (link.justification or "").strip():
                why = UNJUSTIFIED
            elif (source_id, link.work_id) in leave:
                why = ON_THE_LEAVE_LIST
            elif link.work_id in on_target:
                why = ALREADY_ON_THE_TARGET
            elif link.work_id in moved_here[target["name"]]:
                why = ALREADY_MOVED_HERE
            else:
                why = None
                moved_here[target["name"]].add(link.work_id)
            links.append(
                {
                    "action": LEAVE if why else MOVE,
                    "why": why,
                    "work_id": str(link.work_id),
                    "title": link.title or "",
                    "source_trope_id": str(source_id),
                    "source_name": catalog.tropes[source_id].name,
                    "target_trope_id": target["trope_id"],
                    "target_name": target["name"],
                    "justification": link.justification,
                    "relevance_score": link.relevance_score,
                }
            )
    links.sort(key=lambda x: (x["source_name"].casefold(), x["source_trope_id"], x["title"].casefold(), x["work_id"]))
    chosen = {sources[move["source"]]: {"moved_to": move["target"]} for move in moves}
    return chosen, sorted(targets.values(), key=lambda t: t["name"]), links


def moved_works(links: Iterable[Mapping[str, Any]]) -> set[UUID]:
    """The works a move plan adds a link to."""
    return {UUID(link["work_id"]) for link in links if link["action"] == MOVE}


def select_tropes(catalog: Catalog, inputs: Mapping[str, Any]) -> dict[UUID, dict[str, Any]]:
    """The tropes the inputs select (for moves: the sources), each with why.

    Raises:
        PlanError: Inputs of no known rule, or a list or moves that do not resolve.
    """
    if inputs.get("rule") == GENRE_MOOD_RULE:
        return _select_rule(catalog, inputs)
    if inputs.get("rule") == LIST_RULE:
        return _select_list(catalog, inputs.get("entries") or ())
    if inputs.get("rule") == MOVES_RULE:
        return _build_moves(catalog, inputs)[0]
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
    targets: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    if inputs.get("rule") == MOVES_RULE:
        chosen, targets, links = _build_moves(catalog, inputs)
    else:
        chosen = select_tropes(catalog, inputs)
    counts = _link_counts(catalog)
    rows = _sorted(build_row(catalog, trope_id, why, counts) for trope_id, why in chosen.items())
    if unread := _unread_links(rows, links) if inputs.get("rule") == MOVES_RULE else []:
        raise PlanError(
            "the links read for a move are not every link of its source; nothing was planned:\n  " + "\n  ".join(unread)
        )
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
        works_left_without(catalog, chosen, moved_works(links)),
        targets,
        links,
    )


def _unread_links(rows: Iterable[Row], links: Iterable[Mapping[str, Any]]) -> list[str]:
    """Each source whose links read for the move (`add_details`) are not as many as the catalog stores for it: a
    move that silently read none would remove the source and move nothing (review of b7dc6774)."""
    read = Counter(link["source_trope_id"] for link in links)
    return [
        f"{row.name!r} ({row.trope_id}): {row.links} links stored, {read[row.trope_id]} read for the move"
        for row in rows
        if read[row.trope_id] != row.links
    ]


def works_left_without(catalog: Catalog, removed: Iterable[UUID], gained: Iterable[UUID] = ()) -> tuple[str, ...]:
    """The works that link an approved trope now and would link none once ``removed`` are removed; a work in
    ``gained`` gets a link to an approved trope (a move's target) and so is never left bare."""
    approved = {t.id for t in catalog.tropes.values() if t.status == service.APPROVED}
    kept = approved - set(removed)
    before, after = set(), set(gained)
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
        if report.inputs.get("rule") == MOVES_RULE:
            _chosen, targets, links = _build_moves(catalog, report.inputs)
            lines += _move_differences(report, targets, links)
    left = works_left_without(catalog, [UUID(row.trope_id) for row in report.rows], moved_works(report.links))
    if left != report.left_without_trope:
        lines.append(
            f"works left with no approved trope: {len(report.left_without_trope)} in the report, {len(left)} now "
            f"(now: {', '.join(left) or 'none'})"
        )
    _refuse(lines)
    return list(report.rows)


def _changes(was: Mapping[str, Any], now: Mapping[str, Any], names: Sequence[str]) -> str:
    return "; ".join(f"{name}: {was[name]!r} -> {now[name]!r}" for name in names if was[name] != now[name])


def _link_key(link: Mapping[str, Any]) -> tuple[str, str]:
    return str(link.get("source_trope_id")), str(link.get("work_id"))


def _move_differences(
    report: Report, targets: Sequence[Mapping[str, Any]], links: Sequence[Mapping[str, Any]]
) -> list[str]:
    """Every target and link of a move report that the database no longer gives, named."""
    lines: list[str] = []
    was_targets, now_targets = {t["name"]: t for t in report.targets}, {t["name"]: t for t in targets}
    for name in sorted(was_targets.keys() | now_targets.keys()):
        was, now = was_targets.get(name), now_targets.get(name)
        if was is None or now is None:
            lines.append(f"target {name!r}: {'not in the report' if was is None else 'no longer planned'}")
        elif changed := _changes(was, now, TARGET_FIELDS):
            lines.append(f"target {name!r}: {changed}")
    was_links, now_links = {_link_key(x): x for x in report.links}, {_link_key(x): x for x in links}
    for key in sorted(now_links.keys() - was_links.keys()):
        link = now_links[key]
        lines.append(
            f"link now planned, not in the report: {link['source_name']!r} on {link['work_id']} ({link['title']!r})"
        )
    for key in sorted(was_links.keys() - now_links.keys()):
        link = was_links[key]
        lines.append(f"link in the report, gone now: {link['source_name']!r} on {link['work_id']} ({link['title']!r})")
    for key in sorted(was_links.keys() & now_links.keys()):
        if changed := _changes(was_links[key], now_links[key], LINK_FIELDS):
            link = was_links[key]
            lines.append(f"link {link['source_name']!r} on {link['work_id']} ({link['title']!r}): {changed}")
    return lines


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
        if why := _not_as_applied(row, now, last.get(trope_id), reason):
            plan.left.append((row, why))
        else:
            plan.rows.append(row)
            if grown := _grown(row, now):
                plan.grown.append(grown)
    if not plan.rows:
        lines = [f"{row.name!r} ({row.trope_id}): {why}" for row, why in plan.left]
        raise RepairRefusedError(
            "no trope of the report can be re-approved; nothing was changed:\n  " + "\n  ".join(lines)
        )
    return plan


def _not_as_applied(row: Row, now: Row | None, decided: tuple[str, str, str] | None, reason: str) -> str | None:
    """Why a removed trope is no longer as this report's apply left it in its structure, or None."""
    if now is None:
        return "no longer exists"
    if now.name != row.name:
        return f"renamed to {now.name!r}"
    if decided != (service.REMOVE, service.OWNER, reason):
        what = "none" if decided is None else f"{decided[0]} by {decided[1]}"
        return f"its last decision is not this report's removal (it is: {what})"
    if now.status != service.REJECTED or now.alias_to is not None:
        return f"is {now.status} with alias {now.alias_to} since the apply"
    return None


def _grown(row: Row, now: Row) -> str | None:
    changed = _changes(row.facts(), now.facts(), [n for n in row.facts() if n not in ("status", "alias_to")])
    return f"{row.name!r} ({row.trope_id}): {changed}" if changed else None


@dataclass(frozen=True)
class MoveUndoPlan:
    """What the undo of a move report does.

    Attributes:
        sources: The removed sources it re-approves.
        links: The links it takes off their target: exactly the report's moved links that are still on the target
            with the justification and score the apply wrote (``target_trope_id`` filled in for a new target).
        targets_removed: (name, id) of the targets this report created that hold nothing else: taken out of use.
        targets_kept: (name, id, why) of the targets this report created that it leaves approved.
        left: (what, why) of the moves and links it leaves as they are.
        grown: What changed on a re-approved source since the apply, as `UndoPlan.grown`.
    """

    sources: list[Row]
    links: list[dict[str, Any]]
    targets_removed: list[tuple[str, str]]
    targets_kept: list[tuple[str, str, str]]
    left: list[tuple[str, str]]
    grown: list[str]


def move_target_ids(report: Report, catalog: Catalog) -> dict[str, UUID | None]:
    """Each target's id now: an existing one's from the report, a new one's by its exact name (None: none)."""
    by_name = {trope.name: trope.id for trope in catalog.tropes.values()}
    return {
        target["name"]: UUID(target["trope_id"]) if target["trope_id"] else by_name.get(target["name"])
        for target in report.targets
    }


def applied_moves_record(report: Report, created: Mapping[str, UUID]) -> dict[str, Any]:
    """What a move apply adds to its applied record: the tropes it created, with their ids, and the links it added."""
    return {
        "targets_created": [{"name": name, "trope_id": str(created[name])} for name in sorted(created)],
        "links_added": [
            {"work_id": link["work_id"], "source_trope_id": link["source_trope_id"], "target_name": link["target_name"]}
            for link in sorted(report.links, key=_link_key)
            if link["action"] == MOVE
        ],
    }


def _check_record(report: Report, record: Mapping[str, Any], ids: Mapping[str, UUID | None]) -> None:
    """The applied record must say what the report says was added, and name the tropes the database holds."""
    problems = []
    if record.get("fingerprint", report.fingerprint) != report.fingerprint:
        problems.append(f"its fingerprint is {record.get('fingerprint')!r}, the report's {report.fingerprint!r}")
    expected = applied_moves_record(report, {})
    if record.get("links_added") != expected["links_added"]:
        problems.append("its links_added are not the report's moved links")
    created = {t.get("name"): t.get("trope_id") for t in record.get("targets_created") or () if isinstance(t, dict)}
    new = {target["name"] for target in report.targets if target["new"]}
    if set(created) != new:
        problems.append(f"it names the new tropes {sorted(created)}, the report {sorted(new)}")
    problems += [
        f"it names {name!r} as {trope_id}, the database holds {ids.get(name)}"
        for name, trope_id in sorted(created.items())
        if name in new and trope_id != str(ids.get(name))
    ]
    if problems:
        raise RepairRefusedError(
            "the applied record beside the report does not match it or the database; nothing was changed:\n  "
            + "\n  ".join(problems)
        )


def check_undo_moves(
    report: Report,
    catalog: Catalog,
    last: Mapping[UUID, tuple[str, str, str]],
    record: Mapping[str, Any] | None = None,
) -> MoveUndoPlan:
    """What the undo of a move report does. Structural facts decide, per move: the source as `check_undo` requires
    it; the target with the same id and name, approved with no alias, and, for one this report created, its last
    decision this report's creation. A moved link is taken off its target only while that target link holds the
    justification and score the apply wrote: (work, target) is the table's key and the apply refused a work the
    target already linked, so such a link is the one the apply added. A move that fails a fact is left whole; a
    link that changed is left; a created target is taken out of use only when nothing else is left on it.

    Args:
        report: The applied move report.
        catalog: The catalog now, with the details of the sources and targets (`add_details`).
        last: The last logged decision of each source and target.
        record: The applied record, when it could be read: cross-checked, never widening what is taken.

    Raises:
        RepairRefusedError: The record differs from the report or the database, or nothing can be undone.
    """
    ids = move_target_ids(report, catalog)
    if record is not None:
        _check_record(report, record, ids)
    counts = _link_counts(catalog)
    removed, created = removal_reason(report), creation_reason(report)
    target_why: dict[str, str | None] = {}
    for target in report.targets:
        name, trope_id = target["name"], ids[target["name"]]
        now = catalog.tropes.get(trope_id) if trope_id else None
        decided = last.get(trope_id) if trope_id else None
        if now is None:
            target_why[name] = f"the target {name!r} no longer exists"
        elif now.name != name:
            target_why[name] = f"the target {name!r} was renamed to {now.name!r}"
        elif now.status != service.APPROVED or now.alias_to is not None:
            target_why[name] = f"the target {name!r} is {now.status} since the apply"
        elif target["new"] and decided != (service.ACCEPT, service.OWNER, created):
            what = "none" if decided is None else f"{decided[0]} by {decided[1]}"
            target_why[name] = f"the target {name!r}'s last decision is not this report's creation (it is: {what})"
        else:
            target_why[name] = None
    plan = MoveUndoPlan([], [], [], [], [], [])
    taken: dict[str, set[UUID]] = defaultdict(set)
    for row in report.rows:
        target = row.why["moved_to"]
        now = build_row(catalog, UUID(row.trope_id), row.why, counts)
        if why := _not_as_applied(row, now, last.get(UUID(row.trope_id)), removed) or target_why[target]:
            plan.left.append((f"the move {row.name!r} => {target!r}", why))
            continue
        plan.sources.append(row)
        if grown := _grown(row, now):
            plan.grown.append(grown)
        on_target = {link.work_id: link for link in catalog.details.get(ids[target], ())}
        for link in report.links:
            if link["source_trope_id"] != row.trope_id or link["action"] != MOVE:
                continue
            what = f"the link {row.name!r} => {target!r} on {link['work_id']} ({link['title']!r})"
            held = on_target.get(UUID(link["work_id"]))
            if held is None:
                plan.left.append((what, "gone from the target since the apply"))
                continue
            now_link = {"justification": held.justification, "relevance_score": held.relevance_score}
            if changed := _changes(link, now_link, ("justification", "relevance_score")):
                plan.left.append((what, f"changed since the apply: {changed}"))
                continue
            plan.links.append({**link, "target_trope_id": str(ids[target])})
            taken[target].add(held.work_id)
    for target in report.targets:
        name, trope_id = target["name"], ids[target["name"]]
        if not target["new"] or target_why[name]:
            continue
        remaining = len(catalog.details.get(trope_id, ())) - len(taken[name])
        # A rejected spelling aliased to it since would point at a retired row (review of #406).
        aliases = sum(1 for trope in catalog.tropes.values() if trope.alias_to == trope_id)
        if remaining:
            plan.targets_kept.append((name, str(trope_id), f"it holds {remaining} links this undo does not take"))
        elif aliases:
            plan.targets_kept.append((name, str(trope_id), f"{aliases} other tropes are aliases of it"))
        else:
            plan.targets_removed.append((name, str(trope_id)))
    if not plan.sources:
        lines = [f"{what}: {why}" for what, why in plan.left]
        raise RepairRefusedError("nothing of the report can be undone; nothing was changed:\n  " + "\n  ".join(lines))
    return plan


def removal_reason(report: Report) -> str:
    """The reason each removal logs: it names the report, so its undo knows its own removals."""
    if report.inputs.get("rule") == GENRE_MOOD_RULE:
        why = f"a genre or mood word on {report.inputs['min_works']} or more works"
    elif report.inputs.get("rule") == MOVES_RULE:
        why = "its justified links moved to a properly named trope by the owner's list"
    else:
        why = "listed by the owner"
    return f"GH #377 trope clean-up, report {report.fingerprint[:16]}: {why}."


def creation_reason(report: Report) -> str:
    """The reason the accept of a trope a move report creates logs: its undo knows the tropes it created."""
    return f"GH #377 trope clean-up, report {report.fingerprint[:16]}: created by the owner's list to take moved links."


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
    targets: tuple[dict[str, Any], ...] = ()
    links: tuple[dict[str, Any], ...] = ()


def fingerprint(
    inputs: Mapping[str, Any],
    rows: Iterable[Row],
    left_without_trope: Iterable[str] = (),
    targets: Iterable[Mapping[str, Any]] = (),
    links: Iterable[Mapping[str, Any]] = (),
) -> str:
    """SHA-256 over the inputs, every row (``why`` included) and the works the plan leaves with no approved
    trope, in a canonical form; for a move report also every target and link. A removal report's canonical form
    is the one it had before moves existed, so the reports applied then still verify."""
    import hashlib

    canonical_form: dict[str, Any] = {
        "inputs": inputs,
        "rows": [row.to_json() for row in _sorted(rows)],
        "works_left_without_an_approved_trope": sorted(left_without_trope),
    }
    if inputs.get("rule") == MOVES_RULE:
        canonical_form["targets"] = sorted(targets, key=lambda target: str(target.get("name")))
        canonical_form["links"] = sorted(links, key=_link_key)
    canonical = json.dumps(
        canonical_form,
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
        **(
            {
                "links_moved": sum(link["action"] == MOVE for link in plan.links),
                "links_left": sum(link["action"] == LEAVE for link in plan.links),
                "new_targets": sum(bool(target["new"]) for target in plan.targets),
            }
            if plan.inputs.get("rule") == MOVES_RULE
            else {}
        ),
    }


MOVE_OPERATIONS = {
    **OPERATIONS,
    MOVE: "The link is added to the target with its justification and score; the source keeps its own, unread.",
    LEAVE: "The link stays on the source only, stored and unread.",
}


def serialize_report(plan: Plan, *, generated_at: str, database: str) -> str:
    """Render the report the owner reviews and ``apply`` reads back."""
    moves = plan.inputs.get("rule") == MOVES_RULE
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "inputs": plan.inputs,
        "catalog": plan.catalog_size,
        "summary": _summary(plan),
        "operations": MOVE_OPERATIONS if moves else OPERATIONS,
        "works_left_without_an_approved_trope": list(plan.left_without_trope),
        "fingerprint": fingerprint(plan.inputs, plan.rows, plan.left_without_trope, plan.targets, plan.links),
        "rows": [row.to_json() for row in plan.rows],
        **({"targets": plan.targets, "links": plan.links} if moves else {}),
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _target_from_json(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) != set(TARGET_FIELDS):
        raise ReportError(f"a target is malformed: {item!r}")
    if (
        not isinstance(item["name"], str)
        or not isinstance(item["new"], bool)
        or (item["trope_id"] is None) != item["new"]
    ):
        raise ReportError(f"a target is malformed: {item!r}")
    if item["trope_id"] is not None:
        _uuid(item["trope_id"], "a target's trope id")
    if not isinstance(item["links"], int) or isinstance(item["links"], bool):
        raise ReportError(f"a target's link count is malformed: {item!r}")
    return item


def _link_from_json(item: Any, targets: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) != set(LINK_FIELDS):
        raise ReportError(f"a link is malformed: {item!r}")
    if item["action"] not in LINK_ACTIONS or item["why"] not in LINK_ACTIONS[item["action"]]:
        raise ReportError(
            f"a link has action {item['action']!r} with why {item['why']!r}; this tool only does "
            f"{', '.join(LINK_ACTIONS)}. The report was edited: run a new plan."
        )
    _uuid(item["work_id"], "a link's work id")
    _uuid(item["source_trope_id"], "a link's source id")
    target = targets.get(item["target_name"])
    if target is None or item["target_trope_id"] != target["trope_id"]:
        raise ReportError(f"a link names a target the report does not: {item!r}")
    score = item["relevance_score"]
    if not isinstance(score, int | float) or isinstance(score, bool):
        raise ReportError(f"a link's score is malformed: {item!r}")
    return item


def _uuid(value: Any, what: str) -> None:
    try:
        UUID(value)
    except (TypeError, ValueError, AttributeError) as error:
        raise ReportError(f"{what} is not a UUID: {value!r}") from error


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
    targets: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    if payload["inputs"].get("rule") == MOVES_RULE:
        targets, links = payload.get("targets"), payload.get("links")
        if not isinstance(targets, list) or not isinstance(links, list):
            raise ReportError("a move report has no valid 'targets' and 'links'")
        if not all(isinstance(item, dict) for item in (*targets, *links)):
            raise ReportError("a move report's targets or links are malformed")
    if payload["fingerprint"] != fingerprint(payload["inputs"], rows, left, targets, links):
        raise ReportError(
            "the rows, inputs, works left bare, targets or links do not match the report's own fingerprint: the "
            "report was edited after it was written. Run a new plan and review that report."
        )
    by_name = {target["name"]: _target_from_json(target) for target in targets}
    if len(by_name) != len(targets):
        raise ReportError("a target is listed more than once")
    links = [_link_from_json(link, by_name) for link in links]
    if len({_link_key(link) for link in links}) != len(links):
        raise ReportError("a link is listed more than once")
    if payload["inputs"].get("rule") == MOVES_RULE:
        sources = {row.trope_id for row in rows}
        if any(link["source_trope_id"] not in sources for link in links) or any(
            row.why.get("moved_to") not in by_name for row in rows
        ):
            raise ReportError("a move report's links, rows and targets do not name one another")
    if payload["summary"].get("operations") != len(rows):
        raise ReportError(f"summary.operations is {payload['summary'].get('operations')!r}, not {len(rows)}")
    return Report(
        payload["generated_at"],
        payload["database"],
        payload["inputs"],
        tuple(rows),
        payload["fingerprint"],
        tuple(sorted(left)),
        tuple(targets),
        tuple(links),
    )


def _cell(value: object) -> str:
    return " ".join(str(value).replace("\\", "\\\\").replace("|", r"\|").split())


def reading_list(plan: Plan, *, generated_at: str, database: str, report_sha256: str = "") -> str:
    """The same rows for a person to read: one line a trope. Its first lines name the SHA-256 of the report
    it was written with, which is what an apply pins."""
    if plan.inputs["rule"] == MOVES_RULE:
        return _moves_reading_list(plan, generated_at=generated_at, database=database, report_sha256=report_sha256)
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


def _table(head: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    return [
        f"| {' | '.join(head)} |",
        f"|{'|'.join(['---'] * len(head))}|",
        *(f"| {' | '.join(_cell(value) for value in row)} |" for row in rows),
    ]


def _moved_and_left(links: Iterable[Mapping[str, Any]], source_id: str) -> tuple[int, str]:
    """A source's moved links, and its left ones with why: "3: 2 unjustified, 1 on the leave list"."""
    own = [link for link in links if link["source_trope_id"] == source_id]
    why = Counter(link["why"] for link in own if link["action"] == LEAVE)
    left = ", ".join(f"{count} {reason.replace('_', ' ')}" for reason in LINK_ACTIONS[LEAVE] if (count := why[reason]))
    return sum(link["action"] == MOVE for link in own), f"{sum(why.values())}: {left}" if why else "0"


def _moves_reading_list(plan: Plan, *, generated_at: str, database: str, report_sha256: str) -> str:
    """A move plan for the owner: every target, every source and what removing it does, every link with its book
    and its text, so a line can be struck into the leave file."""
    summary = _summary(plan)
    new = {target["name"] for target in plan.targets if target["new"]}
    lines = [
        "# Genre rows whose real links move to a properly named trope (GH #377)",
        "",
        f"Report SHA-256: `{report_sha256}` (the JSON beside this table; an apply pins it).",
        "",
        f"Plan of {generated_at} against `{database}`. Nothing was changed.",
        "",
        "Each source's justified links are added to its target with their justification and score. Then the source "
        "is removed as the clean-up removes a trope: rejected, no alias, every link of it kept, unread. To keep a "
        "link off the target, add `source name<TAB>work id` to a --leave file and plan again.",
        "",
        f"{summary['links_moved']} links move, {summary['links_left']} stay behind. New tropes: "
        f"{summary['new_targets']}. Works left with no approved trope: {summary['works_left_without_an_approved_trope']}. "
        f"Catalog: {plan.catalog_size['works']} works, {plan.catalog_size['approved_tropes']} approved tropes.",
        "",
        "## Targets",
        "",
        *_table(
            ("Target", "New or existing", "Links now", "Description", "Trope id"),
            (
                (t["name"], "new" if t["new"] else "existing", t["links"], t["description"] or "", t["trope_id"] or "")
                for t in plan.targets
            ),
        ),
        "",
        "## Sources, removed after the move",
        "",
        *_table(
            (
                "Source",
                "Moves to",
                "Works linking it",
                "Justified",
                "Moved",
                "Left, and why",
                "On works with the word",
                "Justified, work lacks the word",
                "Description",
                "Trope id",
            ),
            (
                (
                    row.name,
                    row.why.get("moved_to", ""),
                    row.links,
                    row.justified_links,
                    *_moved_and_left(plan.links, row.trope_id),
                    row.links_on_works_with_the_word,
                    row.justified_links_on_works_without_the_word,
                    (row.description or "")[:90],
                    row.trope_id,
                )
                for row in plan.rows
            ),
        ),
        "",
        "## Links",
        "",
        *_table(
            ("Source", "Target", "Book", "Justification", "Action", "Why", "Work id"),
            (
                (
                    link["source_name"],
                    f"{link['target_name']} (new)" if link["target_name"] in new else link["target_name"],
                    link["title"],
                    (link["justification"] or "").strip(),
                    link["action"],
                    (link["why"] or "").replace("_", " "),
                    link["work_id"],
                )
                for link in plan.links
            ),
        ),
    ]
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


def link_details_select(trope_ids: Sequence[UUID]) -> Select:
    """Every link of these tropes with its score, its text and the book's title."""
    return (
        select(WorkTrope.trope_id, WorkTrope.work_id, WorkTrope.relevance_score, WorkTrope.justification, Work.title)
        .join(Work, Work.id == WorkTrope.work_id)
        .where(WorkTrope.trope_id.in_(list(trope_ids)))
    )


def add_details(session: Session, catalog: Catalog, inputs: Mapping[str, Any]) -> Catalog:
    """For a move plan, the catalog with every link of each trope its files name (by exact name or id); any
    other catalog as it is, unread."""
    if inputs.get("rule") != MOVES_RULE:
        return catalog
    entries = {move[key] for move in inputs.get("moves") or () for key in ("source", "target")}
    # Resolved as `_resolve` resolves a source: an id in any spelling UUID() reads (review of b7dc6774: an
    # uppercase id loaded no links, and the plan removed the source moving none).
    ids = sorted({trope_id for entry in entries if (trope_id := _entry_trope_id(catalog, entry))}, key=str)
    details: dict[UUID, list[LinkDetail]] = defaultdict(list)
    if ids:
        for row in session.execute(link_details_select(ids)):
            details[row[0]].append(LinkDetail(*row))
    return replace(catalog, details={trope_id: tuple(links) for trope_id, links in details.items()})


def load_link_rows(session: Session) -> set[tuple[UUID, UUID, float, str | None]]:
    """Every link as (trope id, work id, score, justification): what a move's read-back compares."""
    statement = select(WorkTrope.trope_id, WorkTrope.work_id, WorkTrope.relevance_score, WorkTrope.justification)
    return {tuple(row) for row in session.execute(statement)}


def delete_links_statement(pairs: Sequence[tuple[UUID, UUID]]) -> Delete:
    """Delete exactly these (work id, trope id) links."""
    return delete(WorkTrope).where(tuple_(WorkTrope.work_id, WorkTrope.trope_id).in_(list(pairs)))


def embed_name(name: str) -> list[float]:
    """A new trope's embedding, made as every trope's is: from its name alone, by the application's shared embed
    function (`scouts.utils.get_cached_embedding`, the model `EMBED_MODEL`), which needs ``GEMINI_API_KEY``. The
    scout lookup (`TropeManager.standardize_trope`) and the fallback writer embed the name, never the description,
    and matching compares a scout's name with those vectors: the source's vector is the genre word's, not the
    new name's, so it is not copied."""
    from agentic_librarian.scouts.utils import EMBED_MODEL, get_cached_embedding

    return [float(value) for value in get_cached_embedding(EMBED_MODEL, name)]


def embed_new_targets(report: Report) -> dict[str, list[float]]:
    """The embedding of each target the report creates, made before any session opens: a failure refuses the
    apply with nothing written, and no lock is held across a network call.

    Raises:
        RepairRefusedError: An embedding could not be made, or is not of the stored size.
    """
    vectors: dict[str, list[float]] = {}
    for target in report.targets:
        if not target["new"]:
            continue
        name = target["name"]
        try:
            vector = list(embed_name(name))
        except Exception as error:  # noqa: BLE001 - any failure of the call refuses the run before a write
            raise RepairRefusedError(
                f"the embedding of the new trope {name!r} could not be made, so nothing was changed: {error}"
            ) from error
        if len(vector) != service.EMBEDDING_DIMENSIONS:
            raise RepairRefusedError(
                f"the embedding of the new trope {name!r} has {len(vector)} dimensions, not "
                f"{service.EMBEDDING_DIMENSIONS}; nothing was changed"
            )
        vectors[name] = vector
    return vectors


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


def _create_targets(session: Session, report: Report, embeddings: Mapping[str, Sequence[float]]) -> dict[str, UUID]:
    """Create each new target and approve it through the service, so its creation is in the decisions log
    (inserted ``proposed`` for a moment of this transaction, under the decision lock: no discriminator sees it)."""
    created: dict[str, UUID] = {}
    reason = creation_reason(report)
    for target in report.targets:
        if not target["new"]:
            continue
        name = target["name"]
        if name not in embeddings:
            raise RepairRefusedError(f"no embedding was made for the new trope {name!r}; nothing was changed")
        trope_id = session.execute(
            insert(Trope)
            .values(
                name=name,
                description=target["description"],
                embedding=list(embeddings[name]),
                status=service.PROPOSED,
            )
            .returning(Trope.id)
        ).scalar_one()
        service.decide(session, trope_id, service.ACCEPT, decided_by=service.OWNER, reason=reason)
        created[name] = trope_id
    return created


def _target_ids(report: Report, created: Mapping[str, UUID]) -> dict[str, UUID]:
    return {t["name"]: UUID(t["trope_id"]) if t["trope_id"] else created[t["name"]] for t in report.targets}


def _added_rows(report: Report, ids: Mapping[str, UUID]) -> set[tuple[UUID, UUID, float, str | None]]:
    return {
        (ids[link["target_name"]], UUID(link["work_id"]), link["relevance_score"], link["justification"])
        for link in report.links
        if link["action"] == MOVE
    }


def _add_links(session: Session, report: Report, ids: Mapping[str, UUID]) -> None:
    rows = [
        {"trope_id": trope_id, "work_id": work_id, "relevance_score": score, "justification": justification}
        for trope_id, work_id, score, justification in sorted(
            _added_rows(report, ids), key=lambda r: (str(r[0]), str(r[1]))
        )
    ]
    if rows:
        session.execute(insert(WorkTrope), rows)


def _read_back_moves(
    session: Session,
    report: Report,
    before: Catalog,
    before_links: set[tuple[UUID, UUID, float, str | None]],
    created: Mapping[str, UUID],
) -> None:
    """Every link as before plus exactly the moved ones, the sources removed, the targets approved as the report
    says, and no other trope changed."""
    after = load_catalog(session)
    after_links = load_link_rows(session)
    ids = _target_ids(report, created)
    expected = before_links | _added_rows(report, ids)
    wrong = []
    if after_links != expected:
        wrong.append(f"the links ({len(after_links - expected)} not expected, {len(expected - after_links)} missing)")
    for row in report.rows:
        trope = after.tropes.get(UUID(row.trope_id))
        if trope is None or trope.status != service.REJECTED or trope.alias_to is not None:
            wrong.append(row.name)
    for target in report.targets:
        trope = after.tropes.get(ids[target["name"]])
        if (
            trope is None
            or trope.name != target["name"]
            or trope.status != service.APPROVED
            or trope.alias_to is not None
            or not (trope.has_embedding or not target["new"])
            or (target["new"] and trope.description != target["description"])
        ):
            wrong.append(f"the target {target['name']}")
    # An existing target is compared whole with the others: the move adds links to it and changes nothing on it.
    touched = {UUID(row.trope_id) for row in report.rows} | set(created.values())
    if {k: v for k, v in after.tropes.items() if k not in touched} != {
        k: v for k, v in before.tropes.items() if k not in touched
    }:
        wrong.append("other tropes")
    if wrong:
        raise RepairRefusedError(f"these do not read back as written: {', '.join(wrong)}; rolled back")


def apply_report(
    session: Session, report: Report, *, embeddings: Mapping[str, Sequence[float]] | None = None
) -> tuple[list[service.DecisionResult], dict[str, UUID]]:
    """Carry out exactly the reviewed report, or refuse. The caller commits on return.

    For a move report, after the drift check: create each new target (with ``embeddings``, made before the
    session by `embed_new_targets`), add the moved links, then remove each source as any report does.

    Returns:
        The removals, and the targets created, by name (empty for a removal report).

    Raises:
        RepairRefusedError: Another apply is running, a lock was not had in time, the catalog has drifted
            from the report (`DriftError`), the service refused a decision, or the result did not read back.
            Nothing was changed.
    """
    _take_locks(session)
    catalog = add_details(session, load_catalog(session), report.inputs)
    rows = check_apply(report, catalog)
    reason = removal_reason(report)
    moves = report.inputs.get("rule") == MOVES_RULE
    results: list[service.DecisionResult] = []
    created: dict[str, UUID] = {}
    before_links: set[tuple[UUID, UUID, float, str | None]] = set()
    try:
        if moves:
            before_links = load_link_rows(session)
            created = _create_targets(session, report, embeddings or {})
            _add_links(session, report, _target_ids(report, created))
        for row in rows:
            results.append(service.remove(session, UUID(row.trope_id), reason=reason))
    except service.DecisionError as error:
        raise RepairRefusedError(f"a decision was refused; nothing was changed: {error}") from error
    if moves:
        _read_back_moves(session, report, catalog, before_links, created)
    else:
        _read_back(session, rows, service.REJECTED, catalog)
    return results, created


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


def _move_decisions(session: Session, report: Report, catalog: Catalog) -> dict[UUID, tuple[str, str, str]]:
    ids = [UUID(row.trope_id) for row in report.rows]
    ids += [trope_id for trope_id in move_target_ids(report, catalog).values() if trope_id is not None]
    return load_last_decisions(session, ids)


def apply_undo_moves(session: Session, report: Report, record: Mapping[str, Any] | None) -> MoveUndoPlan:
    """Undo a move report as `check_undo_moves` decides: take its links off their targets, take out of use a
    target it created that holds nothing else (the owner's removal, as the clean-up removes a trope: the row and
    its decisions stay), and re-approve its sources. The caller commits on return.

    Raises:
        RepairRefusedError: As `apply_undo`, or the applied record differs. Nothing was changed.
    """
    _take_locks(session)
    catalog = add_details(session, load_catalog(session), report.inputs)
    plan = check_undo_moves(report, catalog, _move_decisions(session, report, catalog), record)
    before_links = load_link_rows(session)
    pairs = [(UUID(link["work_id"]), UUID(link["target_trope_id"])) for link in plan.links]
    reason = undo_reason(report)
    try:
        if pairs and (deleted := session.execute(delete_links_statement(pairs)).rowcount) != len(pairs):
            raise RepairRefusedError(f"{deleted} links were deleted, not {len(pairs)}; rolled back")
        for _name, trope_id in plan.targets_removed:
            service.remove(session, UUID(trope_id), reason=reason)
        for row in plan.sources:
            service.decide(session, UUID(row.trope_id), service.ACCEPT, decided_by=service.OWNER, reason=reason)
    except service.DecisionError as error:
        raise RepairRefusedError(f"a decision was refused; nothing was changed: {error}") from error
    after = load_catalog(session)
    taken = {
        (UUID(link["target_trope_id"]), UUID(link["work_id"]), link["relevance_score"], link["justification"])
        for link in plan.links
    }
    wrong = []
    if load_link_rows(session) != before_links - taken or not taken <= before_links:
        wrong.append("the links")
    wrong += [
        row.name
        for row in plan.sources
        if (trope := after.tropes.get(UUID(row.trope_id))) is None or trope.status != service.APPROVED
    ]
    wrong += [
        name
        for name, trope_id in plan.targets_removed
        if (trope := after.tropes.get(UUID(trope_id))) is None
        or trope.status != service.REJECTED
        or trope.alias_to is not None
    ]
    if wrong:
        raise RepairRefusedError(f"these do not read back as written: {', '.join(wrong)}; rolled back")
    return plan


# --- CLI ------------------------------------------------------------------------------------------------


def _plan(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    if args.leave and not args.moves:
        raise RepairRefusedError("--leave goes with --moves")
    if args.moves:
        if args.exceptions:
            raise RepairRefusedError("--except goes with --rule; --moves names its tropes itself")
        leave = parse_leave(read_text(args.leave, "leave file")) if args.leave else ()
        inputs = moves_inputs(parse_moves(read_text(args.moves, "moves file")), leave, args.min_works)
    elif args.list:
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
        catalog = add_details(session, load_catalog(session), inputs)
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
    if plan.inputs.get("rule") == MOVES_RULE:
        for target in plan.targets:
            moved = sum(link["action"] == MOVE and link["target_name"] == target["name"] for link in plan.links)
            kind = "new" if target["new"] else f"existing, {target['links']} links now"
            print(f"  target {target['name']!r} ({kind}): {moved} links move to it")
        print(f"Links that move: {summary['links_moved']}; that stay behind: {summary['links_left']}")
    print(f"Works left with no approved trope: {summary['works_left_without_an_approved_trope']}")
    print(f"Fingerprint: {fingerprint(plan.inputs, plan.rows, plan.left_without_trope, plan.targets, plan.links)}")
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
    if report.inputs.get("rule") == MOVES_RULE:
        if what == "undo":
            return (
                f"It landed if the report's sources are approved again with a last decision `accept` whose reason is "
                f"{undo_reason(report)!r}; `undo --dry-run` then refuses with nothing to undo. If their last decision "
                "is still this report's `remove`, it did not, and the moved links are still on their targets."
            )
        return (
            f"It landed if the report's sources are rejected with a last decision `remove` whose reason holds "
            f"'report {report.fingerprint[:16]}:', and each new target exists with an `accept` of reason "
            f"{creation_reason(report)!r}; if the sources are still approved and no new target exists, it did not. "
            "A fresh plan of the same files refuses once it landed (the sources are no longer approved)."
        )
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
    moves = report.inputs.get("rule") == MOVES_RULE
    # Made before any session: an embedding that fails refuses here, and no lock waits on the network.
    embeddings = embed_new_targets(report) if moves else {}
    with _committing(db_manager, "apply", report) as session:
        results, created = apply_report(session, report, embeddings=embeddings)
    if moves:
        added = sum(link["action"] == MOVE for link in report.links)
        print(
            f"APPLIED, and read back as written: {added} links added to {len(report.targets)} tropes "
            f"({len(created)} new), then {len(results)} tropes removed, their links kept."
        )
    else:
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
            **({"creation_reason": creation_reason(report), **applied_moves_record(report, created)} if moves else {}),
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


def _print_undo_moves(plan: MoveUndoPlan) -> None:
    """The lists a move undo and its dry run both print, line for line."""
    for row in plan.sources:
        print(f"  approved again: {row.name!r} ({row.trope_id})")
    for link in plan.links:
        print(
            f"  taken off {link['target_name']!r}: {link['title']!r} ({link['work_id']}), moved from {link['source_name']!r}"
        )
    for name, trope_id in plan.targets_removed:
        print(f"  new trope taken out of use (removed by the owner, its row and decisions kept): {name!r} ({trope_id})")
    for name, trope_id, why in plan.targets_kept:
        print(f"  new trope kept, approved: {name!r} ({trope_id}): {why}")
    for line in plan.grown:
        print(f"  changed since the apply (approved with it): {line}")
    if plan.left:
        print(f"LEFT AS THEY ARE: {len(plan.left)}:")
    for what, why in plan.left:
        print(f"  {what}: {why}")


def _applied_record(args: argparse.Namespace) -> dict[str, Any] | None:
    """The applied record beside a move report, or None (said on screen) when it cannot be read."""
    where = _beside(location(args.report), ".applied.json")
    try:
        record = json.loads(report_store.read(where).decode("utf-8"))
    except (report_store.ReportStoreError, UnicodeDecodeError, json.JSONDecodeError) as error:
        print(
            f"NOTE: the applied record {where} cannot be read ({error}); the undo goes by the report and the database."
        )
        return None
    if not isinstance(record, dict):
        raise RepairRefusedError(f"the applied record {where} is not a record of this tool; nothing was changed")
    return record


def _undo_moves_dry_run(db_manager: DatabaseManager, report: Report, record: Mapping[str, Any] | None) -> None:
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry run's transaction is not READ ONLY; nothing was read")
        _require_schema(session)
        catalog = add_details(session, load_catalog(session), report.inputs)
        last = _move_decisions(session, report, catalog)
        session.rollback()
    plan = check_undo_moves(report, catalog, last, record)
    print(
        f"UNDO DRY RUN (nothing was changed): {len(plan.links)} links would be taken off their targets and "
        f"{len(plan.sources)} tropes approved again."
    )
    _print_undo_moves(plan)
    print("The undo itself may differ if the catalog changes before it runs; it decides again under its locks.")


def _undo_moves(db_manager: DatabaseManager, args: argparse.Namespace, report: Report, sha: str) -> None:
    record_in = _applied_record(args)
    if args.dry_run:
        _undo_moves_dry_run(db_manager, report, record_in)
        return
    record = _beside(location(args.report), ".undone.json")
    _refuse_taken(record)
    print(f"Fingerprint: {report.fingerprint}")
    with _committing(db_manager, "undo", report) as session:
        plan = apply_undo_moves(session, report, record_in)
    print(
        f"UNDONE: {len(plan.links)} links taken off their targets, {len(plan.targets_removed)} new tropes taken out "
        f"of use, {len(plan.sources)} tropes approved again, with their links."
    )
    _print_undo_moves(plan)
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
            "tropes": [{"trope_id": row.trope_id, "name": row.name} for row in plan.sources],
            "links_removed": [
                {
                    "work_id": link["work_id"],
                    "source_trope_id": link["source_trope_id"],
                    "target_trope_id": link["target_trope_id"],
                }
                for link in plan.links
            ],
            "targets_taken_out_of_use": [
                {"name": name, "trope_id": trope_id} for name, trope_id in plan.targets_removed
            ],
            "targets_kept": [{"name": n, "trope_id": t, "why": why} for n, t, why in plan.targets_kept],
            "changed_since_the_apply": list(plan.grown),
            "left": [{"what": what, "why": why} for what, why in plan.left],
        },
    )


def _undo_dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    """What the undo would do now, in a read-only snapshot: no lock taken, nothing written, no record."""
    report, sha = _reviewed(db_manager, args)
    if report.inputs.get("rule") == MOVES_RULE:
        _undo_moves(db_manager, args, report, sha)
        return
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
    if report.inputs.get("rule") == MOVES_RULE:
        _undo_moves(db_manager, args, report, sha)
        return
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
    source.add_argument(
        "--moves",
        help="a file (local or gs://) of 'Source name => Target name [| description]' lines: move the source's "
        "justified links to the target, then remove the source",
    )
    plan.add_argument("--leave", help="with --moves: a file of 'source name<TAB or |>work id' links to leave behind")
    plan.add_argument(
        "--min-works",
        type=int,
        default=DEFAULT_MIN_WORKS,
        help="genre-mood-words: the threshold; --moves: a target the rule would select at it is refused",
    )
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
