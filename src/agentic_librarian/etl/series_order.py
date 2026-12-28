"""Decide whether each series' order matters (GH #300; ADR-111). Plan, report, apply.

Run after the links backfill, so every series row exists. For each series nobody has decided
and that has not been put to both deciders, the dry run asks:

* **Hardcover's series-side request** (`SERIES_QUERY`, one request a series that has a
  Hardcover id; checked live on 2026-12-26): the series' books, each with every series it is
  in and that series' main-book count. The data rule (`series/order.py`) reads it: "is it a
  universe list?". A series with no Hardcover id gets no data verdict.
* **The scout's one-time question** (`scouts/series_order_scout.py`): the grounded model,
  shown the series' name, its Author credits and the titles and positions known (Hardcover's
  list when it answered, else the catalog's links), and NOT the data rule's verdict. It
  answers matters / does not matter / unsure. The provider enforces the answer shape on Gemini
  only; under a backend that asks for JSON in the prompt (`AGENT_BACKEND=claude`) the dry run
  refuses unless `--allow-prompt-json-scout` is given.

A series that holds no work in the catalog is not asked (`no_works_not_asked`): its decision
would change nothing a reader sees, and a later run asks it once a work is linked.

The design's table ("How the flag is set") turns the two answers into one operation a series:
`set_order` (the flag, who decided, the reason, the evidence) where it gives a decision, and
`keep_answers` (both answers, nothing decided; "order matters" stays in force) where the two
disagree or the scout is unsure. Those series are listed for the owner's ruling. No valid
answer, or a failed request, plans nothing: the series is asked again by the next run.

THE OWNER'S RULINGS (`--set-order <series> on|off|clear "<reason>"`, repeatable, or the
same lines in `--rulings <file>`): a series is its row id or `hardcover:<id>`. `on`/`off` set
the flag as the owner's (the deciders' answers stay in the evidence). `clear` means "undo
this decision and decide it afresh": the row goes back as a new row starts, stamped with the
time of the clear (`order.CLEARED_AT`), and the next run asks both deciders again, paying for
the question again: no answer kept from before the clear is reused (every checkpoint line and
recorded answer carries the clear stamp it was asked under). Planned first; a series ruled on
is not decided from its answers in the same plan. A ruling already in force plans nothing.
`--rulings-only` asks no source.

WHO MAY DECIDE (series/order.py, the only writer): a model decision (`data`, `scout`) only on
a row nobody decided and not ruled out; the owner on any row. The plan skips every row someone
decided and every row ruled not a series. A row whose answers are kept is not asked again,
except when they were kept while it had no Hardcover id and it has one now.

BOUNDED AND RESUMABLE. Every answer is appended to `--checkpoint` (a local JSON-lines file,
`series_backfill.Checkpoint`'s file handling) and flushed before the next request, so a run
that stops keeps what it fetched and paid for: the same command asks only what is missing. A
kept Hardcover answer is used while the row's Hardcover id is the one asked about; a kept
scout answer while the question key is the same (`SeriesOrderScout.question_key`: the backend,
the prompt's version and the text: name, credits, titles, positions); both only for the same
clear stamp. A failure, and a scout reply with no valid answer, are never final. Hardcover
requests are spaced `--request-interval` seconds apart (default 1.2), at most `--max-requests`
in one run; BILLED model calls at most `--max-model-calls` (as the usage rows count them: a
question can cost two calls, because the grounded call asks once more after an empty or
invalid reply, so each question is budgeted at two); the run stops after
`--stop-after-failures` failures in a row of either source.

THE SCOPE. Every series that needs asking and holds a work, in id order; `--only` /
`--only-file` keep the named ones; `--limit N` keeps the first N (the trial). Deterministic for
one catalog, but after an apply the first N are decided and the same `--limit` names the NEXT
N: re-checking a report is `--settle-check --report <it>`, which re-plans the report's recorded
inputs against the database, asks nothing and writes nothing. Before asking, a run prints the
series it will ask (up to `LIST_SCOPE_UP_TO`), the Hardcover requests, the questions and the
worst-case billed calls.

WHAT IT COST. Each scout reply keeps the usage it was paid with (calls and tokens per model, as
the usage rows would have counted them: `capture_usage`, since an operator run has no signed-in
user to write rows for). The report states `usage_this_run`, `usage_reused_paid_earlier` (the
usage recorded with answers reused from the checkpoint, paid by an earlier run) and
`usage_pricing_these_answers` (both), so a report built from kept answers still says what its
answers cost. Prices are not assumed.

THE GATE (CLAUDE.md rules 6 and 7). The dry run reads in a REPEATABLE READ, READ ONLY
transaction, closes it before the first request (no session is open during any request or
model call), and reads again once the sources have answered. Its report (local or ``gs://``,
never overwritten) records every answer and ruling as inputs, hashed together with the tagged
tokens. A token names its series by id and carries the row as reviewed (name, Hardcover ids,
dismissal, the order columns and a hash of the evidence), the value, the decider, the reason
and a hash of the evidence to write: a row renamed, decided, cleared or answered in between is
a different token. ``--apply --report <r> --expect-report-sha256 <sha>``, in one transaction:
this tool's advisory lock, the table and row locks in the order `LOCK_SERIES` describes, a
re-plan from the recorded answers against the rows as they now are, and a refusal unless the
operations equal the reviewed ones in both directions. Each write must change exactly its one
row. THE APPLY CALLS NOTHING: no Hardcover request, no model, no scout is built.

SCHEMA. Runs at head: it needs the series tables (`e1f2a3b4c5d6`, which carry the order
columns) and the rulings columns (`f2a3b4c5d6e7`), and refuses without either. It is no
migration gate, and it adds no migration. Every statement names its columns.

Residuals, named so nobody assumes otherwise:
- The scout's accuracy is not measured until the owner has read the report's "order does not
  matter" list and the sample of 20 marked "order matters".
- The data rule's four blind spots (series/order.py). An umbrella read in order is caught only
  when the scout says "matters" (then the two disagree and the owner rules).
- Usage counts what the grounded-model call reports through the metering hook; a provider that
  reports no tokens counts zero tokens (a call that raised before reporting is budgeted as one
  billed call). Search charges are not in it; the searches the model ran are counted beside it
  (`run.searches`), as the call reports them. Answers kept by a checkpoint written before
  usage was recorded per answer carry none.
- A series merged by the links backfill keeps the surviving row's decision (and its kept
  answers); the merged row's is lost with the row. A survivor whose decision was made while it
  had no Hardcover id is not asked again when a merge gives it one (only a row whose answers
  are KEPT undecided is); `clear` asks it afresh.
- Hardcover's main-book counts and lists are as of the dry run; nothing refreshes a decision
  when Hardcover changes. `clear` and a new run ask again.
- A series a lookup stores is decided by a task of its own (enrichment/new_series_order.py,
  ADR-119), which uses this module's request, question, plan and writes. A series whose task
  was lost has no decision ("order matters") until the next run of this tool asks. A run and a
  task that ask about one series at the same moment both pay; one of them writes: the task's
  answer is dropped, or this tool's whole apply refuses and is planned again (free, from the
  checkpoint).
- Under `AGENT_BACKEND=claude` (only with `--allow-prompt-json-scout`) the answer is validated
  against the shape after the fact, not enforced by the provider; the evidence and the
  question key say which backend answered.
- The question includes the series' Author credits in the catalog, so a book added to an
  undecided series between two runs changes the question and the next run asks (and pays)
  again for that series.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db.models import Author, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import merge_repair, report_store
from agentic_librarian.etl.merge_repair import (
    LOCK_TIMEOUT,
    READ_ONLY_SNAPSHOT,
    TRANSACTION_READ_ONLY,
    DriftError,
    PlanError,
    RepairRefusedError,
    ReportError,
    Token,
    canonical,
    check_report_pin,
    input_lines,
    location,
    read_text,
)
from agentic_librarian.etl.series_backfill import IDLE_TIMEOUT, Checkpoint, _Paced
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.scouts.series_order_scout import Volume
from agentic_librarian.series import order, service
from agentic_librarian.series.order import DATA, OWNER, SCOUT, DataVerdict, ScoutAnswer, SeriesBooks
from agentic_librarian.series.service import SERIES, WORK_SERIES

TOOL_NAME = "series-order-300"
FORMAT_VERSION = 1
CHECKPOINT_VERSION = 1
AUTHOR_ROLE = "Author"

# Advisory-lock class of this tool's apply (300 is the series writer's per-key class, 301 the
# links backfill's apply; see that module for the others).
LOCK_NAMESPACE = 302
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('series-order-apply'))")
# THE LOCK ORDER, and what can still go wrong with the other writers of `series`:
# - this apply: its advisory lock (302), then `LOCK_SERIES` (ROW EXCLUSIVE on `series`), then
#   the named rows FOR NO KEY UPDATE in id order (`order.lock_rows_statement`), then its UPDATEs;
# - the links backfill's apply, rulings included (etl/series_backfill.py): its advisory lock
#   (301), then SHARE ROW EXCLUSIVE on `series` and `work_series` as its first lock on either.
#   ROW EXCLUSIVE and SHARE ROW EXCLUSIVE conflict, and each apply takes its table lock before
#   any row lock, so one waits for the other (at most `LOCK_TIMEOUT`, 10 s) and neither holds
#   anything the other needs while it waits;
# - the live writer (series/service.write_work_links): ROW EXCLUSIVE on both tables, which
#   does not conflict with ours. A `work_series` insert's foreign-key check takes FOR KEY SHARE
#   on its series row, which FOR NO KEY UPDATE does not block. An adoption (an UPDATE of a
#   row's unique Hardcover id) takes FOR UPDATE and DOES wait for a named row until this apply
#   commits; the live writer gives up after `service.SERIES_LOCK_WAIT` (3 s) and stores that
#   book without its series links (logged), and the next links backfill links it. One book add
#   that adopts TWO named id-less rows in the order B then A (A < B) can DEADLOCK with this
#   apply's id-ordered row locks: Postgres aborts one of the two after `deadlock_timeout`
#   (about a second): either that book is stored without its links, or this apply refuses
#   (rolled back, nothing changed) and is run again. Not seen; reasoned from the lock order.
LOCK_SERIES = text("LOCK TABLE series IN ROW EXCLUSIVE MODE")

DEFAULT_REQUEST_INTERVAL = 1.2
DEFAULT_MAX_REQUESTS = 1000
DEFAULT_MAX_MODEL_CALLS = 600
DEFAULT_STOP_AFTER_FAILURES = 3
SAMPLE_SIZE = 20
PROGRESS_EVERY = 25
MAX_CATALOG_TITLES = 60

# Hardcover's answers.
FOUND = "found"
NO_SERIES = "no_series"
FAILED = "failed"
HARDCOVER_STATUSES = (FOUND, NO_SERIES, FAILED)
# The scout's.
VALID = "valid"
NO_VALID_ANSWER = "no_valid_answer"
SCOUT_STATUSES = (VALID, NO_VALID_ANSWER, FAILED)

# What the scout's evidence says asked, when it was not this tool.
ASKED_BY = "asked_by"
NEW_SERIES_TASK = "new_series_task"

SET_ORDER = "set_order"
KEEP_ANSWERS = "keep_answers"
CLEAR_ORDER = "clear_order"
OPERATIONS = (SET_ORDER, KEEP_ANSWERS, CLEAR_ORDER)

ON, OFF, CLEAR = "on", "off", "clear"
RULING_VALUES = (ON, OFF, CLEAR)
HARDCOVER_REF = "hardcover:"
_MAX_HARDCOVER_ID = 2**31 - 1

HARDCOVER_URL = "https://api.hardcover.app/v1/graphql"
# The series-side request, as run live on 2026-12-26 (Hardcover's guide "Getting books in a
# series": no compilation, no merged or partial book, one book per position, the most-read
# one). Each book's own series links come back with their main-book counts, a duplicate
# series' canonical one included (the scout's rule).
SERIES_QUERY = """query($id: Int!) { series(where: {id: {_eq: $id}}) {
    id name books_count primary_books_count is_completed canonical_id state
    book_series(
      distinct_on: position
      order_by: [{position: asc}, {book: {users_count: desc}}]
      where: {compilation: {_eq: false}, book: {canonical_id: {_is_null: true}, is_partial_book: {_eq: false}}}
    ) {
      position details compilation
      book {
        id title users_count
        book_series {
          position compilation
          series { id name primary_books_count canonical_id canonical { id name primary_books_count } }
        }
      }
    }
} }"""
SERIES_REQUEST = "series"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# --- recorded answers -----------------------------------------------------------------------------


@dataclass(frozen=True)
class HardcoverSeriesAnswer:
    """Hardcover's answer to the series-side request for one series id."""

    status: str
    books: SeriesBooks | None
    detail: str
    asked_at: str

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "books": None if self.books is None else self.books.to_json(),
            "detail": self.detail,
            "asked_at": self.asked_at,
        }

    @classmethod
    def from_json(cls, raw: object) -> HardcoverSeriesAnswer:
        if not (isinstance(raw, dict) and raw.get("status") in HARDCOVER_STATUSES):
            raise ValueError(f"a recorded Hardcover answer is malformed: {str(raw)[:200]}")
        books = SeriesBooks.from_json(raw["books"]) if raw.get("books") is not None else None
        if (raw["status"] == FOUND) != (books is not None):
            raise ValueError("a recorded Hardcover answer is malformed: books and status disagree")
        return cls(raw["status"], books, str(raw.get("detail") or ""), str(raw.get("asked_at") or ""))


