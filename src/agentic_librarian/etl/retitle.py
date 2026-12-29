"""Take the series out of the stored titles: "Fourth Wing (The Empyrean, #1)" becomes "Fourth Wing"
(GH #300, ADR-129). Plan, report, apply, undo.

A Goodreads export writes a book's series into its title, and the import stored it so. The series is data
since ADR-104 and stands under the author on every screen since ADR-125. New books are stored without it
(`series/stored_title.py`); this tool changes the titles that were there before.

THREE KINDS OF CHANGE, each an operation of its own:

* `drop_label`: the title loses its series label. When it may is the screen's rule and no second one
  (`series/display.title_without_label`): every part of the label was understood, and the book is linked to
  every series it names, at that number. Spaces too many go with it.
* `trim`: only spaces go: at either end, or one of two in a row ("Outlander "); and with them, as in every kind, a
  zero-width space or a byte-order mark (`core.titles`).
* `set_title`: a title by hand, from the corrections file. For a book stored under its series ("Mistborn", which
  is The Final Empire) and for a label that does not match its link ("Archer's Voice (Pelion Lake, #1)", linked
  as Where Love Meets Destiny #1). One line a book, with a reason; a book in the file is changed by its line alone:

      title <work_id> <the new title>  # why

NEVER CHANGED, and listed with the reason (`left_alone`; `REASONS` says what each means):

* a title that another work of one of the book's contributors already has, or would have by this plan, by the
  rule the lookup takes two titles for one book (`two_phase._same_title`). Such a pair may be one book twice;
* a title that would name another book of the series ("Saga" for volume 2 of Saga), or be empty;
* a title whose change would take a "Because you loved X" line from a card, or point it at another book.
  `suggestions.because_title` keeps the title a card named, and is matched to the reader's books by title. The
  dry run and the apply count the lines before and after, over all readers and as numbers only.

`import_rows.raw_title`, the reader's own upload, is not read and not changed. Nothing but `works.title` is written.

THE GATE (CLAUDE.md rules 6 and 7). The dry run reads in one REPEATABLE READ, READ ONLY transaction and writes a JSON
report (local or ``gs://``, never overwritten) and, beside it, the same changes as a Markdown table for a person to
read. The corrections and the operations are hashed together. An operation names the work, both titles, and the
credits and series links it was decided on. ``--apply --report <r> --expect-report-sha256 <sha>``, in one
transaction: this tool's advisory lock and the links backfill's, the tables the plan reads locked against writers,
a plan made again from the report's corrections, and a refusal unless its operations equal the reviewed ones in both
directions. So a title, a link or a credit that changed, a work of the same title that came or went, and a new book
that needs a change each refuse the whole report. Every UPDATE names the title it replaces, and what was written is
read back before the commit. It asks no source and no model.

UNDO. ``--undo`` with the same report gives each work its old title back where its title is still the one the
apply wrote; a title that was changed again since is left and listed.

SCHEMA. Runs at head and needs no migration of its own. It is no migration gate, so there is no earlier schema it
must tolerate (rule 11); every statement names its columns.

Residuals:
- A deep pass that is running on a book while its title is changed by hand (`set_title`) comes back with the old title,
  which is then no title of the book, and stores the book a second time. (For the other two kinds persist finds the
  work by the lookup's rule.) The runbook applies while no enrichment runs.
- Two works of the same author that no reader of titles can tell apart are left alone, also when their series links
  could tell them apart: too many rules go by title and author.
- A card that is written between the dry run and the apply can hold back a change, and the apply then refuses.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import Select, String, column, select, text, update, values
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.core.titles import INVISIBLE
from agentic_librarian.db.models import Author, Suggestions, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import merge_repair, report_store, series_backfill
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
    location,
    read_text,
)
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.pitches import service as pitches
from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, without_series_label
from agentic_librarian.series import service as series_service
from agentic_librarian.series.display import (
    AT_ANOTHER_PLACE,
    NAMES_ANOTHER_BOOK,
    NOT_IN_THE_SERIES,
    NOT_READ_WHOLE,
    LinkRow,
    carries,
    place_text,
    read_links,
    why_label_stays,
)
from agentic_librarian.series.names import SeriesLink, label_links, series_key, without_kind_word
from agentic_librarian.series.stored_title import bare_title, tidy

TOOL_NAME = "retitle-works-300"
FORMAT_VERSION = 1

DROP_LABEL, TRIM, SET_TITLE = "drop_label", "trim", "set_title"
KINDS = {
    DROP_LABEL: "The title loses its series label: the book is linked to every series the label names, at that number.",
    TRIM: "Only spaces go: at either end, or one of two in a row; and a zero-width space or a byte-order mark.",
    SET_TITLE: "A title by hand, from the corrections file.",
}

# Why a title is left alone, besides the display's own reasons for a label that stays.
TITLE_TAKEN = "title_taken"
NOT_ITS_TITLE = "names_another_book"
EMPTY = "would_be_empty"
LOSES_A_LINE = "a_card_would_lose_its_line"
NO_CONTRIBUTOR = "no_contributor"
HASH_ONLY = "hash_but_no_label"
REASONS = {
    NAMES_ANOTHER_BOOK: "The title without its label is the series' own name, and the book is not its first volume.",
    NOT_READ_WHOLE: "The label says more than was understood, so a part of it would be lost.",
    NOT_IN_THE_SERIES: "The book is not linked to a series the label names.",
    AT_ANOTHER_PLACE: "The book is linked to that series at another place, or at none.",
    TITLE_TAKEN: "Another work of one of its contributors has that title, or would have it. Perhaps one book twice.",
    NOT_ITS_TITLE: "The title by hand is the name of a series the book is a later volume of: it would name volume 1.",
    EMPTY: "Nothing would be left.",
    LOSES_A_LINE: "A 'Because you loved ...' line of a card would go, or name another book.",
    NO_CONTRIBUTOR: "Nobody is credited, so nothing can say whether another work of theirs has the title.",
    HASH_ONLY: "The title has a '#' and no series label that is read.",
}

# Advisory-lock class of this tool's apply (301 and 302 are the links backfill's and the order report's).
LOCK_NAMESPACE = 303
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('retitle-works-apply'))")
# Every writer of what the plan reads waits until this commits; readers do not. In the order the write path
# takes them (etl/persist.py), so that a book being added and this wait for each other and do not deadlock.
LOCK_TABLES = text("LOCK TABLE authors, works, work_contributors, series, work_series IN SHARE ROW EXCLUSIVE MODE")
# Rows per UPDATE.
BULK_ROWS = 500


# --- what a plan is made from ------------------------------------------------------------------------------


@dataclass(frozen=True)
class WorkRow:
    """A work as the plan sees it.

    Attributes:
        title: As stored.
        authors: The names credited as Author, sorted: for the reader of the report.
        contributors: Every credited name, in any role, sorted: whom the lookup goes by.
    """

    title: str
    authors: tuple[str, ...] = ()
    contributors: tuple[str, ...] = ()


class CardReader(NamedTuple):
    """One reader's rows that a "Because you loved X" line depends on. Never in a report.

    Attributes:
        named: The titles their cards name, one for each card.
        reads: (work id, title, rating) of every read, newest first.
        on_list: (work id, title) of their To Read entries, newest first.
    """

    named: Sequence[str]
    reads: Sequence[tuple[UUID, str, int | None]]
    on_list: Sequence[tuple[UUID, str]]


@dataclass(frozen=True)
class Catalog:
    """The rows a plan is made from.

    Attributes:
        works: Every work, by id.
        links: Work id to its series links; those to a series ruled "not a series" are not among them.
        readers: Every reader who has a card that names a book as its reason.
    """

    works: Mapping[UUID, WorkRow]
    links: Mapping[UUID, Sequence[LinkRow]] = field(default_factory=dict)
    readers: Sequence[CardReader] = ()


class Correction(NamedTuple):
    """One line of the corrections file."""

    work_id: UUID
    title: str
    reason: str

    def to_json(self) -> list[str]:
        return [str(self.work_id), self.title, self.reason]


# --- the plan (pure) ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One title to change.

    Attributes:
        kind: DROP_LABEL, TRIM or SET_TITLE.
        old, new: The title as it is and as it is to be.
        said_by: For DROP_LABEL, the series links that carry what the label said ("The Empyrean #1").
        why: For the reader of the report.
    """

    kind: str
    work_id: UUID
    old: str
    new: str
    said_by: tuple[str, ...]
    why: str

    def token(self, work: WorkRow, links: Sequence[LinkRow]) -> Token:
        """The operation as reviewed: a title, a credit or a link that changed since makes it another one."""
        credited = "; ".join(work.contributors)
        return (self.kind, str(self.work_id), self.old, self.new, credited, _links_signature(links))


