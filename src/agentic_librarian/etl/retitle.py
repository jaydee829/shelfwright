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

A FOURTH OPERATION, `also_titled` (GH #373, ADR-136): the book keeps its title and is found under another one as
well, from a line of the same file. Nothing but a row of `work_alternative_titles` is written; the catalog lookup
then compares that title exactly like the stored one (`enrichment/alternative_titles.py`). One line a title:

      also <work_id> <the other title>  # why

It is refused, and listed with the reason, when another work of one of the book's contributors already answers to
the title (stored or alternative, or would by this plan); when it carries a set, box or part word
(`record_guard.is_derivative`), a series label, numbers the stored title has not, or letters of another script;
when the lookup finds the book under it already; and when it names a series the book is a later volume of. A title
that is the name of one of the book's series is planned and flagged for the owner ("Mistborn" is both). The
apply takes the creation locks a request under each title would take (`two_phase._creation_lock_keys`, for every
credited name) before it plans again, so that it and a book being added under that title wait for each other.

NEVER CHANGED, and listed with the reason (`left_alone`; `REASONS` says what each means):

* a title that another work of one of the book's contributors already has, or would have by this plan, by the
  rule the lookup takes two titles for one book (`two_phase._same_title`). Such a pair may be one book twice;
* a title that would name another book of the series ("Saga" for volume 2 of Saga), or be empty;
* a title whose change would take a "Because you loved X" line from a card, or point it at another book.
  `suggestions.because_title` keeps the title a card named, and is matched to the reader's books by title. The
  dry run and the apply count the lines before and after, over all readers and as numbers only.

`import_rows.raw_title`, the reader's own upload, is not read and not changed. Nothing but `works.title` and, for
"also" lines, rows of `work_alternative_titles` is written.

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
apply wrote; a title that was changed again since is left and listed. It removes exactly the alternative titles that
report added (by its SHA-256); one added since by another report is left and listed.

SCHEMA. Every statement names its columns. The title operations need the series tables at their rulings migration;
they also run before migration b4c5d6e7f8a9 (the table of alternative titles), as they did, and only "also" lines
need it and refuse without it (rule 11; test/integration/test_alternative_titles_db.py runs both on that schema).

Residuals:
- A deep pass that is running on a book while its title is changed by hand (`set_title`) comes back with the old title,
  which is then no title of the book, and stores the book a second time. (For the other two kinds persist finds the
  work by the lookup's rule.) The runbook applies while no enrichment runs.
- Two works of the same author that no reader of titles can tell apart are left alone, also when their series links
  could tell them apart: too many rules go by title and author.
- A card that is written between the dry run and the apply can hold back a change, and the apply then refuses.
- Books attached to a work through a wrong alternative title (reads, To Read entries, cards) are not moved back by
  the undo; the lookup's `alternative_title_match` log lines say which requests matched through it.
- A report lists every planned change of every kind: a dry run for "also" lines also shows the labels and spaces
  that could go, and an apply makes them all, as reviewed.
"""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import Any, NamedTuple
from uuid import UUID

from sqlalchemy import Select, String, column, select, text, update, values
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.core.titles import INVISIBLE
from agentic_librarian.db.models import Author, Suggestions, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import alternative_titles, two_phase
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
from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, fold_title, without_series_label
from agentic_librarian.scouts.record_guard import is_derivative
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

DROP_LABEL, TRIM, SET_TITLE, ALSO_TITLED = "drop_label", "trim", "set_title", "also_titled"
KINDS = {
    DROP_LABEL: "The title loses its series label: the book is linked to every series the label names, at that number.",
    TRIM: "Only spaces go: at either end, or one of two in a row; and a zero-width space or a byte-order mark.",
    SET_TITLE: "A title by hand, from the corrections file.",
    ALSO_TITLED: "The book keeps its title and is found under this one as well, from an 'also' line (GH #373).",
}
# The kinds that change `works.title`: at most one a work.
TITLE_KINDS = frozenset({DROP_LABEL, TRIM, SET_TITLE})

# Why a title is left alone, besides the display's own reasons for a label that stays.
TITLE_TAKEN = "title_taken"
NOT_ITS_TITLE = "names_another_book"
EMPTY = "would_be_empty"
LOSES_A_LINE = "a_card_would_lose_its_line"
NO_CONTRIBUTOR = "no_contributor"
HASH_ONLY = "hash_but_no_label"
# Why an "also" line is not planned (GH #373), besides TITLE_TAKEN, NOT_ITS_TITLE, NO_CONTRIBUTOR and EMPTY.
DERIVATIVE = "a_set_box_or_part"
SERIES_LABEL = "carries_a_series_label"
NUMBERS = "other_numbers"
SCRIPT = "another_script"
ALREADY_FOUND = "already_found_under_it"
PART_OF_ANOTHER = "part_of_another_title"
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
    DERIVATIVE: "The other title has a word of a set, a box, a part or an adaptation that the book's title has not.",
    SERIES_LABEL: "The other title carries a series label: the lookup reads a label against the book's links itself.",
    NUMBERS: "The other title has numbers the book's title has not, or lacks some it has.",
    SCRIPT: "The other title has letters of a script the book's title has not.",
    ALREADY_FOUND: "The lookup finds the book under that title already: nothing to add.",
    PART_OF_ANOTHER: "The other title is a part of another work's title, by one of its contributors, or that work's "
    "title is a part of it: requests for that work would find this one.",
}

# Advisory-lock class of this tool's apply (301 and 302 are the links backfill's and the order report's).
LOCK_NAMESPACE = 303
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('retitle-works-apply'))")
# Every writer of what the plan reads waits until this commits; readers do not. In the order the write path
# takes them (etl/persist.py), so that a book being added and this wait for each other and do not deadlock.
LOCK_TABLES = text("LOCK TABLE authors, works, work_contributors, series, work_series IN SHARE ROW EXCLUSIVE MODE")
# The same once the table of alternative titles exists (GH #373). Last: no writer of a book holds it (only this tool
# writes it), so the order the write path takes the others in is kept.
LOCK_TABLES_WITH_ALTERNATIVES = text(
    "LOCK TABLE authors, works, work_contributors, series, work_series, work_alternative_titles "
    "IN SHARE ROW EXCLUSIVE MODE"
)
# A creation lock of the fast pass (`two_phase.enrich_fast`), the same statement and key.
CREATION_LOCK = text("SELECT pg_advisory_xact_lock(hashtext(:k))")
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
        alternatives: Work id to the alternative titles it holds (GH #373).
        alternatives_readable: Whether the table of alternative titles exists; "also" lines need it.
    """

    works: Mapping[UUID, WorkRow]
    links: Mapping[UUID, Sequence[LinkRow]] = field(default_factory=dict)
    readers: Sequence[CardReader] = ()
    alternatives: Mapping[UUID, Sequence[str]] = field(default_factory=dict)
    alternatives_readable: bool = True


class Correction(NamedTuple):
    """One line of the corrections file."""

    work_id: UUID
    title: str
    reason: str

    def to_json(self) -> list[str]:
        return [str(self.work_id), self.title, self.reason]


class AlsoTitle(NamedTuple):
    """One "also" line of the corrections file (GH #373): the book is to be found under `title` as well."""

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
        flags: For ALSO_TITLED, what the owner should look at before approving ("also the name of its series ...").

    For ALSO_TITLED, `old` is the title the book keeps and `new` the one it is found under as well.
    """

    kind: str
    work_id: UUID
    old: str
    new: str
    said_by: tuple[str, ...]
    why: str
    flags: tuple[str, ...] = ()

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
    in_force: list[Correction | AlsoTitle] = field(default_factory=list)
    lines: CardLines = CardLines()
    also: tuple[AlsoTitle, ...] = ()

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
    """Who else has a title: the lookup's rule over every work of a catalog, as stored and as planned, and over their
    alternative titles, held and planned (GH #373: an alternative title counts as a title everywhere)."""

    def __init__(
        self,
        works: Mapping[UUID, WorkRow],
        planned: Mapping[UUID, str],
        alternatives: Mapping[UUID, Iterable[str]] = MappingProxyType({}),
    ) -> None:
        self._titles = {
            work_id: [
                title
                for title in dict.fromkeys((work.title, planned.get(work_id, ""), *alternatives.get(work_id, ())))
                if title
            ]
            for work_id, work in works.items()
        }
        self._keys = {
            work_id: [two_phase._title_keys(title) for title in titles] for work_id, titles in self._titles.items()
        }
        self._people = {
            work_id: {two_phase._author_key(name) for name in work.contributors} for work_id, work in works.items()
        }
        self._by: dict[str, set[UUID]] = defaultdict(set)
        for work_id, people in self._people.items():
            for person in people:
                self._by[person].add(work_id)

    def near(self, work_id: UUID) -> set[UUID]:
        """The other works of its contributors."""
        return {other for person in self._people[work_id] for other in self._by[person]} - {work_id}

    def others(self, work_id: UUID, title: str) -> tuple[UUID, ...]:
        """The other works of its contributors that have `title`, or would have it."""
        wanted = two_phase._title_keys(title)
        return tuple(
            sorted(
                (
                    o
                    for o in self.near(work_id)
                    if any(k.title and two_phase._same_title(k, wanted) for k in self._keys[o])
                ),
                key=str,
            )
        )

    def overlapping(self, work_id: UUID, title: str) -> tuple[UUID, ...]:
        """The other works of its contributors whose title, stored, planned or alternative, has `title` as one of its
        parts (`_parts`), or is in full one of the parts of `title`: "The Well of Ascension" and "Mistborn: The Well of
        Ascension". The lookup never cuts a subtitle, so `others` does not see them (PR #402 review)."""
        wholes, pieces = _wholes(title), _pieces(title)
        return tuple(
            sorted(
                (
                    o
                    for o in self.near(work_id)
                    if any(wholes & _parts(t) or pieces & _wholes(t) for t in self._titles[o])
                ),
                key=str,
            )
        )


# What separates a title from its subtitle: a colon, or a dash with spaces around it.
_SEPARATOR = re.compile(r"\s*:\s*|\s+[-\u2013\u2014]\s+")


def _wholes(title: str) -> set[str]:
    """Every form the lookup compares a title on (`two_phase._TitleKeys.forms`): in full, folded, and without its series
    label and its kind-of-book label, so that "The Well of Ascension: A Novel" is "The Well of Ascension" here as there."""
    return set(two_phase._title_keys(title).forms())


def _pieces(title: str) -> set[str]:
    """The parts of a title between colons and spaced dashes, folded; none when it has only one."""
    found: set[str] = set()
    for t in {title, without_series_label(title) or title}:
        segments = [segment for segment in _SEPARATOR.split(t) if segment.strip()]
        if len(segments) > 1:
            # A kind-of-book label ("A Novel") names no book.
            kept = [
                segment for segment in segments if " ".join(segment.casefold().split()) not in two_phase._KIND_LABELS
            ]
            found |= {fold_title(segment) for segment in kept if fold_title(segment)}
    return found


def _parts(title: str) -> set[str]:
    """Every form another title may not take: the title in full and without its series label, and each of their
    parts."""
    return _wholes(title) | _pieces(title)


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


# A part of a book, not the book: "Part One", "(1 of 3)". `record_guard.is_derivative` has the set, box and
# adaptation words; a part is told here (the numbers rule catches most parts as well).
_PART = re.compile(
    r"\bpart\s+(?:\d+|[ivx]+|one|two|three|four|five|six|seven|eight|nine|ten)\b|\b\d+\s+of\s+\d+\b", re.IGNORECASE
)


# Words of a set of books that `record_guard.is_derivative` does not hold. Kept here, not added to that check: the
# lookup's kind-label rule and the scouts' record check read it, and those must not change for books already stored.
# "saga" too: a title that adds it where the book's own has none names the series ("The Mistborn Saga").
_SET_WORDS = re.compile(
    r"\b(?:trilogy|duology|quartet|complete|collection|collected|omnibus|anthology|saga|box(?:ed)?\s+set)\b",
    re.IGNORECASE,
)


def _set_words(title: str) -> set[str]:
    return {" ".join(found.casefold().split()) for found in _SET_WORDS.findall(title)}


def _numbers(title: str) -> frozenset[str]:
    return frozenset(re.findall(r"\d+", unicodedata.normalize("NFKC", title)))


_NUMBER_WORDS = {
    word: number
    for number, words in enumerate(
        (
            ("one", "first"), ("two", "second"), ("three", "third"), ("four", "fourth"), ("five", "fifth"),
            ("six", "sixth"), ("seven", "seventh"), ("eight", "eighth"), ("nine", "ninth"), ("ten", "tenth"),
            ("eleven", "eleventh"), ("twelve", "twelfth"),
        ),
        start=1,
    )
    for word in words
}  # fmt: skip
# A volume said in words or in roman numerals: "Volume One", "Book II", "Book One of Mistborn".
_VOLUME_IN_WORDS = re.compile(
    r"\b(?:volume|vol\.|book)\s+(?P<n>[ivxlc]+|" + "|".join(_NUMBER_WORDS) + r")\b(?P<of>\s+of\b)?", re.IGNORECASE
)
# A roman numeral standing alone, in capitals and of two letters or more ("Mistborn II"): a lone "I" is a word.
_ROMAN_ALONE = re.compile(r"\b[IVXLC]{2,}\b")
_ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}


def _roman(text: str) -> int | None:
    """The value of a well-formed roman numeral up to 100, or None."""
    total, previous = 0, 0
    for letter in reversed(text.casefold()):
        value = _ROMAN.get(letter)
        if value is None:
            return None
        total, previous = (total - value, previous) if value < previous else (total + value, value)
    return total if 0 < total <= 100 and _as_roman(total) == text.casefold() else None


def _as_roman(number: int) -> str:
    out = ""
    for value, letters in (
        (100, "c"),
        (90, "xc"),
        (50, "l"),
        (40, "xl"),
        (10, "x"),
        (9, "ix"),
        (5, "v"),
        (4, "iv"),
        (1, "i"),
    ):
        while number >= value:
            out, number = out + letters, number - value
    return out


def _volumes(title: str) -> dict[int, bool]:
    """The volume numbers a title says in words or roman numerals, each with whether it is said as a place in a
    series ("Book One of ...")."""
    found: dict[int, bool] = {}
    for match in _VOLUME_IN_WORDS.finditer(title):
        token = match["n"].casefold()
        number = _NUMBER_WORDS.get(token) or _roman(token)
        if number:
            found[number] = found.get(number, False) or bool(match["of"])
    for match in _ROMAN_ALONE.finditer(title):
        if (number := _roman(match.group())) and number not in found:
            found[number] = False
    return found


def _volume_verdict(
    line: AlsoTitle, catalog: Catalog, same: _SameTitle
) -> tuple[str, str, tuple[UUID, ...]] | tuple[str, str] | None:
    """What a volume in words or roman numerals says (PR #402 review): ("refuse", why, others), ("flag", what), or
    None when the line says none the stored title does not.

    A volume the stored title does not say is the book's own only where its links put it at that place; with no
    place stored, only when no other work of its contributors is linked at that place and the line writes it as a
    place in a series ("Book One of Mistborn"), and then the owner reads a flag. Anything else is another volume.
    """
    work, links = catalog.works[line.work_id], catalog.links.get(line.work_id, ())
    said, own = _volumes(line.title), _volumes(work.title)
    if missing := sorted(set(own) - set(said)):
        return ("refuse", f"the book's title says volume {missing[0]} and this one does not", ())
    places = {link.position: link for link in links if link.position is not None and link.position_end is None}
    flags = []
    for number, as_place in sorted((n, of) for n, of in said.items() if n not in own):
        if places:
            if number not in places:
                where = "; ".join(_shown(link) for link in places.values())
                return ("refuse", f"it says volume {number}; the book is linked as {where}", ())
            flags.append(f"says volume {number}: linked as {_shown(places[number])}")
            continue
        others = tuple(
            sorted(
                (
                    other
                    for other in same.near(line.work_id)
                    if any(
                        link.position == number and link.position_end is None for link in catalog.links.get(other, ())
                    )
                ),
                key=str,
            )
        )
        if others:
            listed = "; ".join(f"{catalog.works[o].title!r} ({o})" for o in others)
            return ("refuse", f"it says volume {number}, and another work is linked as that volume: {listed}", others)
        if not as_place:
            return ("refuse", f"it says volume {number}, and nothing stored says the book is that volume", ())
        flags.append(f"says volume {number} of a series: nothing stored says which volume the book is")
    return ("flag", "; ".join(flags)) if flags else None


def _scripts(title: str) -> frozenset[str]:
    """The scripts of a title's letters, by the first word of their Unicode names ("LATIN", "GREEK", "KATAKANA")."""
    return frozenset(unicodedata.name(ch, "UNKNOWN").split(" ")[0] for ch in title if ch.isalpha())


def _series_named(title: str, links: Sequence[LinkRow]) -> list[str]:
    """The book's series whose own name `title` is."""
    name = without_kind_word(series_key(title))
    return [
        link.name
        for link in links
        if name and name in {without_kind_word(key) for key in (link.match_key, *link.alias_keys)}
    ]


def _also_refused(line: AlsoTitle, catalog: Catalog, held: Sequence[str], same: _SameTitle) -> LeftAlone | str | None:
    """Why an "also" line must not be planned: the structural refusals of ADR-136, in this order. A string is not a
    refusal: what the owner should look at (a volume the links do not say); None is nothing at all."""
    work, links = catalog.works[line.work_id], catalog.links.get(line.work_id, ())

    def leave(reason: str, detail: str, others: tuple[UUID, ...] = ()) -> LeftAlone:
        return LeftAlone(line.work_id, work.title, reason, detail, line.title, others, by_hand=True)

    if not line.title:
        return leave(EMPTY, "the title is spaces only")
    if not work.contributors:
        return leave(NO_CONTRIBUTOR, "nobody is credited")
    if without_series_label(line.title) is not None:
        return leave(SERIES_LABEL, "a label is read from a request against the links, never stored as a title")
    part = _PART.search(line.title)
    set_words = _set_words(line.title) - _set_words(work.title)
    if is_derivative(line.title, work.title) or (part and not _PART.search(work.title)) or set_words:
        return leave(DERIVATIVE, f"{line.title!r} is not the book {work.title!r}")
    if _numbers(line.title) != _numbers(work.title):
        return leave(NUMBERS, f"{sorted(_numbers(line.title))} against {sorted(_numbers(work.title))}")
    verdict = _volume_verdict(line, catalog, same)
    if verdict is not None and verdict[0] == "refuse":
        return leave(NUMBERS, verdict[1], verdict[2])
    if extra := _scripts(line.title) - (_scripts(work.title) or {"LATIN"}):
        return leave(SCRIPT, f"letters of {', '.join(sorted(extra)).lower()}")
    wanted = two_phase._title_keys(line.title)
    if any(two_phase._same_title(two_phase._title_keys(title), wanted) for title in (work.title, *held)):
        return leave(ALREADY_FOUND, "its title, or an alternative title it holds, is that title by the lookup's rule")
    if (link := _names_volume_one(line.title, links)) is not None:
        return leave(NOT_ITS_TITLE, f"it is linked to {_shown(link)}")
    if others := same.others(line.work_id, line.title):
        listed = "; ".join(f"{catalog.works[other].title!r} ({other})" for other in others)
        return leave(TITLE_TAKEN, f"also: {listed}", others)
    if others := same.overlapping(line.work_id, line.title):
        listed = "; ".join(f"{catalog.works[other].title!r} ({other})" for other in others)
        return leave(PART_OF_ANOTHER, f"in part: {listed}", others)
    return verdict[1] if verdict is not None else None


def _plan_also(catalog: Catalog, also: Sequence[AlsoTitle], same: _SameTitle, plan: Plan) -> list[Change | LeftAlone]:
    """The alternative titles to add, and the lines refused. A title the work holds already is in force."""
    planned: list[Change | LeftAlone] = []
    for line in also:
        held = tuple(catalog.alternatives.get(line.work_id, ()))
        if alternative_titles.title_key(line.title) in {alternative_titles.title_key(title) for title in held}:
            plan.in_force.append(line)
            continue
        why_not = _also_refused(line, catalog, held, same)
        if isinstance(why_not, LeftAlone):
            planned.append(why_not)
            continue
        work, links = catalog.works[line.work_id], catalog.links.get(line.work_id, ())
        flags = tuple(f"also the name of its series {name}" for name in _series_named(line.title, links))
        flags += (why_not,) if why_not else ()
        planned.append(Change(ALSO_TITLED, line.work_id, work.title, line.title, (), line.reason, flags))
    return planned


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


def plan_retitle(catalog: Catalog, corrections: Sequence[Correction] = (), also: Sequence[AlsoTitle] = ()) -> Plan:
    """Decide every change. Pure: the same catalog, corrections and "also" lines always give the same plan.

    Raises:
        PlanError: A line names a work that does not exist, a work has both a title line and an "also" line, or
            there are "also" lines and the table of alternative titles does not exist.
    """
    plan = Plan(catalog, tuple(corrections), also=tuple(also))
    by_work = {line.work_id: line for line in corrections}
    named = by_work.keys() | {line.work_id for line in also}
    if missing := sorted(str(work_id) for work_id in named - catalog.works.keys()):
        raise PlanError(f"the corrections file names works that do not exist: {', '.join(missing)}")
    if both := sorted(str(work_id) for work_id in by_work.keys() & {line.work_id for line in also}):
        raise PlanError(
            f"works {', '.join(both)} have a title line and an 'also' line: rename a book and add a title to it in "
            "two reports"
        )
    if also and not catalog.alternatives_readable:
        raise PlanError(
            f"the table of alternative titles does not exist (migration {alternative_titles.MIGRATION} is not "
            "applied): 'also' lines cannot be planned"
        )
    wanted, left = _wanted(catalog, by_work, plan)
    alternatives: dict[UUID, list[str]] = defaultdict(list)
    for work_id, titles in catalog.alternatives.items():
        alternatives[work_id].extend(titles)
    for line in also:
        alternatives[line.work_id].append(line.title)
    same = _SameTitle(catalog.works, {change.work_id: change.new for change in wanted}, alternatives)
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
    added = []
    for item in _plan_also(catalog, also, same, plan):
        (added if isinstance(item, Change) else left).append(item)
    plan.changes = sorted(
        [*changes.values(), *added], key=lambda c: (c.old.casefold(), str(c.work_id), c.kind, c.new.casefold())
    )
    plan.left_alone = sorted(
        left, key=lambda item: (item.title.casefold(), str(item.work_id), (item.wanted or "").casefold())
    )
    return plan


# --- the corrections file ----------------------------------------------------------------------------------

_LINE = re.compile(r"(?P<kind>title|also)\s+(?P<work>\S+)\s+(?P<title>.+?)\s+#\s+(?P<reason>\S.*)")


class Lines(NamedTuple):
    """The corrections file, read: its title lines and its "also" lines."""

    corrections: tuple[Correction, ...]
    also: tuple[AlsoTitle, ...]


def parse_lines(content: str) -> Lines:
    """The corrections file: a line `title <work_id> <the new title>  # why` for each book to rename, and a line
    `also <work_id> <the other title>  # why` for each title a book is to be found under as well (GH #373). A "#"
    with a space on both sides begins the reason, so that a title may hold one ("C# in Depth"). Blank lines and
    lines that begin with "#" are left out.

    Raises:
        PlanError: A line that is not one of these or has no reason, a title line that names a book a second time,
            or an "also" line that gives a book the same title (by the lookup's fold) a second time.
    """
    found: dict[UUID, Correction] = {}
    also: dict[tuple[UUID, str], AlsoTitle] = {}
    for number, raw in enumerate(content.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = _LINE.fullmatch(line)
        if parts is None:
            raise PlanError(
                f"line {number} is not 'title <work_id> <the new title>  # why' nor 'also <work_id> <the other "
                f"title>  # why': {line!r}"
            )
        work_id, title = UUID(canonical(parts["work"], f"line {number}'s work")), tidy(parts["title"])
        if len(title) > MAX_TITLE_CHARS:
            raise PlanError(f"line {number}: the title is longer than {MAX_TITLE_CHARS} characters")
        reason = parts["reason"].strip()
        if parts["kind"] == "also":
            key = (work_id, alternative_titles.title_key(title))
            if key in also:
                raise PlanError(f"line {number} lists the title {title!r} for work {work_id} a second time")
            also[key] = AlsoTitle(work_id, title, reason)
            continue
        if work_id in found:
            raise PlanError(f"line {number} names work {work_id} a second time")
        found[work_id] = Correction(work_id, title, reason)
    return Lines(tuple(found.values()), tuple(also.values()))


def parse_corrections(content: str) -> tuple[Correction, ...]:
    """The title lines of the corrections file (`parse_lines`).

    Raises:
        PlanError: As `parse_lines`, and when the file has an "also" line, which this reader would drop.
    """
    lines = parse_lines(content)
    if lines.also:
        raise PlanError("the file has 'also' lines; read it with parse_lines")
    return lines.corrections


# --- report ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply or an undo."""

    generated_at: str
    database: str
    corrections: tuple[Correction, ...]
    operations: tuple[Token, ...]
    also: tuple[AlsoTitle, ...] = ()
    # The reviewed bytes' SHA-256 and where they are (`_reviewed_report`): what an applied alternative title records.
    sha256: str = ""
    location: str = ""


def _inputs_json(corrections: Iterable[Correction], also: Iterable[AlsoTitle] = ()) -> dict[str, Any]:
    # "also" only when there are such lines: the hash covers the inputs, and no report written before #373 has the
    # key, so their pins, and with them their undos, stay valid.
    inputs: dict[str, Any] = {"corrections": [line.to_json() for line in corrections]}
    if also := [line.to_json() for line in also]:
        inputs["also"] = also
    return inputs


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
            "lines": len(plan.corrections) + len(plan.also),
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
                **({"flags": list(change.flags)} if change.kind == ALSO_TITLED else {}),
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
        "inputs": _inputs_json(plan.corrections, plan.also),
        "plan_sha256": merge_repair.plan_sha256(_inputs_json(plan.corrections, plan.also), operations),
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
    renamed = [change for change in plan.changes if change.kind != ALSO_TITLED]
    added = [change for change in plan.changes if change.kind == ALSO_TITLED]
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
                for change in renamed
            ),
        ),
        "",
        *_also_section(added, works),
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


def _also_section(added: Sequence[Change], works: Mapping[UUID, WorkRow]) -> list[str]:
    """The alternative titles a report adds, for the owner to read one by one (GH #373)."""
    if not added:
        return []
    return [
        "## Also found under",
        "",
        "Each book keeps the title it shows and is found under the other one as well. Read every line: a wrong one "
        "attaches readers' books to the wrong work, and no tool moves them back.",
        "",
        *_table(
            ("Title it keeps", "Also found under", "Author", "Why", "Look at", "Work"),
            (
                (
                    change.old,
                    change.new,
                    "; ".join(works[change.work_id].authors),
                    change.why,
                    "; ".join(change.flags),
                    str(change.work_id),
                )
                for change in added
            ),
        ),
        "",
    ]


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
    corrections, also = [], []
    for item in payload["inputs"].get("corrections") or ():
        if not (isinstance(item, list) and len(item) == 3 and all(isinstance(value, str) for value in item)):
            raise ReportError(f"a correction is malformed: {item!r}")
        corrections.append(Correction(_uuid(item[0], "a correction's work"), item[1], item[2]))
    for item in payload["inputs"].get("also") or ():
        if not (isinstance(item, list) and len(item) == 3 and all(isinstance(value, str) for value in item)):
            raise ReportError(f"an 'also' line is malformed: {item!r}")
        also.append(AlsoTitle(_uuid(item[0], "an 'also' line's work"), item[1], item[2]))
    operations = []
    for index, token in enumerate(payload["operations"]):
        well_formed = isinstance(token, list) and len(token) == 6 and all(isinstance(value, str) for value in token)
        if not well_formed or token[0] not in KINDS:
            raise ReportError(f"operation {index} is malformed: {token!r}")
        _uuid(token[1], f"operation {index}'s work")
        operations.append(tuple(token))
    renamed = [token[1] for token in operations if token[0] in TITLE_KINDS]
    added = [(token[1], token[3]) for token in operations if token[0] == ALSO_TITLED]
    if len(set(renamed)) != len(renamed) or len(set(added)) != len(added):
        raise ReportError("a work is listed more than once")
    if payload["summary"].get("operations") != len(operations):
        raise ReportError(
            f"summary.operations is {payload['summary'].get('operations')!r} but the report lists {len(operations)}"
        )
    if payload.get("plan_sha256") != merge_repair.plan_sha256(_inputs_json(corrections, also), operations):
        raise ReportError(
            "the corrections and operations do not match the report's own hash: the report was edited after it was "
            "written. Run a new dry run and review that report."
        )
    return Report(
        payload["generated_at"], payload["database"], tuple(corrections), tuple(sorted(operations)), tuple(also)
    )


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


def credited_names_select(work_ids: Collection[UUID]) -> Select:
    """(work id, name) of every credit of the given works, in any role: whom a request for them may name."""
    return (
        select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.work_id.in_(list(work_ids)))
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
    readable = alternative_titles.readable(session)
    held: dict[UUID, list[str]] = defaultdict(list)
    if readable:
        for work_id, title in session.execute(alternative_titles.of_works_select()):
            held[work_id].append(title)
    alternatives = {work_id: tuple(sorted(titles)) for work_id, titles in held.items()}
    return Catalog(works, read_links(session, works), load_readers(session), alternatives, readable)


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


def _creation_keys(session: Session, also: Sequence[AlsoTitle]) -> list[str]:
    """The creation-lock keys of every "also" title with every name credited on its work, as now, sorted."""
    names: dict[UUID, list[str]] = defaultdict(list)
    for work_id, name in session.execute(credited_names_select({line.work_id for line in also})).all():
        names[work_id].append(name)
    return sorted(
        {
            key
            for line in also
            for key in alternative_titles.creation_lock_keys([line.title], names.get(line.work_id, ()))
        }
    )


def _take_locks(session: Session, *, also: Sequence[AlsoTitle] = (), needs_alternatives: bool = False) -> None:
    """The locks of an apply or an undo, in this order: the two tool locks (tried, never waited for); for "also"
    lines, the creation locks of every title with every credited name, waited for in sorted order; then the tables.

    Why no deadlock between creation locks (this says nothing about the table locks: while the apply plans, every
    writer of the five tables waits on it, which is why the runbook applies with the queue empty). Besides this, only
    the fast pass (`two_phase.enrich_fast`) takes creation locks, and it takes
    them, sorted, before any table lock: so nothing that holds a table lock waits for a creation lock, and two
    takers of sorted keys cannot wait for each other in a ring. Here they come before the tables too. A book being
    added under one of the titles either commits first (and the re-plan below sees it) or waits, and its second
    check, inside its lock, sees the new title. The deep pass, persist and this tool's other operations take no
    creation lock, so they wait at most for the tables, as before. `lock_timeout` bounds every wait.

    Credits are read before the creation locks; one that changes before the tables are locked changes the re-plan's
    tokens, and the apply refuses as drift.

    Raises:
        RepairRefusedError: Another apply is running, a lock was not had in time, or the table of alternative titles
            is needed and does not exist.
    """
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
    readable = alternative_titles.readable(session)
    if (also or needs_alternatives) and not readable:
        raise RepairRefusedError(
            f"the table of alternative titles does not exist (migration {alternative_titles.MIGRATION} is not "
            "applied); nothing was changed"
        )
    try:
        for key in _creation_keys(session, also) if also else ():
            session.execute(CREATION_LOCK, {"k": key})
        session.execute(LOCK_TABLES_WITH_ALTERNATIVES if readable else LOCK_TABLES)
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
    if report.also and not merge_repair.SHA256_HEX.fullmatch(report.sha256):
        raise RepairRefusedError(
            "the report's SHA-256 is not known, and an alternative title records the report it came from; "
            "nothing was changed"
        )
    _take_locks(session, also=report.also)
    try:
        plan = plan_retitle(load_catalog(session), report.corrections, report.also)
    except PlanError as error:
        raise RepairRefusedError(f"the database has drifted from the report; nothing was changed: {error}") from error
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    _write(session, [(c.work_id, c.old, c.new) for c in plan.changes if c.kind in TITLE_KINDS])
    _add_alternatives(session, [change for change in plan.changes if change.kind == ALSO_TITLED], report)
    shown = card_lines(load_readers(session), {})[0].before
    if shown < plan.lines.before:
        raise RepairRefusedError(
            f"the cards show {shown} 'Because you loved' lines after the change and {plan.lines.before} before it; "
            "rolled back, nothing was changed"
        )
    plan.lines = CardLines(plan.lines.cards, plan.lines.before, shown, 0)
    return plan


def _add_alternatives(session: Session, added: Sequence[Change], report: Report) -> None:
    """Add the planned alternative titles and read them back. The caller holds the tables and commits.

    Raises:
        RepairRefusedError: A row was not added, or does not read back as written.
    """
    if not added:
        return
    rows = [
        alternative_titles.NewTitle(
            change.work_id,
            change.new,
            alternative_titles.title_key(change.new),
            change.why,
            report.sha256,
            report.location,
        )
        for change in added
    ]
    done = session.execute(alternative_titles.insert_statement(rows)).all()
    if len(done) != len(rows):
        raise RepairRefusedError(
            f"{len(done)} alternative titles were added, not {len(rows)}; rolled back, nothing was changed"
        )
    now = {
        (work_id, key): (title, sha)
        for work_id, title, key, sha in session.execute(alternative_titles.rows_select({r.work_id for r in rows})).all()
    }
    wrong = [
        f"{r.work_id} {r.title!r}" for r in rows if now.get((r.work_id, r.title_key)) != (r.title, r.report_sha256)
    ]
    if wrong:
        raise RepairRefusedError(f"alternative titles {', '.join(wrong)} do not read back as written; rolled back")


@dataclass(frozen=True)
class Undone:
    """What an undo did.

    Attributes:
        given_back: The works that have their old title back.
        had_it: The works that had it already.
        left: (work id, title) of those changed again since (None: the work is gone). Left as they are.
        taken: (work id, old title, the other works) where another work of its contributors has the old title by now,
            or gets it in this undo. Left as they are: given back, the two would be one book to the lookup.
        removed: (work id, title) of the alternative titles the report added and the undo took away.
        not_removed: (work id, title) of those no row of that report holds any more: removed already, or the work gone.
            (A row is that report's by its SHA-256; one with the same title added since by another report is not.)
    """

    given_back: tuple[UUID, ...]
    had_it: tuple[UUID, ...]
    left: tuple[tuple[UUID, str | None], ...]
    taken: tuple[tuple[UUID, str, tuple[UUID, ...]], ...] = ()
    removed: tuple[tuple[UUID, str], ...] = ()
    not_removed: tuple[tuple[UUID, str], ...] = ()


def undo_report(session: Session, report: Report) -> Undone:
    """Give the titles of an applied report back where they are still the ones it wrote, and no other work of the
    book's contributors has the old title (`Undone.taken`). The caller commits.

    A book renamed by hand is no longer found under its old name, so a request for that name can have stored it a
    second time since: given back, the two would be one book to every reader of a title.

    The alternative titles the report added are removed where they are still that report's rows (by its SHA-256).
    The books a request attached to a work through one of them stay where they are (ADR-136's residual).

    Raises:
        RepairRefusedError: Another apply is running, a lock was not had in time, or the report added alternative
            titles and their table does not exist. Nothing was changed.
    """
    added = [(UUID(token[1]), token[3]) for token in report.operations if token[0] == ALSO_TITLED]
    if added and not merge_repair.SHA256_HEX.fullmatch(report.sha256):
        raise RepairRefusedError("the report's SHA-256 is not known; nothing was changed")
    _take_locks(session, needs_alternatives=bool(added))
    planned = {UUID(token[1]): (token[2], token[3]) for token in report.operations if token[0] in TITLE_KINDS}
    now = dict(session.execute(titles_select(planned)).all()) if planned else {}
    back = [work_id for work_id, (_old, new) in planned.items() if now.get(work_id) == new]
    had_it = [work_id for work_id, (old, _new) in planned.items() if now.get(work_id) == old]
    left = [(work_id, now.get(work_id)) for work_id in planned if work_id not in {*back, *had_it}]
    taken = []
    if back:
        catalog = load_catalog(session)
        same = _SameTitle(catalog.works, {work_id: planned[work_id][0] for work_id in back}, catalog.alternatives)
        for work_id in back:
            if others := same.others(work_id, planned[work_id][0]):
                taken.append((work_id, planned[work_id][0], others))
        back = [work_id for work_id in back if work_id not in {item[0] for item in taken}]
    _write(session, [(work_id, planned[work_id][1], planned[work_id][0]) for work_id in back])
    removed: list[tuple[UUID, str]] = []
    if added:
        # By the title as the report wrote it (the apply stored exactly that), not by a key folded again now: a
        # change to the fold between the apply and the undo must not leave the rows behind (PR #402 review).
        named = [(work_id, title, report.sha256) for work_id, title in added]
        gone = {
            (work_id, title) for work_id, title in session.execute(alternative_titles.delete_statement(named)).all()
        }
        removed = [item for item in added if item in gone]
    not_removed = [item for item in added if item not in removed]
    return Undone(tuple(back), tuple(had_it), tuple(left), tuple(taken), tuple(removed), tuple(not_removed))


# --- CLI ---------------------------------------------------------------------------------------------------


def format_summary(plan: Plan, database: str) -> str:
    """The dry run's printed summary, with every change a line."""
    summary = summarize(plan)
    lines = [
        "Stored titles without their series (GH #300) - dry run (nothing was changed)",
        f"Database: {database}",
        f"Changes: {summary['operations']} of {summary['works']} titles",
        *(f"  {kind}: {count}" for kind, count in summary["by_kind"].items()),
        *(_summary_line(change) for change in plan.changes),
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


def _summary_line(change: Change) -> str:
    if change.kind != ALSO_TITLED:
        return f"  [{change.kind}] {change.old!r} -> {change.new!r}"
    flags = f" ({'; '.join(change.flags)})" if change.flags else ""
    return f"  [{change.kind}] {change.old!r} also as {change.new!r}{flags}"


def lines_text(lines: CardLines) -> str:
    return f"{lines.before} shown before, {lines.after} after, {lines.lost} lost ({lines.cards} cards name a book)"


def _reading_list_location(where: str) -> str:
    return re.sub(r"\.json$", "", where) + ".md"


def _refuse_taken(where: str) -> None:
    target = report_store.parse_location(where)
    if isinstance(target, Path) and target.exists():
        raise RepairRefusedError(f"{target} already exists; choose a new report name (reports are never overwritten)")


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    lines = parse_lines(read_text(args.corrections, "corrections file")) if args.corrections else Lines((), ())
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
    plan = plan_retitle(catalog, lines.corrections, lines.also)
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
    return replace(report, sha256=sha, location=where)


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
    if undone.removed or undone.not_removed:
        print(
            f"ALTERNATIVE TITLES: {len(undone.removed)} removed, {len(undone.not_removed)} not found as this report's."
        )
    for work_id, title in undone.not_removed:
        print(
            f"  not removed: no row of this report holds it any more (removed, or the work gone): {work_id} {title!r}"
        )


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
        help="Dry run: a file (local or gs://) of lines 'title <work_id> <the new title>  # why' and "
        "'also <work_id> <the other title>  # why'.",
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