@dataclass(frozen=True)
class ScoutRecord:
    """The scout's reply to one question, valid or not, and what asking it cost: the usage
    rows the call would have written (`usage`: vendor, model, calls, tokens), kept with the
    reply so an answer reused later still says what it cost when it was paid for."""

    status: str
    answer: ScoutAnswer | None
    question_sha256: str
    detail: str
    asked_at: str
    usage: tuple[dict[str, Any], ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "answer": None if self.answer is None else self.answer.to_json(),
            "question_sha256": self.question_sha256,
            "detail": self.detail,
            "asked_at": self.asked_at,
            "usage": [dict(row) for row in self.usage],
        }

    @classmethod
    def from_json(cls, raw: object) -> ScoutRecord:
        if not (isinstance(raw, dict) and raw.get("status") in SCOUT_STATUSES):
            raise ValueError(f"a recorded scout reply is malformed: {str(raw)[:200]}")
        answer = ScoutAnswer.from_json(raw["answer"]) if raw.get("answer") is not None else None
        if (raw["status"] == VALID) != (answer is not None):
            raise ValueError("a recorded scout reply is malformed: answer and status disagree")
        return cls(
            raw["status"],
            answer,
            str(raw.get("question_sha256") or ""),
            str(raw.get("detail") or ""),
            str(raw.get("asked_at") or ""),
            _usage_rows(raw.get("usage") or []),
        )


_USAGE_KEYS = ("vendor", "model", "calls", "input_tokens", "output_tokens")


def _usage_rows(raw: object) -> tuple[dict[str, Any], ...]:
    if not isinstance(raw, list) or not all(isinstance(row, dict) and set(row) == set(_USAGE_KEYS) for row in raw):
        raise ValueError(f"recorded usage is malformed: {str(raw)[:200]}")
    return tuple({key: row[key] for key in _USAGE_KEYS} for row in raw)