@dataclass(frozen=True)
class LeftAlone:
    """A title that is not changed though it has a label, a "#" or a space too many, or a line in the file.

    Attributes:
        wanted: The title it would have had; None when no other was in question.
        reason: A key of REASONS; `detail` says it about this book.
        others: The works that have the title already.
        by_hand: Whether a line of the corrections file asked for the change.
    """

    work_id: UUID
    title: str
    reason: str
    detail: str
    wanted: str | None = None
    others: tuple[UUID, ...] = ()
    by_hand: bool = False


@dataclass(frozen=True)
class CardLines:
    """How many "Because you loved X" lines the cards of all readers show: with the titles as they are, with the
    planned ones, and how many of the first would be gone or name another book."""

    cards: int = 0
    before: int = 0
    after: int = 0
    lost: int = 0


@dataclass
class Plan:
    """What an apply does, and what the reviewer reads beside it."""

    catalog: Catalog
    corrections: tuple[Correction, ...]
    changes: list[Change] = field(default_factory=list)
    left_alone: list[LeftAlone] = field(default_factory=list)
    in_force: list[Correction] = field(default_factory=list)
    lines: CardLines = CardLines()

    def operations(self) -> list[Token]:
        """Every change as a token, sorted: the reviewed set."""
        return sorted(
            change.token(self.catalog.works[change.work_id], self.catalog.links.get(change.work_id, ()))
            for change in self.changes
        )