def usage_total(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Usage rows summed per vendor and model, sorted."""
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (str(row["vendor"]), str(row["model"]))
        total = totals.setdefault(
            key, {"vendor": key[0], "model": key[1], "calls": 0, "input_tokens": 0, "output_tokens": 0}
        )
        for name in ("calls", "input_tokens", "output_tokens"):
            total[name] += int(row[name] or 0)
    return [totals[key] for key in sorted(totals)]


@dataclass(frozen=True)
class SeriesAnswers:
    """What the two deciders answered for one series (Hardcover None: no Hardcover id)."""

    series_id: str
    hardcover_series_id: int | None
    name: str
    hardcover: HardcoverSeriesAnswer | None
    scout: ScoutRecord
    # The owner's last clear of the row when it was asked about (None: never cleared). An
    # answer is for the row as it stood after that clear, and for no later one.
    cleared_at: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "series_id": self.series_id,
            "hardcover_series_id": self.hardcover_series_id,
            "name": self.name,
            "hardcover": None if self.hardcover is None else self.hardcover.to_json(),
            "scout": self.scout.to_json(),
            "cleared_at": self.cleared_at,
        }

    @classmethod
    def from_json(cls, raw: object) -> SeriesAnswers:
        if not (isinstance(raw, dict) and isinstance(raw.get("name"), str)):
            raise ValueError(f"a recorded series' answers are malformed: {str(raw)[:200]}")
        hardcover_id = raw.get("hardcover_series_id")
        if hardcover_id is not None and (not isinstance(hardcover_id, int) or isinstance(hardcover_id, bool)):
            raise ValueError("a recorded Hardcover id is not a number")
        if (hardcover_id is None) != (raw.get("hardcover") is None):
            # A series with a Hardcover id is always asked about it, and one without never is.
            raise ValueError("a recorded series' Hardcover id and Hardcover answer disagree")
        return cls(
            canonical(raw.get("series_id"), "a recorded series"),
            hardcover_id,
            raw["name"],
            HardcoverSeriesAnswer.from_json(raw["hardcover"]) if raw.get("hardcover") is not None else None,
            ScoutRecord.from_json(raw.get("scout")),
            raw["cleared_at"] if isinstance(raw.get("cleared_at"), str) else None,
        )


@dataclass(frozen=True)
class OwnerRuling:
    """`<series> on|off|clear <reason>`: a series is its row id or `hardcover:<id>`."""

    series: str
    value: str
    reason: str

    def line(self) -> str:
        return f"{self.series} {self.value} {self.reason}"


@dataclass(frozen=True)
class PlanInputs:
    """Everything an apply re-plans from: the recorded answers and the owner's rulings."""

    answers: tuple[SeriesAnswers, ...] = ()
    rulings: tuple[OwnerRuling, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "answers": [answer.to_json() for answer in self.answers],
            "rulings": [[r.series, r.value, r.reason] for r in self.rulings],
        }


# --- the catalog ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkInSeries:
    """A work the catalog links to a series, at its place there."""

    work_id: UUID
    title: str
    position: Decimal | None
    position_text: str | None
    compilation: bool


@dataclass(frozen=True)
class SeriesState:
    """A series row as the plan reads it: its identity, the owner's dismissal, the order
    columns, and the works the catalog links to it with their Author credits."""

    id: UUID
    name: str
    hardcover_series_id: int | None
    alias_hardcover_ids: tuple[int, ...]
    not_a_series: bool
    order_matters: bool
    decided_by: str | None
    reason: str | None
    evidence: dict[str, Any] | None
    works: tuple[WorkInSeries, ...] = ()
    authors: tuple[str, ...] = ()

    @property
    def cleared_at(self) -> str | None:
        """When the owner last cleared the row (`order.CLEARED_AT`), or None."""
        stamp = self.evidence.get(order.CLEARED_AT) if isinstance(self.evidence, dict) else None
        return stamp if isinstance(stamp, str) else None

    def needs_asking(self) -> bool:
        """Nobody decided it, it is not ruled out, and its answers are not kept yet, or they
        were kept while the row had no Hardcover id and it has one now (a merge or an adoption
        gave it one), so the data rule can now say something."""
        if self.not_a_series or self.decided_by is not None:
            return False
        if not order.put_to_both(self.evidence):
            return True
        asked_without_id = "hardcover_series_id" in self.evidence["data"] and (
            self.evidence["data"]["hardcover_series_id"] is None
        )
        return asked_without_id and self.hardcover_series_id is not None

    def row_state(self) -> str:
        """The row as a token carries it: any change to it between review and apply is drift."""
        return json.dumps(
            [
                self.name,
                self.hardcover_series_id,
                sorted(self.alias_hardcover_ids),
                self.not_a_series,
                self.order_matters,
                self.decided_by,
                self.reason,
                None if self.evidence is None else _digest(self.evidence),
            ],
            separators=(",", ":"),
        )


@dataclass(frozen=True)
class Catalog:
    series: Mapping[str, SeriesState]


def catalog_statements(series_ids: Sequence[UUID] | None = None) -> dict[str, Any]:
    """The reads a plan is made from; every one names its columns. `series_ids` keeps the named
    series, their links and their works' credits (None: the whole catalog)."""
    statements = {
        "series": select(
            SERIES.c.id,
            SERIES.c.name,
            SERIES.c.hardcover_series_id,
            SERIES.c.alias_hardcover_ids,
            SERIES.c.not_a_series_at,
            SERIES.c.order_matters,
            SERIES.c.order_decided_by,
            SERIES.c.order_reason,
            SERIES.c.order_evidence,
        ),
        "links": select(
            WORK_SERIES.c.series_id,
            WORK_SERIES.c.work_id,
            WORK_SERIES.c.position,
            WORK_SERIES.c.position_text,
            WORK_SERIES.c.is_compilation,
            Work.title,
        ).join(Work, Work.id == WORK_SERIES.c.work_id),
        "authors": select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .join(WORK_SERIES, WORK_SERIES.c.work_id == WorkContributor.work_id)
        .where(WorkContributor.role == AUTHOR_ROLE)
        .distinct(),
    }
    if series_ids is None:
        return statements
    keys = {"series": SERIES.c.id, "links": WORK_SERIES.c.series_id, "authors": WORK_SERIES.c.series_id}
    return {name: statement.where(keys[name].in_(list(series_ids))) for name, statement in statements.items()}


def load_catalog(session: Session, series_ids: Sequence[UUID] | None = None) -> Catalog:
    """Read the rows a plan is made from: all, or the named series'."""
    statements = catalog_statements(series_ids)
    authors: dict[UUID, set[str]] = defaultdict(set)
    for row in session.execute(statements["authors"]):
        if isinstance(row.name, str) and row.name.strip():
            authors[row.work_id].add(row.name.strip())
    works: dict[UUID, list[WorkInSeries]] = defaultdict(list)
    for row in session.execute(statements["links"]):
        works[row.series_id].append(
            WorkInSeries(row.work_id, row.title or "", row.position, row.position_text, bool(row.is_compilation))
        )
    series = {}
    for row in session.execute(statements["series"]):
        held = sorted(works[row.id], key=lambda w: (w.position is None, w.position or 0, w.title, str(w.work_id)))
        series[str(row.id)] = SeriesState(
            id=row.id,
            name=row.name,
            hardcover_series_id=row.hardcover_series_id,
            alias_hardcover_ids=tuple(row.alias_hardcover_ids or ()),
            not_a_series=row.not_a_series_at is not None,
            order_matters=bool(row.order_matters),
            decided_by=row.order_decided_by,
            reason=row.order_reason,
            # A claim is a task asking right now, not a change to the row (series/order.py).
            evidence=order.without_claim(row.order_evidence),
            works=tuple(held),
            authors=tuple(sorted({name for work in held for name in authors[work.work_id]})),
        )
    return Catalog(series)


# --- the plan ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    """What one token writes, through series/order.py."""

    order_matters: bool | None
    decided_by: str | None
    reason: str | None
    evidence: dict[str, Any] | None
    was_decided_by: str | None = None


@dataclass
class Plan:
    inputs: PlanInputs
    steps: list[tuple[Token, Step]] = field(default_factory=list)
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    measures: dict[str, Any] = field(default_factory=dict)

    def operations(self) -> list[Token]:
        return sorted(token for token, _step in self.steps)

    def counts(self) -> dict[str, int]:
        found = Counter(token[0] for token, _step in self.steps)
        return {kind: found.get(kind, 0) for kind in OPERATIONS}


def _resolve(catalog: Catalog, ref: str) -> SeriesState:
    if ref.startswith(HARDCOVER_REF):
        number = int(ref[len(HARDCOVER_REF) :])
        found = [
            s for s in catalog.series.values() if s.hardcover_series_id == number or number in s.alias_hardcover_ids
        ]
    else:
        found = [catalog.series[ref]] if ref in catalog.series else []
    if len(found) != 1:
        raise PlanError(
            f"the ruling names {ref}, and there is no series row with it" if not found else f"{ref} names two rows"
        )
    return found[0]


def _flag(value: bool) -> str:
    return ON if value else OFF


def _summary_of(state: SeriesState) -> dict[str, Any]:
    return {
        "series_id": str(state.id),
        "name": state.name,
        "hardcover_series_id": state.hardcover_series_id,
        "authors": list(state.authors),
        "works_in_catalog": len(state.works),
    }


def _data_verdict(answers: SeriesAnswers) -> DataVerdict:
    if answers.hardcover_series_id is None:
        return order.no_hardcover_verdict()
    if answers.hardcover is None or answers.hardcover.books is None:
        return DataVerdict(None, 0, 0, "Hardcover returned no series for this id")
    return order.universe_verdict(answers.hardcover.books)


def _evidence(answers: SeriesAnswers, data: DataVerdict, scout: ScoutAnswer) -> dict[str, Any]:
    evidence = order.evidence_of(data, scout)
    evidence["data"]["hardcover_series_id"] = answers.hardcover_series_id
    evidence["data"]["asked_at"] = answers.hardcover.asked_at if answers.hardcover is not None else None
    return evidence


def _plan_rulings(catalog: Catalog, rulings: Sequence[OwnerRuling], plan: Plan) -> set[str]:
    ruled: set[str] = set()
    for ruling in rulings:
        state = _resolve(catalog, ruling.series)
        key = str(state.id)
        if key in ruled:
            raise PlanError(f"series {key} is ruled on more than once")
        ruled.add(key)
        if state.not_a_series:
            raise PlanError(f"series {key} ({state.name}) is ruled not a series; restore it before ruling on its order")
        entry = {
            **_summary_of(state),
            "value": ruling.value,
            "reason": ruling.reason,
            "was_decided_by": state.decided_by,
        }
        if ruling.value == CLEAR:
            if state.decided_by is None and state.order_matters and not order.put_to_both(state.evidence):
                plan.sections["rulings_in_force"].append(entry)
                continue
            token = (CLEAR_ORDER, key, state.row_state(), CLEAR, OWNER, ruling.reason)
            plan.steps.append((token, Step(None, None, None, None, was_decided_by=state.decided_by)))
        else:
            value = ruling.value == ON
            if state.decided_by == OWNER and state.order_matters == value and state.reason == ruling.reason:
                plan.sections["rulings_in_force"].append(entry)
                continue
            evidence = {**(state.evidence or {}), "owner": {"value": ruling.value, "reason": ruling.reason}}
            token = (SET_ORDER, key, state.row_state(), ruling.value, OWNER, ruling.reason, _digest(evidence))
            plan.steps.append((token, Step(value, OWNER, ruling.reason, evidence, was_decided_by=state.decided_by)))
            if _reverses(state.evidence, value):
                plan.measures["owner_reversals_planned"] += 1
        plan.sections["owner_rulings"].append(entry)
    return ruled


def _asked_by(evidence: object) -> str | None:
    """What put the kept question to the scout (`ASKED_BY`); None for this tool."""
    scout = evidence.get("scout") if isinstance(evidence, dict) else None
    return scout.get(ASKED_BY) if isinstance(scout, dict) else None


def _reverses(evidence: object, value: bool) -> bool:
    """Whether an owner's value reverses the scout's answer in `evidence` (the design's "how many
    of its answers the owner reversed"). An unsure answer is not reversed by any ruling; a
    `data` decision is always the scout's "does not matter" too (the table), so it is counted."""
    scout = evidence.get("scout") if isinstance(evidence, dict) and isinstance(evidence.get("scout"), dict) else {}
    answer = scout.get("answer")
    return (value and answer == order.DOES_NOT_MATTER) or (not value and answer == order.MATTERS)


def _sample_key(series_id: str) -> str:
    return hashlib.sha256(series_id.encode("utf-8")).hexdigest()


def plan_order(catalog: Catalog, inputs: PlanInputs) -> Plan:
    """Plan the order decisions (the module docstring). Pure.

    Raises:
        PlanError: A ruling names no row, a dismissed row, or one row twice.
    """
    plan = Plan(inputs)
    for name in (
        "owner_rulings",
        "rulings_in_force",
        "for_owner_ruling",
        "order_does_not_matter",
        "sample_order_matters",
        "no_valid_answer",
        "hardcover_failed",
        "stale",
        "not_planned_now",
        "gone",
        "no_works_not_asked",
    ):
        plan.sections[name] = []
    plan.measures["owner_reversals_planned"] = 0
    ruled = _plan_rulings(catalog, inputs.rulings, plan)

    scout_answers: Counter[str] = Counter()
    verdicts: Counter[str] = Counter()
    disagree = 0
    matters_by_scout: list[dict[str, Any]] = []
    for answers in sorted(inputs.answers, key=lambda a: a.series_id):
        if answers.series_id in ruled:
            continue
        state = catalog.series.get(answers.series_id)
        entry = {
            "series_id": answers.series_id,
            "name": answers.name,
            "hardcover_series_id": answers.hardcover_series_id,
        }
        if state is None:
            plan.sections["gone"].append(entry)
            continue
        entry = _summary_of(state)
        if not state.needs_asking():
            why = (
                "ruled not a series"
                if state.not_a_series
                else (f"decided by {state.decided_by}" if state.decided_by else "its answers are already kept")
            )
            plan.sections["not_planned_now"].append({**entry, "why": why})
            continue
        if state.hardcover_series_id != answers.hardcover_series_id:
            plan.sections["stale"].append(
                {**entry, "asked_about": answers.hardcover_series_id, "why": "the row's Hardcover id changed"}
            )
            continue
        if state.cleared_at != answers.cleared_at:
            plan.sections["stale"].append({**entry, "why": "asked before the owner's last clear of the row"})
            continue
        if answers.hardcover is not None and answers.hardcover.status == FAILED:
            plan.sections["hardcover_failed"].append({**entry, "detail": answers.hardcover.detail})
            continue
        data = _data_verdict(answers)
        if answers.scout.status != VALID or answers.scout.answer is None:
            plan.sections["no_valid_answer"].append(
                {**entry, "status": answers.scout.status, "detail": answers.scout.detail, "data": data.to_json()}
            )
            continue
        scout = answers.scout.answer
        decision = order.decide(data, scout)
        assert decision is not None  # a valid answer always gives a row of the table
        scout_answers[scout.answer] += 1
        verdicts[data.verdict or "nothing"] += 1
        evidence = _evidence(answers, data, scout)
        listed = {**entry, "data": evidence["data"], "scout": evidence["scout"]}
        if decision.decided_by is None:
            disagree += decision.for_owner == order.DISAGREE
            token = (KEEP_ANSWERS, answers.series_id, state.row_state(), decision.for_owner, _digest(evidence))
            plan.steps.append((token, Step(None, None, None, evidence)))
            plan.sections["for_owner_ruling"].append(
                {
                    **listed,
                    "why": decision.for_owner,
                    "in_force": "order matters",
                    "rule_with": f'--set-order {answers.series_id} on|off "<reason>"',
                }
            )
            continue
        value = bool(decision.order_matters)
        token = (
            SET_ORDER,
            answers.series_id,
            state.row_state(),
            _flag(value),
            decision.decided_by,
            decision.reason,
            _digest(evidence),
        )
        plan.steps.append((token, Step(value, decision.decided_by, decision.reason, evidence)))
        decided = {**listed, "decided_by": decision.decided_by, "reason": decision.reason}
        if not value:
            plan.sections["order_does_not_matter"].append(decided)
        elif decision.decided_by == SCOUT:
            matters_by_scout.append(decided)
    plan.sections["sample_order_matters"] = sorted(matters_by_scout, key=lambda e: _sample_key(e["series_id"]))[
        :SAMPLE_SIZE
    ]
    plan.measures.update(
        {
            "scout_answers": {kind: scout_answers.get(kind, 0) for kind in order.SCOUT_ANSWERS},
            "data_verdicts": {kind: verdicts.get(kind, 0) for kind in (order.UNIVERSE_LIST, "nothing")},
            "data_and_scout_disagree": disagree,
            "for_owner_ruling": len(plan.sections["for_owner_ruling"]),
            "scout_marked_matters": len(matters_by_scout),
        }
    )
    after = catalog_after(catalog, plan)
    plan.measures["after_apply"] = _after_counts(after)
    # What the next full dry run would ask once this report is applied (the owner's go-ahead
    # number is per series, and the trial's own series are already answered here).
    plan.measures["still_to_ask_after_apply"] = len(choose_scope(after)[0])
    plan.measures["owner_reversals_in_force"] = sum(
        1 for s in after.series.values() if s.decided_by == OWNER and _reverses(s.evidence, s.order_matters)
    )
    plan.sections["already_does_not_matter"] = [
        {**_summary_of(s), "decided_by": s.decided_by, "reason": s.reason}
        for key, s in sorted(catalog.series.items())
        if not s.order_matters and not s.not_a_series
    ]
    plan.sections["waiting_from_earlier_runs"] = [
        {**_summary_of(s), "evidence": s.evidence}
        for key, s in sorted(catalog.series.items())
        if s.decided_by is None and order.put_to_both(s.evidence) and not s.not_a_series
    ]
    # No report was reviewed before these were written: the owner reads them here.
    plan.sections["decided_by_new_series_tasks"] = sorted(
        (
            {
                **_summary_of(s),
                "order_matters": s.order_matters,
                "decided_by": s.decided_by,
                "reason": s.reason,
                "asked_at": s.evidence["scout"].get("asked_at"),
            }
            for s in catalog.series.values()
            if s.decided_by in order.MODEL_DECIDERS and _asked_by(s.evidence) == NEW_SERIES_TASK
        ),
        key=lambda entry: (entry["asked_at"] or "", entry["series_id"]),
        reverse=True,
    )
    plan.sections["shared_books"] = shared_books_pairs(catalog)
    answered = {answers.series_id for answers in inputs.answers}
    plan.sections["no_works_not_asked"] = [
        _summary_of(s)
        for key, s in sorted(catalog.series.items())
        if s.needs_asking() and not s.works and key not in answered
    ]
    return plan


def catalog_after(catalog: Catalog, plan: Plan) -> Catalog:
    """The catalog as the plan's apply leaves it (the order columns only)."""
    series = dict(catalog.series)
    for token, step in plan.steps:
        state = series[token[1]]
        if token[0] == CLEAR_ORDER:
            # In memory the clear's database time is not known; any new stamp says "cleared".
            stamp = f"planned:{_digest(list(token))}"
            series[token[1]] = replace(
                state, order_matters=True, decided_by=None, reason=None, evidence={order.CLEARED_AT: stamp}
            )
        elif token[0] == KEEP_ANSWERS:
            series[token[1]] = replace(state, evidence=step.evidence)
        else:
            series[token[1]] = replace(
                state,
                order_matters=bool(step.order_matters),
                decided_by=step.decided_by,
                reason=step.reason,
                evidence=step.evidence,
            )
    return Catalog(series)


def _after_counts(catalog: Catalog) -> dict[str, Any]:
    live = [s for s in catalog.series.values() if not s.not_a_series]
    by = Counter(s.decided_by or "nobody" for s in live)
    return {
        "series": len(live),
        "order_matters_in_force": sum(1 for s in live if s.order_matters),
        "order_does_not_matter": sum(1 for s in live if not s.order_matters),
        "decided_by": {kind: by.get(kind, 0) for kind in (DATA, SCOUT, OWNER, "nobody")},
        "waiting_for_owner": sum(1 for s in live if s.decided_by is None and order.put_to_both(s.evidence)),
    }


def shared_books_pairs(catalog: Catalog) -> list[dict[str, Any]]:
    """Pairs of live series whose catalog works are mostly the same books: more than half of
    EACH one's works are in both (two numberings of one series, or a duplicate). An umbrella
    and its arc share all of the arc's books but not most of the umbrella's, so they are not
    listed. Report only: the owner switches one off if it should be."""
    works = {
        key: {w.work_id for w in s.works}
        for key, s in catalog.series.items()
        if not s.not_a_series and len(s.works) >= 2
    }
    pairs = []
    for first, second in combinations(sorted(works), 2):
        shared = len(works[first] & works[second])
        if shared >= 2 and 2 * shared > len(works[first]) and 2 * shared > len(works[second]):
            pairs.append(
                {
                    "first": _summary_of(catalog.series[first]),
                    "second": _summary_of(catalog.series[second]),
                    "shared": shared,
                }
            )
    return pairs


# --- asking ---------------------------------------------------------------------------------------


def _series_judge(answer: object, kwargs: Mapping[str, Any]) -> tuple[str, str | None]:
    """Why a series-side answer is not an answer, or None. Messages only, never the request."""
    if not isinstance(answer, dict):
        return SERIES_REQUEST, None
    errors = answer.get("errors")
    if errors:
        found = [str(e.get("message")) for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
        return SERIES_REQUEST, "; ".join(found)[:300] or "no message"
    if "data" not in answer:
        return SERIES_REQUEST, None  # no answer at all: the scout raises for that itself
    data = answer["data"]
    if not isinstance(data, dict) or not isinstance(data.get("series"), list):
        return SERIES_REQUEST, "the series request answered without a list of series"
    return SERIES_REQUEST, None


def series_watch(scout, *, interval: float, sleep: Callable[[float], None], clock: Callable[[], float]) -> _Paced:
    """The links backfill's pacing wrapper on the scout's request seam, judging series answers."""
    return _Paced(scout, interval, sleep, clock, judge=_series_judge)


def ask_hardcover_series(
    hardcover_id: int, scout, watch: _Paced, *, now: Callable[[], str] = _now
) -> HardcoverSeriesAnswer:
    """One series-side request. Call with no session open. A request that got no answer, or
    that Hardcover refused, is FAILED: never read as "no series"."""
    before = len(watch.refusals)
    try:
        data = scout._graphql(SERIES_QUERY, {"id": hardcover_id})
    except SourceUnavailableError as error:
        return HardcoverSeriesAnswer(FAILED, None, f"{type(error).__name__}: {error}"[:300], now())
    refused = watch.refusals[before:]
    if refused:
        said = "; ".join(dict.fromkeys(message for _kind, message in refused))
        return HardcoverSeriesAnswer(FAILED, None, f"Hardcover refused the request ({said})"[:400], now())
    rows = data.get("series") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return HardcoverSeriesAnswer(FAILED, None, "the series request answered without a list of series", now())
    if not rows:
        return HardcoverSeriesAnswer(NO_SERIES, None, "", now())
    try:
        books = order.series_books_of(rows[0])
    except ValueError as error:
        return HardcoverSeriesAnswer(FAILED, None, str(error)[:300], now())
    if books.series_id != hardcover_id:
        return HardcoverSeriesAnswer(FAILED, None, f"Hardcover answered with series {books.series_id}", now())
    return HardcoverSeriesAnswer(FOUND, books, "", now())


def scout_volumes(state: SeriesState, hardcover: HardcoverSeriesAnswer | None) -> list[Volume]:
    """The titles and positions the scout is shown: Hardcover's list when it answered, else
    the catalog's links. Never the other series a book is in (that is the data rule's input)."""
    if hardcover is not None and hardcover.books is not None and hardcover.books.volumes:
        return [
            Volume(None if v.position is None else format(v.position.normalize(), "f"), v.title)
            for v in hardcover.books.volumes
            if v.title
        ]
    return [Volume(w.position_text, w.title) for w in state.works[:MAX_CATALOG_TITLES] if w.title]


def ask_scout(
    order_scout,
    state: SeriesState,
    volumes: Sequence[Volume],
    *,
    question: str,
    asked_by: str | None = None,
    now: Callable[[], str] = _now,
) -> ScoutRecord:
    """One question to the scout (up to `WORST_CALLS_PER_QUESTION` billed calls). Call with no
    session open. Whatever the provider raised is a FAILED record; the caller adds the usage,
    when it is the one that counts it."""
    try:
        answer = order_scout.ask(state.name, state.authors, volumes)
    except Exception as error:  # noqa: BLE001 - one series' failure is recorded, not fatal
        return ScoutRecord(FAILED, None, question, f"{type(error).__name__}: {error}"[:300], now())
    if answer is None:
        return ScoutRecord(NO_VALID_ANSWER, None, question, "no valid answer", now())
    asked_at = now()
    evidence = {**dict(answer.evidence), "asked_at": asked_at}
    if asked_by is not None:
        evidence[ASKED_BY] = asked_by
    return ScoutRecord(VALID, ScoutAnswer(answer.answer, answer.reason, evidence), question, "", asked_at)


HARDCOVER_SOURCE = "hardcover_series"
SCOUT_SOURCE = "scout"


class OrderCheckpoint(Checkpoint):
    """This tool's answers so far (`series_backfill.Checkpoint`'s file handling): one line a
    Hardcover answer (keyed by series row, stamped with the Hardcover id asked about) and one
    a scout reply (stamped with the question key: backend, prompt version and text). Both are
    stamped with the owner's last clear of the row as it was when asked (`cleared_at`): after a
    new clear, nothing kept from before it is reused."""

    tool = TOOL_NAME
    version = CHECKPOINT_VERSION

    def _key_of(self, entry: dict[str, Any]) -> tuple[str, str]:
        if entry["source"] not in (HARDCOVER_SOURCE, SCOUT_SOURCE) or not isinstance(entry["answer"], dict):
            raise ValueError("shape")
        key = (entry["source"], canonical(entry["series_id"], "a checkpoint line's series"))
        if entry.get("cleared_at") is not None and not isinstance(entry["cleared_at"], str):
            raise ValueError("cleared_at")
        if entry["source"] == HARDCOVER_SOURCE:
            HardcoverSeriesAnswer.from_json(entry["answer"])
            if not isinstance(entry["hardcover_series_id"], int):
                raise ValueError("hardcover_series_id")
        else:
            ScoutRecord.from_json(entry["answer"])
        return key

    def add_hardcover(
        self, series_id: str, hardcover_id: int, answer: HardcoverSeriesAnswer, *, cleared_at: str | None = None
    ) -> None:
        entry = {
            "source": HARDCOVER_SOURCE,
            "series_id": series_id,
            "hardcover_series_id": hardcover_id,
            "cleared_at": cleared_at,
            "answer": answer.to_json(),
        }
        self._write((HARDCOVER_SOURCE, series_id), entry)

    def add_scout(self, series_id: str, record: ScoutRecord, *, cleared_at: str | None = None) -> None:
        entry = {"source": SCOUT_SOURCE, "series_id": series_id, "cleared_at": cleared_at, "answer": record.to_json()}
        self._write((SCOUT_SOURCE, series_id), entry)

    def _entry(self, source: str, series_id: str, cleared_at: str | None) -> dict[str, Any] | None:
        entry = self._lines.get((source, series_id))
        return entry if entry is not None and entry.get("cleared_at") == cleared_at else None

    def hardcover_as_kept(
        self, series_id: str, hardcover_id: int, cleared_at: str | None = None
    ) -> HardcoverSeriesAnswer | None:
        entry = self._entry(HARDCOVER_SOURCE, series_id, cleared_at)
        if entry is None or entry["hardcover_series_id"] != hardcover_id:
            return None
        return HardcoverSeriesAnswer.from_json(entry["answer"])

    def hardcover(
        self, series_id: str, hardcover_id: int, cleared_at: str | None = None
    ) -> HardcoverSeriesAnswer | None:
        """The kept FINAL answer (a failure is asked again)."""
        kept = self.hardcover_as_kept(series_id, hardcover_id, cleared_at)
        return None if kept is None or kept.status == FAILED else kept

    def scout_as_kept(self, series_id: str, question_key: str, cleared_at: str | None = None) -> ScoutRecord | None:
        entry = self._entry(SCOUT_SOURCE, series_id, cleared_at)
        if entry is None:
            return None
        record = ScoutRecord.from_json(entry["answer"])
        return record if record.question_sha256 == question_key else None

    def scout(self, series_id: str, question_key: str, cleared_at: str | None = None) -> ScoutRecord | None:
        """The kept VALID answer to this question (no valid answer and a failure are asked again)."""
        kept = self.scout_as_kept(series_id, question_key, cleared_at)
        return kept if kept is not None and kept.status == VALID else None


# generate_json retries once on an empty or invalid reply, and every try is billed.
WORST_CALLS_PER_QUESTION = 2
LIST_SCOPE_UP_TO = 50


def choose_scope(
    catalog: Catalog, *, ruled: Iterable[str] = (), limit: int | None = None, only: Sequence[str] | None = None
) -> tuple[list[str], list[str]]:
    """The series a dry run asks about, in id order, and the ones it skips for holding no work.

    A series with no work in the catalog is not asked (a model call that decides nothing a
    reader can see); a later run asks it once a work is linked. `only` keeps the named series
    (each still has to need asking); `limit` then keeps the first N. Deterministic for one
    catalog: the same command against the same rows names the same series.
    """
    skip = set(ruled)
    wanted = None if only is None else set(only)
    candidates = sorted(
        key
        for key, state in catalog.series.items()
        if state.needs_asking() and key not in skip and (wanted is None or key in wanted)
    )
    scope = [key for key in candidates if catalog.series[key].works]
    no_works = [key for key in candidates if not catalog.series[key].works]
    return (scope[:limit] if limit else scope), no_works


def _usage_of(totals) -> list[dict[str, Any]]:
    return usage_total({key: row[key] for key in _USAGE_KEYS} for row in totals.to_list())


def collect_answers(
    catalog: Catalog,
    in_scope: Sequence[str],
    hardcover_scout,
    order_scout,
    checkpoint: OrderCheckpoint,
    *,
    interval: float = DEFAULT_REQUEST_INTERVAL,
    max_requests: int = DEFAULT_MAX_REQUESTS,
    max_model_calls: int = DEFAULT_MAX_MODEL_CALLS,
    stop_after_failures: int = DEFAULT_STOP_AFTER_FAILURES,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    progress: Callable[[str], None] = print,
) -> tuple[tuple[SeriesAnswers, ...], dict[str, Any]]:
    """Ask both deciders about each series in scope that has no kept answer. Call with NO
    database session open. Before the first request it prints the series it will ask (up to
    `LIST_SCOPE_UP_TO` of them), the Hardcover requests, the questions and the worst-case
    billed model calls.

    `max_model_calls` bounds BILLED calls, as the usage rows count them: a question is asked
    only while the calls billed so far plus its worst case (`WORST_CALLS_PER_QUESTION`) fit.

    Returns:
        The answers as kept (a failure included) for every series in scope that has both a
        Hardcover answer (or no Hardcover id) and a scout reply, and the run's record:
        requests, questions, billed calls, reuse, the usage of this run, the usage recorded
        with the reused answers ("reused, paid earlier") and the two together (what priced
        these answers), and why it stopped early (None when it did not).
    """
    from agentic_librarian.style_vocab.trial import capture_usage

    states = [catalog.series[key] for key in in_scope]

    def final_hardcover(s: SeriesState) -> HardcoverSeriesAnswer | None:
        if s.hardcover_series_id is None:
            return None
        return checkpoint.hardcover(str(s.id), s.hardcover_series_id, s.cleared_at)

    def scout_reusable(s: SeriesState) -> bool:
        # Without a final Hardcover answer kept, the run asks Hardcover first and the question
        # (built from its list) is not known yet: announced as to be paid, never as reused.
        if s.hardcover_series_id is not None and final_hardcover(s) is None:
            return False
        key = order_scout.question_key(s.name, s.authors, scout_volumes(s, final_hardcover(s)))
        return checkpoint.scout(str(s.id), key, s.cleared_at) is not None

    hardcover_todo = sum(
        1
        for s in states
        if s.hardcover_series_id is not None
        and checkpoint.hardcover(str(s.id), s.hardcover_series_id, s.cleared_at) is None
    )
    reused_hardcover = sum(1 for s in states if s.hardcover_series_id is not None) - hardcover_todo
    reused_scout_now = sum(1 for s in states if scout_reusable(s))
    questions = len(states) - reused_scout_now
    progress(
        f"Before asking: {len(states)} series in scope. Hardcover requests: {hardcover_todo} (one a series with a "
        f"Hardcover id; {reused_hardcover} answers kept in {checkpoint.path}); questions to the scout: {questions} "
        f"(one a series; {reused_scout_now} valid answers kept), up to {WORST_CALLS_PER_QUESTION * questions} billed "
        "model calls (an empty or invalid reply is asked once more, and a series with no valid answer costs up to "
        "two calls on every run)"
    )
    if len(states) <= LIST_SCOPE_UP_TO:
        for s in states:
            progress(f"  {s.id} {s.name}")
    watch = series_watch(hardcover_scout, interval=interval, sleep=sleep, clock=clock)
    questions_asked = billed = hardcover_failures = scout_failures = reused_scout = searches = 0
    this_run: list[dict[str, Any]] = []
    paid_earlier: list[dict[str, Any]] = []
    stopped: str | None = None
    answers: list[SeriesAnswers] = []
    for done, state in enumerate(states, start=1):
        key, cleared = str(state.id), state.cleared_at
        hardcover = None
        if state.hardcover_series_id is not None:
            hardcover = checkpoint.hardcover(key, state.hardcover_series_id, cleared)
            if hardcover is None:
                if watch.requests + 1 > max_requests:
                    stopped = f"the request budget (--max-requests {max_requests}) is used up"
                    break
                hardcover = ask_hardcover_series(state.hardcover_series_id, hardcover_scout, watch)
                checkpoint.add_hardcover(key, state.hardcover_series_id, hardcover, cleared_at=cleared)
                hardcover_failures = hardcover_failures + 1 if hardcover.status == FAILED else 0
                if hardcover_failures >= stop_after_failures:
                    stopped = f"Hardcover failed for {hardcover_failures} series in a row (last: {hardcover.detail})"
                    break
            if hardcover.status == FAILED:
                # Nothing is decided without the data rule's answer: the scout is not paid for.
                record = ScoutRecord(FAILED, None, "", "not asked: the Hardcover request failed", "")
                answers.append(SeriesAnswers(key, state.hardcover_series_id, state.name, hardcover, record, cleared))
                continue
        volumes = scout_volumes(state, hardcover)
        question = order_scout.question_key(state.name, state.authors, volumes)
        record = checkpoint.scout(key, question, cleared)
        if record is None:
            if billed + WORST_CALLS_PER_QUESTION > max_model_calls:
                stopped = (
                    f"the model call budget (--max-model-calls {max_model_calls}, billed calls) is used up: "
                    f"{billed} billed, and one more question can cost {WORST_CALLS_PER_QUESTION}"
                )
                break
            questions_asked += 1
            with capture_usage() as per_question:
                record = ask_scout(order_scout, state, volumes, question=question)
            cost = tuple(_usage_of(per_question))
            record = replace(record, usage=cost)
            # A call that failed before reporting usage may still have been billed.
            billed += max(1, sum(row["calls"] for row in cost))
            this_run.extend(cost)
            if record.answer is not None:
                searches += len(record.answer.evidence.get("search_queries") or [])
            checkpoint.add_scout(key, record, cleared_at=cleared)
            scout_failures = scout_failures + 1 if record.status == FAILED else 0
        else:
            reused_scout += 1
            paid_earlier.extend(record.usage)
        answers.append(SeriesAnswers(key, state.hardcover_series_id, state.name, hardcover, record, cleared))
        if scout_failures >= stop_after_failures:
            stopped = f"the scout failed for {scout_failures} series in a row (last: {record.detail})"
            break
        if done % PROGRESS_EVERY == 0:
            progress(f"  {done} of {len(states)} series asked ({watch.requests} requests, {billed} billed model calls)")
    run = {
        "series_in_scope": len(states),
        # What was announced before asking: never lower than what the run could spend.
        "announced": {
            "hardcover_requests": hardcover_todo,
            "questions": questions,
            "billed_model_calls_at_most": WORST_CALLS_PER_QUESTION * questions,
        },
        "hardcover_requests": watch.requests,
        "questions_asked": questions_asked,
        "billed_model_calls": billed,
        "answers_reused": {"hardcover": reused_hardcover, "scout": reused_scout},
        "usage_this_run": usage_total(this_run),
        "usage_reused_paid_earlier": usage_total(paid_earlier),
        "usage_pricing_these_answers": usage_total(this_run + paid_earlier),
        "searches": searches,
        "scout_backend": getattr(order_scout, "backend", None),
        "scout_shape_enforced": getattr(order_scout, "shape_enforced", None),
        "checkpoint": str(checkpoint.path),
        "checkpoint_database": checkpoint.database,
        "stopped": stopped,
    }
    return tuple(answers), run


# --- report ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    generated_at: str
    database: str
    inputs: PlanInputs
    operations: tuple[Token, ...]


def plan_sha256(inputs: PlanInputs, operations: Iterable[Token]) -> str:
    return merge_repair.plan_sha256(inputs.to_json(), operations)


def summarize(plan: Plan, *, run: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The counts a report states and a test checks against the database."""
    return {
        "series_answered": len(plan.inputs.answers),
        "rulings": len(plan.inputs.rulings),
        "operations": len(plan.steps),
        "by_operation": plan.counts(),
        "lists": {name: len(items) for name, items in plan.sections.items()},
        "measures": plan.measures,
        "run": dict(run) if run is not None else None,
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str, run: Mapping[str, Any] | None = None) -> str:
    """Render the report an operator reviews and ``--apply`` reads back."""
    operations = plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "summary": summarize(plan, run=run),
        **plan.sections,
        "inputs": plan.inputs.to_json(),
        "plan_sha256": plan_sha256(plan.inputs, operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: Not this tool's report, malformed, or edited after it was written.
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a series order report (expected tool {TOOL_NAME!r})")
    if payload.get("format_version") != FORMAT_VERSION:
        raise ReportError(f"unsupported report format version {payload.get('format_version')!r}")
    for name, allowed in (
        ("generated_at", str),
        ("database", str),
        ("inputs", dict),
        ("operations", list),
        ("summary", dict),
    ):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    raw = payload["inputs"]
    if not isinstance(raw.get("answers"), list) or not isinstance(raw.get("rulings"), list):
        raise ReportError("the report's inputs are malformed")
    try:
        rulings = []
        for item in raw["rulings"]:
            if not (isinstance(item, list) and len(item) == 3 and all(isinstance(v, str) for v in item)):
                raise ValueError(f"a ruling is malformed: {item!r}")
            (ruling,) = parse_rulings(OwnerRuling(*item).line())
            if ruling != OwnerRuling(*item):
                raise ValueError(f"a ruling is malformed: {item!r}")
            rulings.append(ruling)
        inputs = PlanInputs(tuple(SeriesAnswers.from_json(a) for a in raw["answers"]), tuple(rulings))
    except (ValueError, PlanError) as error:
        raise ReportError(str(error)) from error
    operations = []
    for index, token in enumerate(payload["operations"]):
        if (
            not (isinstance(token, list) and token and all(isinstance(v, str) for v in token))
            or token[0] not in OPERATIONS
        ):
            raise ReportError(f"operation {index} is malformed: {token!r}")
        operations.append(tuple(token))
    if len(set(operations)) != len(operations):
        raise ReportError("an operation is listed more than once")
    if payload["summary"].get("operations") != len(operations):
        raise ReportError("summary.operations does not match the operations listed")
    if payload.get("plan_sha256") != plan_sha256(inputs, operations):
        raise ReportError(
            "the inputs and operations do not match the report's own hash: the report was edited after it was written. "
            "Run a new dry run and review that report."
        )
    return Report(payload["generated_at"], payload["database"], inputs, tuple(sorted(operations)))


# --- rulings ------------------------------------------------------------------------------------------


def _series_ref(text_value: str, line: str) -> str:
    if text_value.lower().startswith(HARDCOVER_REF):
        digits = text_value[len(HARDCOVER_REF) :]
        if not digits.isdigit() or not 1 <= int(digits) <= _MAX_HARDCOVER_ID:
            raise PlanError(f"ruling {line!r}: {text_value!r} is not hardcover:<a Hardcover series id>")
        return f"{HARDCOVER_REF}{int(digits)}"
    return canonical(text_value, f"ruling {line!r}: the series")


def ruling_of(series: str, value: str, reason: str) -> OwnerRuling:
    """One ruling, checked.

    Raises:
        PlanError: A series that is neither a row id nor hardcover:<id>, a value other than on,
            off or clear, or a reason that is not one line.
    """
    line = f"{series} {value} {reason}"
    if value.lower() not in RULING_VALUES:
        raise PlanError(f"ruling {line!r}: the value must be on, off or clear")
    try:
        cleaned = order.clean_reason(reason)
    except order.OrderWriteError as error:
        raise PlanError(f"ruling {line!r}: {error}") from error
    return OwnerRuling(_series_ref(series, line), value.lower(), " ".join(cleaned.split()))


def parse_rulings(content: str) -> tuple[OwnerRuling, ...]:
    """The rulings file: `<series> on|off|clear <reason>` a line; blank lines and `#` comments
    ignored (so a reason cannot hold a `#`).

    Raises:
        PlanError: A line of another shape.
    """
    rulings = []
    for line in input_lines(content):
        fields = line.split()
        if len(fields) < 3:
            raise PlanError(f"ruling {line!r} is not '<series_id | hardcover:ID> on|off|clear <reason>'")
        rulings.append(ruling_of(fields[0], fields[1], " ".join(fields[2:])))
    return tuple(rulings)


# --- database ---------------------------------------------------------------------------------------


def _require_schema(session: Session, outcome: str) -> None:
    if not service.tables_exist(session):
        raise RepairRefusedError(
            f"the series tables do not exist (migration {service.MIGRATION} is not applied); {outcome}"
        )
    if not service.ruling_columns_exist(session):
        raise RepairRefusedError(
            f"the series rulings columns do not exist (migration {service.RULINGS_MIGRATION} is not applied); {outcome}"
        )


def _one(changed: int, token: Token) -> None:
    if changed != 1:
        raise RepairRefusedError(f"{list(token[:2])} changed {changed} rows, not 1; rolled back, nothing was changed")


def execute_plan(session: Session, plan: Plan) -> dict[str, int]:
    """Write exactly the plan through series/order.py, each statement changing its one row.
    The caller commits."""
    for token, step in sorted(plan.steps, key=lambda item: item[0]):
        series_id = UUID(token[1])
        if token[0] == CLEAR_ORDER:
            _one(order.clear_decision(session, series_id, was_decided_by=step.was_decided_by), token)
        elif token[0] == KEEP_ANSWERS:
            _one(order.record_answers(session, series_id, step.evidence or {}), token)
        else:
            changed = order.record_decision(
                session,
                series_id,
                order_matters=bool(step.order_matters),
                decided_by=step.decided_by,
                reason=step.reason,
                evidence=step.evidence or {},
                was_decided_by=step.was_decided_by,
            )
            _one(changed, token)
    return plan.counts()


def apply_report(session: Session, report: Report) -> tuple[Plan, dict[str, int]]:
    """Apply exactly the reviewed operations, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Another apply is running, the schema is not at head, the rows
            could not be locked in time, or the plan made now differs (`DriftError`).
    """
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    session.execute(IDLE_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another series order apply is running; nothing was changed")
    _require_schema(session, "nothing was changed")
    named = sorted({UUID(token[1]) for token in report.operations})
    try:
        # Lock, then plan, then write: a decision committed while this waits is seen by the plan.
        session.execute(LOCK_SERIES)
        if named:
            session.execute(order.lock_rows_statement(named)).all()
    except OperationalError as error:
        raise RepairRefusedError(f"could not lock the rows in time; nothing was changed: {error.orig}") from error
    try:
        plan = plan_order(load_catalog(session), report.inputs)
    except PlanError as error:
        raise RepairRefusedError(f"the database has drifted from the report; nothing was changed: {error}") from error
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    return plan, execute_plan(session, plan)


def _read(db_manager: DatabaseManager) -> Catalog:
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        _require_schema(session, "nothing was read")
        catalog = load_catalog(session)
        session.rollback()
    return catalog


# --- CLI ----------------------------------------------------------------------------------------------


def _hardcover_scout():
    from agentic_librarian.scouts.metadata_scout import HardcoverScout

    scout = HardcoverScout()
    if not scout.api_key:
        raise RepairRefusedError("HARDCOVER_API_KEY is not set; the order report cannot ask Hardcover")
    return scout


def _order_scout(*, allow_prompt_json: bool = False):
    from agentic_librarian.scouts.series_order_scout import SeriesOrderScout

    try:
        scout = SeriesOrderScout()
    except ValueError as error:
        raise RepairRefusedError(f"the scout cannot be built: {error}") from error
    if not scout.shape_enforced and not allow_prompt_json:
        raise RepairRefusedError(
            f"the scout's backend ({scout.backend}) does not enforce the answer shape: it asks for JSON in the prompt. "
            "Run with the default backend, or pass --allow-prompt-json-scout to accept prompt-requested answers"
        )
    return scout


def _only(args: argparse.Namespace) -> list[str] | None:
    """The series --only and --only-file name, as canonical ids; None when neither is given."""
    if not args.only and not args.only_file:
        return None
    named = list(args.only or ())
    if args.only_file:
        named += input_lines(read_text(args.only_file, "--only-file"))
    return sorted({canonical(value, "--only") for value in named})


@dataclass(frozen=True)
class SettleResult:
    """What `settle_check` found.

    Attributes:
        left: Operations the report's inputs still plan against the catalog as it is now.
        missing: Series the report planned for that are not found as it saw them (`gone`,
            `stale`), or a ruling that cannot be planned: a database that lacks the report's
            rows would otherwise read as "nothing left".
    """

    left: list[Token]
    missing: list[dict[str, Any]]

    @property
    def settled(self) -> bool:
        """Nothing left to apply from this report, and every series it planned for was found.
        Not "every series is decided": a series kept for the owner is settled too."""
        return not self.left and not self.missing


def settle_check(catalog: Catalog, report: Report) -> SettleResult:
    """Re-plan a report's recorded inputs against the catalog as it is now. Asks nothing,
    writes nothing."""
    try:
        plan = plan_order(catalog, report.inputs)
    except PlanError as error:
        return SettleResult([], [{"series_id": None, "why": str(error)}])
    planned_for = {token[1] for token in report.operations}
    missing = [
        {"series_id": entry["series_id"], "name": entry.get("name"), "why": why}
        for why in ("gone", "stale")
        for entry in plan.sections[why]
        if entry["series_id"] in planned_for
    ]
    return SettleResult(plan.operations(), missing)


def _read_report(where: str) -> tuple[Report, str]:
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    try:
        return parse_report(data.decode("utf-8")), report_store.sha256(data)
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error


def _settle(db_manager: DatabaseManager, args: argparse.Namespace) -> bool:
    report, sha = _read_report(location(args.report))
    target = database_label(db_manager.engine)
    if report.database != target and args.accept_report_database != report.database:
        raise RepairRefusedError(
            f"the report was generated against {report.database}, not {target}; nothing was checked. If that is "
            f"this database through another address, pass --accept-report-database '{report.database}'"
        )
    found = settle_check(_read(db_manager), report)
    print(
        f"Settle check of {args.report} (SHA-256 {sha}) against {target}: {len(found.left)} operation(s) still "
        f"planned, {len(found.missing)} series the report planned for not found as it saw them; nothing was asked"
    )
    for token in found.left:
        print(f"  still planned: {list(token[:2])} {token[0]}")
    for entry in found.missing:
        print(f"  not found: {entry['series_id']} ({entry['why']})")
    print("SETTLED" if found.settled else "NOT SETTLED")
    return found.settled


def _rulings(args: argparse.Namespace) -> tuple[OwnerRuling, ...]:
    found = [ruling_of(*item) for item in args.set_order or ()]
    if args.rulings:
        found += parse_rulings(read_text(args.rulings, "rulings file"))
    return tuple(found)


def format_summary(plan: Plan, database: str, run: Mapping[str, Any] | None) -> str:
    """The dry run's printed summary: counts only."""
    summary = summarize(plan, run=run)
    lines = ["Series order report (GH #300) - dry run (nothing was changed)", f"Database: {database}"]
    if run is not None:
        lines.append(
            f"This run: {run['hardcover_requests']} Hardcover requests, {run['questions_asked']} questions, "
            f"{run['billed_model_calls']} billed model calls, {run['searches']} searches reported; answers reused "
            f"{run['answers_reused']}; scout backend {run['scout_backend']}"
        )
        lines += [f"  usage this run: {row}" for row in run["usage_this_run"]] or ["  usage this run: none"]
        lines += [f"  usage of reused answers (paid earlier): {row}" for row in run["usage_reused_paid_earlier"]]
        lines += [f"  usage that priced these answers: {row}" for row in run["usage_pricing_these_answers"]]
    lines.append(f"Operations: {summary['by_operation']}")
    lines.append(f"Lists: {summary['lists']}")
    measures = plan.measures
    lines.append(f"Scout answers: {measures['scout_answers']}; data verdicts: {measures['data_verdicts']}")
    lines.append(f"For the owner's ruling: {measures['for_owner_ruling']}")
    lines.append(f"After the apply: {measures['after_apply']}")
    lines.append(f"Series still to ask after this report is applied: {measures['still_to_ask_after_apply']}")
    return "\n".join(lines)


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    rulings = _rulings(args)
    where = location(args.report)
    target = report_store.parse_location(where)
    if isinstance(target, Path) and target.exists():
        raise RepairRefusedError(f"{target} already exists; choose a new report name (reports are never overwritten)")
    database = database_label(db_manager.engine)
    catalog = _read(db_manager)
    # A ruling that cannot be planned refuses now, not after the sources were asked.
    plan_order(catalog, PlanInputs((), rulings))
    answers: tuple[SeriesAnswers, ...] = ()
    run = None
    if not args.rulings_only:
        ruled = {str(_resolve(catalog, r.series).id) for r in rulings}
        in_scope, no_works = choose_scope(catalog, ruled=ruled, limit=args.limit, only=_only(args))
        if no_works:
            print(f"{len(no_works)} series hold no work and are not asked (listed as no_works_not_asked)")
        checkpoint = OrderCheckpoint.open(args.checkpoint, database, accept_database=args.accept_checkpoint_database)
        if checkpoint.database != database:
            print(f"NOTE: using answers kept for {checkpoint.database} (--accept-checkpoint-database).")
        # From here until the sources have answered no session is open (ADR-059).
        answers, run = collect_answers(
            catalog,
            in_scope,
            _hardcover_scout(),
            _order_scout(allow_prompt_json=args.allow_prompt_json_scout),
            checkpoint,
            interval=args.request_interval,
            max_requests=args.max_requests,
            max_model_calls=args.max_model_calls,
            stop_after_failures=args.stop_after_failures,
        )
        run["limit"] = args.limit
        run["only"] = _only(args)
        if run["stopped"]:
            raise RepairRefusedError(
                f"the dry run stopped: {run['stopped']}. {run['hardcover_requests']} requests and {run['billed_model_calls']} "
                f"billed model calls were made in this run and every answer is kept in {checkpoint.path}; run the same command "
                "again to continue from there. No report was written."
            )
        failed = [a for a in answers if a.hardcover is not None and a.hardcover.status == FAILED]
        if len(failed) > args.allow_failed:
            raise RepairRefusedError(
                f"Hardcover failed for {len(failed)} of {len(answers)} series; no report was written. First failure: "
                f"{failed[0].hardcover.detail}. Run the same command again: only the failed series are asked "
                "(--allow-failed N plans anyway, listing them under hardcover_failed)."
            )
        catalog = _read(db_manager)
    plan = plan_order(catalog, PlanInputs(answers, rulings))
    data = serialize_report(plan, generated_at=datetime.now(UTC).isoformat(), database=database, run=run).encode(
        "utf-8"
    )
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, database, run))
    print(f"Report written to: {where}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --expect-report-sha256 <that SHA-256>"
    )


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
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
    print(f"Series order report - apply ({len(report.operations)} operations in the report)")
    print(f"Database: {target}")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was changed. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: applying a report generated against {report.database} (--accept-report-database).")
    with db_manager.get_session() as session:
        _plan, counts = apply_report(session, report)
    print("APPLIED:")
    for name, count in counts.items():
        if count:
            print(f"  {name}: {count}")


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #300: decide whether each series' order matters (Hardcover's list and a scout's answer), "
        "and record the owner's rulings. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Apply exactly the operations in --report.")
    mode.add_argument(
        "--settle-check",
        action="store_true",
        help="Re-plan --report's recorded inputs against the database as it is now and print what is still planned "
        "(nothing, once it is applied). Asks nothing, writes nothing; exits 1 if anything is still planned.",
    )
    parser.add_argument("--report", required=True, help="A local path or gs://bucket/object (never overwritten).")
    parser.add_argument("--checkpoint", help="Dry run: the local JSON-lines file the answers are appended to.")
    parser.add_argument(
        "--accept-checkpoint-database",
        help="Dry run: the 'database' in the checkpoint's first line, when it was made against a copy of this one.",
    )
    parser.add_argument(
        "--set-order",
        nargs=3,
        action="append",
        metavar=("SERIES", "VALUE", "REASON"),
        help="Dry run: the owner's ruling: a series row id or hardcover:ID, on|off|clear, and a one-line reason "
        "(quote it). Repeatable.",
    )
    parser.add_argument("--rulings", help="Dry run: a file of '<series> on|off|clear <reason>' lines.")
    parser.add_argument("--rulings-only", action="store_true", help="Dry run: plan only the rulings; ask nothing.")
    parser.add_argument(
        "--limit",
        type=int,
        help="Dry run: only the first N series in id order among those that still need asking (the trial). After "
        "an apply those are decided, so the same command names the NEXT N: use --settle-check to re-check a report.",
    )
    parser.add_argument("--only", nargs="+", metavar="SERIES_ID", help="Dry run: ask only these series row ids.")
    parser.add_argument("--only-file", help="Dry run: a file of series row ids to ask, one a line.")
    parser.add_argument(
        "--allow-prompt-json-scout",
        action="store_true",
        help="Dry run: accept a scout backend that asks for JSON in the prompt instead of enforcing the answer shape "
        "(AGENT_BACKEND=claude).",
    )
    parser.add_argument("--request-interval", type=float, default=DEFAULT_REQUEST_INTERVAL)
    parser.add_argument("--max-requests", type=int, default=DEFAULT_MAX_REQUESTS)
    parser.add_argument("--max-model-calls", type=int, default=DEFAULT_MAX_MODEL_CALLS)
    parser.add_argument("--stop-after-failures", type=int, default=DEFAULT_STOP_AFTER_FAILURES)
    parser.add_argument("--allow-failed", type=int, default=0)
    parser.add_argument("--expect-report-sha256", help="Apply (required): the approved report's SHA-256.")
    parser.add_argument("--accept-report-database", help="Apply: the report's 'database', when it is this one.")
    return parser