def _links_signature(links: Sequence[LinkRow]) -> str:
    """The links exactly, less what no rule here reads (the series' size)."""
    return "; ".join(
        sorted(
            f"{link.series_id} {link.name} {link.match_key} {','.join(link.alias_keys)} {place_text(link)}"
            for link in links
        )
    )


def _shown(link: LinkRow) -> str:
    return f"{link.name} {place_text(link)}".rstrip()


def _entry_text(entry: SeriesLink) -> str:
    return f"{entry.name} #{entry.position_text}"


def _label_detail(reason: str, entry: SeriesLink | None, links: Sequence[LinkRow]) -> str:
    linked = "; ".join(_shown(link) for link in links) or "no series"
    if entry is None:
        return f"linked to {linked}"
    if reason == NAMES_ANOTHER_BOOK:
        return f"the label says {_entry_text(entry)}"
    return f"the label says {_entry_text(entry)}; linked to {linked}"


def _names_volume_one(title: str, links: Sequence[LinkRow]) -> LinkRow | None:
    """The series whose own name `title` is, when the book is not its first volume (or nothing says that it is)."""
    name = without_kind_word(series_key(title))
    for link in links:
        first = link.position == 1 and link.position_end is None and not link.is_compilation
        if name and not first and name in {without_kind_word(key) for key in (link.match_key, *link.alias_keys)}:
            return link
    return None


class _SameTitle:
    """Who else has a title: the lookup's rule over every work of a catalog, as stored and as planned."""

    def __init__(self, works: Mapping[UUID, WorkRow], planned: Mapping[UUID, str]) -> None:
        self._keys = {
            work_id: [two_phase._title_keys(title) for title in dict.fromkeys((work.title, planned.get(work_id, "")))]
            for work_id, work in works.items()
        }
        self._people = {
            work_id: {two_phase._author_key(name) for name in work.contributors} for work_id, work in works.items()
        }
        self._by: dict[str, set[UUID]] = defaultdict(set)
        for work_id, people in self._people.items():
            for person in people:
                self._by[person].add(work_id)

    def others(self, work_id: UUID, title: str) -> tuple[UUID, ...]:
        """The other works of its contributors that have `title`, or would have it."""
        wanted = two_phase._title_keys(title)
        near = {other for person in self._people[work_id] for other in self._by[person]} - {work_id}
        return tuple(
            sorted(
                (o for o in near if any(k.title and two_phase._same_title(k, wanted) for k in self._keys[o])), key=str
            )
        )


def _wanted(
    catalog: Catalog, corrections: Mapping[UUID, Correction], plan: Plan
) -> tuple[list[Change], list[LeftAlone]]:
    """The change each title asks for, before anything speaks against it, and the titles that ask for none."""
    changes, left = [], []
    for work_id in sorted(catalog.works, key=str):
        title, links = catalog.works[work_id].title, catalog.links.get(work_id, ())
        if (line := corrections.get(work_id)) is not None:
            if line.title == title:
                plan.in_force.append(line)
            else:
                changes.append(Change(SET_TITLE, work_id, title, line.title, (), line.reason))
            continue
        bare = bare_title(title, links)
        if bare is not None:
            entries = label_links(title)
            said_by = tuple(_shown(link) for link in links if any(carries(link, entry) for entry in entries))
            why = f"the label says {'; '.join(_entry_text(entry) for entry in entries)}, and so do the links"
            changes.append(Change(DROP_LABEL, work_id, title, bare, said_by, why))
            continue
        if tidy(title) != title:
            changes.append(
                Change(TRIM, work_id, title, tidy(title), (), "a space too many, or a character that cannot be seen")
            )
        if (stays := why_label_stays(title, links)) is not None:
            detail = _label_detail(stays.reason, stays.entry, links)
            left.append(LeftAlone(work_id, title, stays.reason, detail, without_series_label(title)))
        elif "#" in title:
            left.append(LeftAlone(work_id, title, HASH_ONLY, "no series label"))
    return changes, left


def _spoken_against(change: Change, catalog: Catalog, same: _SameTitle) -> LeftAlone | None:
    """Why a wanted change must not be made, or None."""

    def leave(reason: str, detail: str, others: tuple[UUID, ...] = ()) -> LeftAlone:
        by_hand = change.kind == SET_TITLE
        return LeftAlone(change.work_id, change.old, reason, detail, change.new, others, by_hand)

    if not change.new:
        return leave(EMPTY, "the title is spaces only")
    if not catalog.works[change.work_id].contributors:
        return leave(NO_CONTRIBUTOR, "nobody is credited")
    if change.kind == SET_TITLE:
        link = _names_volume_one(change.new, catalog.links.get(change.work_id, ()))
        if link is not None:
            return leave(NOT_ITS_TITLE, f"it is linked to {_shown(link)}")
    if others := same.others(change.work_id, change.new):
        listed = "; ".join(f"{catalog.works[other].title!r} ({other})" for other in others)
        return leave(TITLE_TAKEN, f"also: {listed}", others)
    return None