def check_arguments(args: argparse.Namespace) -> None:
    """Refuse arguments that do not fit together.

    Raises:
        RepairRefusedError: The arguments do not fit.
    """
    for item in args.set_order or ():
        ruling_of(*item)
    for value in args.only or ():
        canonical(value, "--only")
    dry_run_inputs = (
        args.checkpoint
        or args.accept_checkpoint_database
        or args.set_order
        or args.rulings
        or args.rulings_only
        or args.limit is not None
        or args.only
        or args.only_file
        or args.allow_failed
        or args.allow_prompt_json_scout
    )
    if args.settle_check:
        if dry_run_inputs or args.expect_report_sha256:
            raise RepairRefusedError(
                "--settle-check takes only --report (and --accept-report-database): it re-plans what the report recorded"
            )
        return
    if args.apply:
        if dry_run_inputs:
            raise RepairRefusedError(
                "--checkpoint, --accept-checkpoint-database, --set-order, --rulings, --rulings-only, --limit, --only, "
                "--only-file, --allow-failed and --allow-prompt-json-scout are dry-run inputs; an apply uses what is "
                "recorded in the report"
            )
        if not args.expect_report_sha256:
            raise RepairRefusedError("--apply needs --expect-report-sha256 <the approved report's SHA-256>")
        return
    if args.expect_report_sha256 or args.accept_report_database:
        raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply only")
    if args.rulings_only:
        if not (args.set_order or args.rulings):
            raise RepairRefusedError("--rulings-only needs --set-order or --rulings")
        if args.checkpoint or args.limit is not None or args.only or args.only_file or args.allow_failed:
            raise RepairRefusedError(
                "--rulings-only asks nothing: --checkpoint, --limit, --only and --allow-failed do not apply"
            )
        return
    if not args.checkpoint:
        raise RepairRefusedError(
            "a dry run that asks needs --checkpoint <local file>, so a run that stops keeps its answers"
        )
    if (
        args.request_interval < 0
        or args.allow_failed < 0
        or args.max_requests < 1
        or args.max_model_calls < 1
        or args.stop_after_failures < 1
        or (args.limit is not None and args.limit < 1)
    ):
        raise RepairRefusedError(
            "--request-interval and --allow-failed must be >= 0, and --max-requests, --max-model-calls, "
            "--stop-after-failures and --limit >= 1"
        )


def main(argv: list[str] | None = None) -> int:
    """Operator entry point.

    Returns:
        0 when the run did what was asked, 1 when it refused (nothing was changed).
    """
    args = build_parser().parse_args(argv)
    db_manager = DatabaseManager()
    try:
        if db_manager.engine.dialect.name != "postgresql":
            raise RepairRefusedError("this tool only runs against PostgreSQL")
        check_arguments(args)
        if args.settle_check:
            return 0 if _settle(db_manager, args) else 1
        if args.apply:
            _apply(db_manager, args)
        else:
            _dry_run(db_manager, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