def _lines(reader: CardReader, titles: Mapping[UUID, str]) -> list[tuple[UUID | None, str | None]]:
    """For each card of a reader, the book its line names and how it is worded, with these titles; None for none.
    The app's own two decisions (`pitches.titles_among`, `pitches.because_line`)."""
    reads = [(work_id, titles.get(work_id, title), rating) for work_id, title, rating in reader.reads]
    on_list = [(work_id, titles.get(work_id, title)) for work_id, title in reader.on_list]
    hits = pitches.titles_among(reader.named, reads, lambda: on_list)
    lines = []
    for named in reader.named:
        _title, kind = pitches.because_line(hits, named)
        lines.append((hits[two_phase._normalize(named)].work_id, kind) if kind else (None, None))
    return lines


def card_lines(readers: Iterable[CardReader], new_titles: Mapping[UUID, str]) -> tuple[CardLines, set[UUID]]:
    """The lines of all cards before and after `new_titles`.

    Returns:
        The counts, and the changed works a lost line hangs on: every changed book of the reader's that its title
        names before or afterwards. (Books its title names alike are judged together, rating and all.)
    """
    cards = before = after = lost = 0
    blamed: set[UUID] = set()
    for reader in readers:
        was, will_be = _lines(reader, {}), _lines(reader, new_titles)
        cards += len(was)
        before += sum(kind is not None for _work, kind in was)
        after += sum(kind is not None for _work, kind in will_be)
        for named, old, new in zip(reader.named, was, will_be, strict=True):
            if old == new or old == (None, None):
                continue
            lost += 1
            for work_id, title, *_ in (*reader.reads, *reader.on_list):
                if work_id in new_titles and any(
                    two_phase.title_match(either, named) is not None for either in (title, new_titles[work_id])
                ):
                    blamed.add(work_id)
    return CardLines(cards, before, after, lost), blamed


def plan_retitle(catalog: Catalog, corrections: Sequence[Correction] = ()) -> Plan:
    """Decide every change. Pure: the same catalog and corrections always give the same plan.

    Raises:
        PlanError: A correction names a work that does not exist.
    """
    plan = Plan(catalog, tuple(corrections))
    by_work = {line.work_id: line for line in corrections}
    if missing := sorted(str(work_id) for work_id in by_work.keys() - catalog.works.keys()):
        raise PlanError(f"the corrections file names works that do not exist: {', '.join(missing)}")
    wanted, left = _wanted(catalog, by_work, plan)
    same = _SameTitle(catalog.works, {change.work_id: change.new for change in wanted})
    changes = {}
    for change in wanted:
        if (why_not := _spoken_against(change, catalog, same)) is not None:
            # A title with a label that stays anyway is listed once, for what keeps its spaces.
            left = [item for item in left if item.work_id != change.work_id]
            left.append(why_not)
        else:
            changes[change.work_id] = change
    while True:
        plan.lines, blamed = card_lines(catalog.readers, {w: change.new for w, change in changes.items()})
        if not plan.lines.lost:
            break
        for work_id in sorted(blamed, key=str):
            change = changes.pop(work_id)
            detail = "a card names the book by its present title"
            by_hand = change.kind == SET_TITLE
            left.append(LeftAlone(work_id, change.old, LOSES_A_LINE, detail, change.new, by_hand=by_hand))
        if not blamed:  # pragma: no cover - a line changes only through a changed title of the reader's books
            raise PlanError("a card would lose its line and no change explains it; nothing was planned")
    plan.changes = sorted(changes.values(), key=lambda c: (c.old.casefold(), str(c.work_id)))
    plan.left_alone = sorted(left, key=lambda item: (item.title.casefold(), str(item.work_id)))
    return plan


# --- the corrections file ----------------------------------------------------------------------------------

_LINE = re.compile(r"title\s+(?P<work>\S+)\s+(?P<title>.+?)\s+#\s+(?P<reason>\S.*)")


def parse_corrections(content: str) -> tuple[Correction, ...]:
    """The corrections file: a line `title <work_id> <the new title>  # why` for each book. A "#" with a space on
    both sides begins the reason, so that a title may hold one ("C# in Depth"). Blank lines and lines that begin
    with "#" are left out.

    Raises:
        PlanError: A line that is not one of these, has no reason, or names a book a second time.
    """
    found: dict[UUID, Correction] = {}
    for number, raw in enumerate(content.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = _LINE.fullmatch(line)
        if parts is None:
            raise PlanError(f"line {number} is not 'title <work_id> <the new title>  # why': {line!r}")
        work_id, title = UUID(canonical(parts["work"], f"line {number}'s work")), tidy(parts["title"])
        if len(title) > MAX_TITLE_CHARS:
            raise PlanError(f"line {number}: the title is longer than {MAX_TITLE_CHARS} characters")
        if work_id in found:
            raise PlanError(f"line {number} names work {work_id} a second time")
        found[work_id] = Correction(work_id, title, parts["reason"].strip())
    return tuple(found.values())


# --- report ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply or an undo."""

    generated_at: str
    database: str
    corrections: tuple[Correction, ...]
    operations: tuple[Token, ...]


def _inputs_json(corrections: Iterable[Correction]) -> dict[str, Any]:
    return {"corrections": [line.to_json() for line in corrections]}


def summarize(plan: Plan) -> dict[str, Any]:
    """The counts a report states."""
    kinds = Counter(change.kind for change in plan.changes)
    reasons = Counter(item.reason for item in plan.left_alone)
    return {
        "works": len(plan.catalog.works),
        "operations": len(plan.changes),
        "by_kind": {kind: kinds.get(kind, 0) for kind in KINDS},
        "left_alone": {reason: reasons[reason] for reason in REASONS if reasons[reason]},
        "corrections": {
            "lines": len(plan.corrections),
            "already_in_force": len(plan.in_force),
            "not_planned": sum(item.by_hand for item in plan.left_alone),
        },
        "because_lines": {
            "cards_that_name_a_book": plan.lines.cards,
            "shown_before": plan.lines.before,
            "shown_after": plan.lines.after,
            "lost": plan.lines.lost,
        },
    }


def possible_duplicates(plan: Plan) -> list[list[dict[str, str]]]:
    """The groups of works one title would name, each once: for the owner, who may merge them."""
    groups = {frozenset((item.work_id, *item.others)) for item in plan.left_alone if item.others}
    works = plan.catalog.works
    return [
        [{"work_id": str(w), "title": works[w].title, "authors": "; ".join(works[w].authors)} for w in group]
        for group in sorted(sorted(group, key=str) for group in groups)
    ]


def serialize_report(plan: Plan, *, generated_at: str, database: str) -> str:
    """Render the report an operator reviews and ``--apply`` reads back."""
    works, operations = plan.catalog.works, plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "summary": summarize(plan),
        "kinds": KINDS,
        "reasons": REASONS,
        "changes": [
            {
                "kind": change.kind,
                "work_id": str(change.work_id),
                "old_title": change.old,
                "new_title": change.new,
                "authors": list(works[change.work_id].authors),
                "series_links_that_say_it": list(change.said_by),
                "why": change.why,
            }
            for change in plan.changes
        ],
        "left_alone": [
            {
                "work_id": str(item.work_id),
                "title": item.title,
                "authors": list(works[item.work_id].authors),
                "would_be": item.wanted,
                "reason": item.reason,
                "detail": item.detail,
                "by_hand": item.by_hand,
            }
            for item in plan.left_alone
        ],
        "possible_duplicates": possible_duplicates(plan),
        "corrections_already_in_force": [line.to_json() for line in plan.in_force],
        "inputs": _inputs_json(plan.corrections),
        "plan_sha256": merge_repair.plan_sha256(_inputs_json(plan.corrections), operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _with_spaces_seen(title: str) -> str:
    """A title for a person to read: the spaces that are to go are shown, and so is what cannot be seen."""
    shown = re.sub(r"^\s+|\s+$|(?<=\s)\s", lambda spaces: "␣" * len(spaces[0]), title)
    return re.sub(f"[{INVISIBLE}]", "¤", shown)


def _cell(value: str) -> str:
    return " ".join(value.replace("\\", "\\\\").replace("|", r"\|").split())


def _table(head: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    lines = [f"| {' | '.join(head)} |", f"|{'|'.join(['---'] * len(head))}|"]
    return lines + [f"| {' | '.join(_cell(value) for value in row)} |" for row in rows]


def reading_list(plan: Plan, *, generated_at: str, database: str) -> str:
    """The same changes for a person to read: one line a book, sorted by title."""
    works, summary = plan.catalog.works, summarize(plan)
    by_kind = ", ".join(f"{count} {kind}" for kind, count in summary["by_kind"].items())
    lines = [
        "# Stored titles without their series (GH #300)",
        "",
        f"Dry run of {generated_at} against `{database}`. Nothing was changed.",
        "",
        f"{len(plan.changes)} of {len(works)} titles change ({by_kind}); {len(plan.left_alone)} are left alone. "
        "A space at the end of a title, or one of two in a row, is shown as \u2423; a zero-width space or a "
        "byte-order mark as \u00a4.",
        "",
        "## Changes",
        "",
        *_table(
            ("Title now", "Title then", "Author", "Series the book is linked to", "Kind", "Work"),
            (
                (
                    _with_spaces_seen(change.old),
                    change.new,
                    "; ".join(works[change.work_id].authors),
                    "; ".join(change.said_by) or change.why,
                    change.kind,
                    str(change.work_id),
                )
                for change in plan.changes
            ),
        ),
        "",
        "## Left alone",
        "",
        *_table(
            ("Title", "Would be", "Author", "Why it stays", "Work"),
            (
                (
                    _with_spaces_seen(item.title),
                    item.wanted or "",
                    "; ".join(works[item.work_id].authors),
                    f"{REASONS[item.reason]} ({item.detail}){' ASKED FOR BY HAND.' if item.by_hand else ''}",
                    str(item.work_id),
                )
                for item in plan.left_alone
            ),
        ),
        "",
    ]
    return "\n".join(lines)


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: Not this tool's report, malformed, or its corrections and operations do not match their own
            hash or count (an edited report).
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a retitle report (expected tool {TOOL_NAME!r})")
    version = payload.get("format_version")
    if version != FORMAT_VERSION or isinstance(version, bool):
        raise ReportError(f"unsupported report format version {version!r}")
    for name, allowed in (
        ("generated_at", str),
        ("database", str),
        ("inputs", dict),
        ("operations", list),
        ("summary", dict),
    ):
        if not isinstance(payload.get(name), allowed):
            raise ReportError(f"the report has no valid '{name}'")
    corrections = []
    for item in payload["inputs"].get("corrections") or ():
        if not (isinstance(item, list) and len(item) == 3 and all(isinstance(value, str) for value in item)):
            raise ReportError(f"a correction is malformed: {item!r}")
        corrections.append(Correction(_uuid(item[0], "a correction's work"), item[1], item[2]))
    operations = []
    for index, token in enumerate(payload["operations"]):
        well_formed = isinstance(token, list) and len(token) == 6 and all(isinstance(value, str) for value in token)
        if not well_formed or token[0] not in KINDS:
            raise ReportError(f"operation {index} is malformed: {token!r}")
        _uuid(token[1], f"operation {index}'s work")
        operations.append(tuple(token))
    if len({token[1] for token in operations}) != len(operations):
        raise ReportError("a work is listed more than once")
    if payload["summary"].get("operations") != len(operations):
        raise ReportError(
            f"summary.operations is {payload['summary'].get('operations')!r} but the report lists {len(operations)}"
        )
    if payload.get("plan_sha256") != merge_repair.plan_sha256(_inputs_json(corrections), operations):
        raise ReportError(
            "the corrections and operations do not match the report's own hash: the report was edited after it was "
            "written. Run a new dry run and review that report."
        )
    return Report(payload["generated_at"], payload["database"], tuple(corrections), tuple(sorted(operations)))


def _uuid(value: str, what: str) -> UUID:
    try:
        return UUID(canonical(value, what))
    except PlanError as error:
        raise ReportError(str(error)) from error


# --- database ----------------------------------------------------------------------------------------------


def titles_select(work_ids: Collection[UUID] | None = None) -> Select:
    """(id, title) of the given works; of every work when None."""
    statement = select(Work.id, Work.title)
    return statement if work_ids is None else statement.where(Work.id.in_(list(work_ids)))


def credits_select() -> Select:
    """(work id, name, role) of every credit."""
    return select(WorkContributor.work_id, Author.name, WorkContributor.role).join(
        Author, Author.id == WorkContributor.author_id
    )


def cards_select() -> Select:
    """(reader, the title it names) of every pitch that gives a book as its reason."""
    return select(Suggestions.user_id, Suggestions.because_title).where(Suggestions.because_title.is_not(None))


def update_titles_statement(changes: Sequence[tuple[UUID, str, str]]):
    """Many titles in one statement: (work id, the title it must have, the title it gets). RETURNING says which
    works had it."""
    wanted = values(
        column("id", PG_UUID(as_uuid=True)), column("was", String), column("becomes", String), name="wanted"
    ).data(list(changes))
    return (
        update(Work)
        .where(Work.id == wanted.c.id, Work.title == wanted.c.was)
        .values(title=wanted.c.becomes)
        .returning(Work.id)
        .execution_options(synchronize_session=False)
    )


def load_readers(session: Session) -> list[CardReader]:
    """The rows every card's line depends on, for the count. They stay in this process."""
    named: dict[UUID, list[str]] = defaultdict(list)
    for user_id, title in session.execute(cards_select()):
        named[user_id].append(title)
    return [
        CardReader(
            titles,
            [tuple(row) for row in session.execute(pitches.reader_reads_select(user_id))],
            [tuple(row) for row in session.execute(pitches.reader_list_select(user_id))],
        )
        for user_id, titles in sorted(named.items(), key=lambda item: str(item[0]))
    ]


def load_catalog(session: Session) -> Catalog:
    """Read the rows a plan is made from."""
    credited: dict[UUID, list[tuple[str, str]]] = defaultdict(list)
    for work_id, name, role in session.execute(credits_select()):
        if (name or "").strip():
            credited[work_id].append((name, role))
    works = {
        work_id: WorkRow(
            title or "",
            tuple(sorted({name for name, role in credited[work_id] if role == series_service.AUTHOR_ROLE})),
            tuple(sorted({name for name, _role in credited[work_id]})),
        )
        for work_id, title in session.execute(titles_select())
    }
    return Catalog(works, read_links(session, works), load_readers(session))


def _require_schema(session: Session) -> None:
    if not series_service.tables_exist(session) or not series_service.ruling_columns_exist(session):
        raise RepairRefusedError(
            f"the series tables are not at migration {series_service.RULINGS_MIGRATION}; nothing was read or changed"
        )


def _write(session: Session, changes: Sequence[tuple[UUID, str, str]]) -> None:
    """Change the titles and read them back. The caller holds the tables and commits.

    Raises:
        RepairRefusedError: A work did not have the title the change names, or does not have the new one after it.
    """
    written = 0
    for start in range(0, len(changes), BULK_ROWS):
        batch = changes[start : start + BULK_ROWS]
        written += len(session.execute(update_titles_statement(batch)).all())
    if written != len(changes):
        raise RepairRefusedError(f"{written} titles were changed, not {len(changes)}; rolled back, nothing was changed")
    now = dict(session.execute(titles_select([work_id for work_id, _was, _new in changes])).all()) if changes else {}
    wrong = [str(work_id) for work_id, _was, new in changes if now.get(work_id) != new]
    if wrong:
        raise RepairRefusedError(f"works {', '.join(wrong)} do not read back as written; rolled back")


def _take_locks(session: Session) -> None:
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    session.execute(series_backfill.IDLE_TIMEOUT)
    for lock, namespace, whose in (
        (TOOL_LOCK, LOCK_NAMESPACE, "retitle"),
        (series_backfill.TOOL_LOCK, series_backfill.LOCK_NAMESPACE, "series links backfill"),
    ):
        if not session.execute(lock, {"namespace": namespace}).scalar():
            raise RepairRefusedError(f"another {whose} apply is running; nothing was changed")
    _require_schema(session)
    try:
        session.execute(LOCK_TABLES)
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error


def apply_report(session: Session, report: Report) -> Plan:
    """Change exactly the reviewed titles, or refuse. The caller commits on return.

    Returns:
        The plan that was carried out, its card lines counted again from the titles as written.

    Raises:
        RepairRefusedError: Another apply is running, a lock was not had in time, the plan made now is not the
            reviewed one (`DriftError`), or a card would lose its line. Nothing was changed.
    """
    _take_locks(session)
    try:
        plan = plan_retitle(load_catalog(session), report.corrections)
    except PlanError as error:
        raise RepairRefusedError(f"the database has drifted from the report; nothing was changed: {error}") from error
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    _write(session, [(change.work_id, change.old, change.new) for change in plan.changes])
    shown = card_lines(load_readers(session), {})[0].before
    if shown < plan.lines.before:
        raise RepairRefusedError(
            f"the cards show {shown} 'Because you loved' lines after the change and {plan.lines.before} before it; "
            "rolled back, nothing was changed"
        )
    plan.lines = CardLines(plan.lines.cards, plan.lines.before, shown, 0)
    return plan


@dataclass(frozen=True)
class Undone:
    """What an undo did.

    Attributes:
        given_back: The works that have their old title back.
        had_it: The works that had it already.
        left: (work id, title) of those changed again since (None: the work is gone). Left as they are.
        taken: (work id, old title, the other works) where another work of its contributors has the old title by now,
            or gets it in this undo. Left as they are: given back, the two would be one book to the lookup.
    """

    given_back: tuple[UUID, ...]
    had_it: tuple[UUID, ...]
    left: tuple[tuple[UUID, str | None], ...]
    taken: tuple[tuple[UUID, str, tuple[UUID, ...]], ...] = ()


def undo_report(session: Session, report: Report) -> Undone:
    """Give the titles of an applied report back where they are still the ones it wrote, and no other work of the
    book's contributors has the old title (`Undone.taken`). The caller commits.

    A book renamed by hand is no longer found under its old name, so a request for that name can have stored it a
    second time since: given back, the two would be one book to every reader of a title.

    Raises:
        RepairRefusedError: Another apply is running, or a lock was not had in time. Nothing was changed.
    """
    _take_locks(session)
    planned = {UUID(token[1]): (token[2], token[3]) for token in report.operations}
    now = dict(session.execute(titles_select(planned)).all()) if planned else {}
    back = [work_id for work_id, (_old, new) in planned.items() if now.get(work_id) == new]
    had_it = [work_id for work_id, (old, _new) in planned.items() if now.get(work_id) == old]
    left = [(work_id, now.get(work_id)) for work_id in planned if work_id not in {*back, *had_it}]
    taken = []
    if back:
        catalog = load_catalog(session)
        same = _SameTitle(catalog.works, {work_id: planned[work_id][0] for work_id in back})
        for work_id in back:
            if others := same.others(work_id, planned[work_id][0]):
                taken.append((work_id, planned[work_id][0], others))
        back = [work_id for work_id in back if work_id not in {item[0] for item in taken}]
    _write(session, [(work_id, planned[work_id][1], planned[work_id][0]) for work_id in back])
    return Undone(tuple(back), tuple(had_it), tuple(left), tuple(taken))


# --- CLI ---------------------------------------------------------------------------------------------------


def format_summary(plan: Plan, database: str) -> str:
    """The dry run's printed summary, with every change a line."""
    summary = summarize(plan)
    lines = [
        "Stored titles without their series (GH #300) - dry run (nothing was changed)",
        f"Database: {database}",
        f"Changes: {summary['operations']} of {summary['works']} titles",
        *(f"  {kind}: {count}" for kind, count in summary["by_kind"].items()),
        *(f"  [{change.kind}] {change.old!r} -> {change.new!r}" for change in plan.changes),
        f"Left alone: {len(plan.left_alone)}",
        *(f"  {reason}: {count}" for reason, count in summary["left_alone"].items()),
        *(f"  [{item.reason}] {item.title!r}: {item.detail}" for item in plan.left_alone),
        f"Works one title would name (perhaps one book twice): {len(possible_duplicates(plan))}",
        f"'Because you loved ...' lines: {lines_text(plan.lines)}",
    ]
    given = summary["corrections"]
    if given["lines"]:
        lines.append(
            f"Corrections file: {given['lines']} lines, {given['already_in_force']} already in force, "
            f"{given['not_planned']} NOT planned (see 'left alone')"
        )
    return "\n".join(lines)


def lines_text(lines: CardLines) -> str:
    return f"{lines.before} shown before, {lines.after} after, {lines.lost} lost ({lines.cards} cards name a book)"


def _reading_list_location(where: str) -> str:
    return re.sub(r"\.json$", "", where) + ".md"


def _refuse_taken(where: str) -> None:
    target = report_store.parse_location(where)
    if isinstance(target, Path) and target.exists():
        raise RepairRefusedError(f"{target} already exists; choose a new report name (reports are never overwritten)")


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    corrections = parse_corrections(read_text(args.corrections, "corrections file")) if args.corrections else ()
    where = location(args.report)
    readable = _reading_list_location(where)
    _refuse_taken(where)
    _refuse_taken(readable)
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        _require_schema(session)
        catalog = load_catalog(session)
        session.rollback()
    plan = plan_retitle(catalog, corrections)
    said = {"generated_at": datetime.now(UTC).isoformat(), "database": database_label(db_manager.engine)}
    data = serialize_report(plan, **said).encode("utf-8")
    try:
        report_store.create(where, data)
        report_store.create(readable, reading_list(plan, **said).encode("utf-8"))
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, said["database"]))
    print(f"Report written to: {where}")
    print(f"The same as a table to read: {readable}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --expect-report-sha256 <that SHA-256>"
    )


def _reviewed_report(db_manager: DatabaseManager, args: argparse.Namespace) -> Report:
    """The approved report, checked against its pin and the database it was made for."""
    if not args.expect_report_sha256:
        raise RepairRefusedError("--apply and --undo need --expect-report-sha256 <the approved report's SHA-256>")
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
    print(f"Report of {report.generated_at} against {report.database}, {len(report.operations)} changes")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was changed. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: using a report generated against {report.database} (--accept-report-database).")
    return report


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    report = _reviewed_report(db_manager, args)
    with db_manager.get_session() as session:
        plan = apply_report(session, report)
    print("APPLIED, and read back as written:")
    for kind, count in summarize(plan)["by_kind"].items():
        print(f"  {kind}: {count}")
    print(f"'Because you loved ...' lines: {lines_text(plan.lines)}")


def _undo(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    report = _reviewed_report(db_manager, args)
    with db_manager.get_session() as session:
        undone = undo_report(session, report)
    print(f"UNDONE: {len(undone.given_back)} titles are the old ones again; {len(undone.had_it)} were already.")
    for work_id, title in undone.left:
        print(f"  left as it is, changed since: {work_id} {title!r}" if title is not None else f"  gone: {work_id}")
    if undone.taken:
        print(f"NOT GIVEN BACK: {len(undone.taken)} old titles that another work of the same author has by now:")
    for work_id, title, others in undone.taken:
        print(f"  {work_id} keeps its title; {title!r} is also the title of {', '.join(map(str, others))}")


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #300: store titles without the series label that the books' series links carry. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Change exactly the titles in --report.")
    mode.add_argument("--undo", action="store_true", help="Give the titles of an applied --report back.")
    parser.add_argument(
        "--report",
        required=True,
        help="A local path or gs://bucket/object. Dry run: the report to create (never overwritten); a table to "
        "read is written beside it, with .md for .json. Apply and undo: the reviewed report.",
    )
    parser.add_argument(
        "--corrections",
        help="Dry run: a file (local or gs://) of lines 'title <work_id> <the new title>  # why'.",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help="Apply and undo (required): refuse unless the report's bytes have this SHA-256 (the dry run prints it).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply and undo: the report's 'database' value, when that is this database reached another way.",
    )
    return parser


def _check_arguments(args: argparse.Namespace) -> None:
    if args.apply or args.undo:
        if args.corrections:
            raise RepairRefusedError("--corrections is a dry-run input; an apply uses what is recorded in the report")
    elif args.expect_report_sha256 or args.accept_report_database:
        raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply and --undo")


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
        _check_arguments(args)
        if args.apply:
            _apply(db_manager, args)
        elif args.undo:
            _undo(db_manager, args)
        else:
            _dry_run(db_manager, args)
    except RepairRefusedError as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        # A deadlock abort or a lock timeout: the session rolled the whole transaction back before this point.
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 0
