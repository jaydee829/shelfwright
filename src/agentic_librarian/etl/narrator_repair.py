"""Repair audiobook narrators: merge name-variant narrator rows and backfill Hardcover's
narrators and length onto audiobook editions (GH #193, #236; ADR-091).

Two kinds of bad narrator data predate ADR-090 and GH #236, and nothing cleaned them:

* **Name-variant rows.** Persist matched narrators on exact ``lower(name)`` until #236, so
  "Kobna Holdbrook-Smith" and "Kobna Holdbrook Smith" became two rows.
* **Missing or model-guessed narrators.** Before ADR-090 the narrators came from the removed
  Custom Search scout (which mostly failed from Cloud Run) or from the model's memory.

**Merge.** The author repair's machinery (`etl/merge_repair.py`, ADR-082), with narrator
rules. Each detected pair has a basis (`merge_basis`):

* ``punctuation``: the same words in the same order, ignoring case, accents and punctuation
  (`narrators.name_words`; "Kobna Holdbrook-Smith" / "Kobna Holdbrook Smith"). The rule persist
  resolves every incoming narrator with (#236), so it merges CATALOG-WIDE;
* ``word_order`` (the same words in another order), ``set_collapse`` (the same set of words,
  a different count: "R. R. Smith" / "R. Smith") and the near-duplicates of
  `author_credit_names.near_duplicate` (``initials``, ``spelling``, other ``near_duplicate``)
  merge ONLY when both rows are credited on the same audiobook edition. That is ADR-082's
  "near-duplicates merged only on a shared work": a work has one audiobook edition
  (``uq_editions_work_format``). Across editions these are usually two people.

The survivor is the row on more editions (then a name with no comma, the fuller name, the id);
a tied spelling pair or a group with two names that are not one person is left for the
operator (`--survivor`, `--exclude-narrators`). An ALL-CAPS or oddly spaced survivor takes a
well-formed variant's name. Edition links are re-pointed to the survivor, or dropped where the
survivor is already on that edition; ``narrator_style_tags`` and the scout record follow the
house merge rule (`style_tag_merge`: the survivor keeps its own, with none it takes the
loser's); the merged rows are deleted.

**Backfill.** For every audiobook edition (``format ILIKE '%audio%'``) the dry run asks
`HardcoverScout` for the work's title and an Author-credited name (the alphabetically first),
as an audiobook, with the edition's ISBN when it has one (that exact edition then wins and
lends no other recording's narrators, #236). The record guard (`record_guard.judge_record`)
must accept the record. The answers, with the scout's provenance (which edition it selected,
whether that is another production, where the narrators came from), are recorded in the
report's inputs and hashed: the apply re-plans from them and never calls Hardcover. Narrator
names are compared by `name_words`:

* the edition has no narrators, and Hardcover's come from the edition it selected, which
  Hardcover labels English and which is this edition (the same ISBN) or, for an edition with
  no ISBN, a reading (not a dramatisation, full cast, radio play or abridgement) -> they are
  added (``fill``);
* the edition has no narrators but the names are not verified that way (another edition's
  credits, a book-level credit, an ISBN that differs, a production, or an edition Hardcover
  gives no language, which the scout takes only as a fallback, GH #304) -> ``fill_unverified``;
  none of the stored names is in Hardcover's list -> ``replace``; Hardcover has extra names
  -> ``add``. None of these three is planned until the owner approves that edition in an
  ``--approve`` file, with its class and a digest of what was reviewed (the stored narrator ids
  and Hardcover's names): any difference refuses the plan. A replace removes the stored links
  and adds Hardcover's;
* Hardcover returns nothing, the guard refuses, or the record names no narrator -> the edition
  is not touched. A request that failed (an outage, a bad key) is ``failed``; the dry run
  refuses to write a report with more than ``--allow-failed`` of them (default 0).

A Hardcover name resolves to an existing row by the persist rule (`narrators.same_person_id`,
a merged row resolving to its survivor), else a row is created. ``audio_minutes`` is filled
only when NULL, and never from an edition Hardcover gives no language (listed as
``audio_minutes_from_unlabelled_edition``, GH #304). The ISBN and the edition choice are
never touched.

**Excluded narrators** (`--exclude-narrators`, as `--exclude-authors` for the author repair)
are never merged, retired, relinked, removed by a replace or chosen for a Hardcover name: an
edition whose change would do any of those is left alone and listed.

A narrator left on no edition by a replace is deleted only when it holds no style tags and no
scout record (``narrator_style_tags``, ``style_scout_records``); otherwise it is kept and
listed. Rows that reference ``narrators.id``: ``edition_narrators``, ``narrator_style_tags``,
``style_scout_records.narrator_id`` and, until migration 7178d520873c archives it, the legacy
``narrator_styles`` (never read or written; an apply that would delete a narrator with a live
legacy row refuses before it writes, `legacy_styles.refuse_if_referenced`).

**Hardcover's rate limit.** The dry run spaces its requests at least ``--request-interval``
seconds apart (default 1 s, 60 a minute; two requests per edition), the scout's adapter retries
a 429, and the report records how many requests were made.

**The gate** (CLAUDE.md rules 6 and 7). The dry run reads in a REPEATABLE READ, READ ONLY
transaction, closes it before calling Hardcover, and writes a JSON report (local or
``gs://``, never overwritten) whose inputs and tagged operation tokens are hashed together;
every token names the rows by id and what is done to them (``add_narrator`` carries its class,
so a ``fill`` that became an ``add`` is a different token). ``--apply --report <r>
--require-report-sha256 <sha>``, in one transaction: this tool's advisory lock, refuses while a
style re-scout apply holds its lock, locks ``narrators``, ``edition_narrators`` and
``editions`` against writers, takes every listed narrator's style lock, re-plans from the
report's inputs against the database as it now is, and refuses unless the operations equal
the reviewed ones in both directions.

SCHEMA: runs against the schema at head. It is not a migration gate, so there is no earlier
schema it must tolerate (CLAUDE.md rule 11). Every statement names its columns.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db import legacy_styles
from agentic_librarian.db.models import Author, Edition, Narrator, Work, WorkContributor, edition_narrators
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import merge_repair, report_store, style_tag_merge
from agentic_librarian.etl.author_credit_names import INITIALS, SPELLING, near_duplicate
from agentic_librarian.etl.merge_repair import (
    DROP_STYLE_TAGS,
    LOCK_TIMEOUT,
    MOVE_STYLE_TAGS,
    NO_RESCOUT_RUNNING,
    READ_ONLY_SNAPSHOT,
    STYLE_ROWS,
    TRANSACTION_READ_ONLY,
    DriftError,
    PlanError,
    RepairRefusedError,
    ReportError,
    StylePlan,
    Token,
    canonical,
    check_report_pin,
    input_lines,
    location,
    read_text,
)
from agentic_librarian.etl.style_rescout import APPLY_LOCK_NAMESPACE as RESCOUT_LOCK_NAMESPACE
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.scouts.metadata_scout import SELECTED_EDITION
from agentic_librarian.scouts.narrators import name_words, same_person_id, usable_narrators
from agentic_librarian.scouts.record_guard import judge_record
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import StyleHolding
from agentic_librarian.style_vocab.vocabulary import Entity

TOOL_NAME = "narrator-repair-193-236"
FORMAT_VERSION = 1
AUDIOBOOK = "audiobook"
AUTHOR_ROLE = "Author"
NEW = "new:"  # a narrator the plan creates, named by its person key until it has an id

# Advisory-lock class of this tool's apply (72, 137, 163, 173 and 203 are taken).
LOCK_NAMESPACE = 236
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('narrator-repair-apply'))")
# Every writer of these waits until the apply commits; readers do not.
LOCK_TABLES = text("LOCK TABLE narrators, edition_narrators, editions IN SHARE ROW EXCLUSIVE MODE")
DEFAULT_REQUEST_INTERVAL = 1.0

# Hardcover's answer for one edition.
FOUND = "found"
NO_RECORD = "no_record"
REFUSED = "refused"
FAILED = "failed"  # the request failed: an outage, a timeout, a bad key
NO_AUTHOR = "no_author"  # not asked: the work credits no author to ask with
STATUSES = (FOUND, NO_RECORD, REFUSED, FAILED, NO_AUTHOR)

# How an edition's stored narrators compare with Hardcover's.
FILL = "fill"
FILL_UNVERIFIED = "fill_unverified"
ADD = "add"
REPLACE = "replace"
APPROVABLE = (FILL_UNVERIFIED, ADD, REPLACE)

# Why two narrator rows are one person (`merge_basis`). Only PUNCTUATION merges catalog-wide.
PUNCTUATION = "punctuation"
WORD_ORDER = "word_order"
SET_COLLAPSE = "set_collapse"
NEAR_DUPLICATE = "near_duplicate"
_NEAR_DUPLICATE_RULES = (INITIALS, SPELLING)

# Operation names, each a token's first element.
CREATE_NARRATOR = "create_narrator"
REPOINT_LINK = "repoint_link"
DROP_LINK = "drop_link"
MERGE_NARRATOR = "merge_narrator"
RENAME_NARRATOR = "rename_narrator"
REMOVE_NARRATOR = "remove_narrator"
ADD_NARRATOR = "add_narrator"
SET_AUDIO_MINUTES = "set_audio_minutes"
RETIRE_ORPHAN = "retire_orphan"
OPERATIONS = (
    CREATE_NARRATOR,
    REPOINT_LINK,
    DROP_LINK,
    STYLE_ROWS,
    MOVE_STYLE_TAGS,
    DROP_STYLE_TAGS,
    MERGE_NARRATOR,
    RENAME_NARRATOR,
    REMOVE_NARRATOR,
    ADD_NARRATOR,
    SET_AUDIO_MINUTES,
    RETIRE_ORPHAN,
)

EditionLink = tuple[str, str]  # (edition_id, narrator_id)
Approval = tuple[str, str, str]  # (edition_id, class, digest of what was reviewed)


# --- what is read -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class AudioEdition:
    """An audiobook edition as the plan sees it.

    Attributes:
        work_id: Its work.
        title: The work's title (what Hardcover is asked for).
        author: An Author-credited name of the work (the alphabetically first); "" when none.
        isbn: The edition's ISBN-13, "" when none.
        audio_minutes: Stored length; None when unknown.
    """

    work_id: str
    title: str
    author: str
    isbn: str
    audio_minutes: int | None


@dataclass(frozen=True)
class Catalog:
    """The rows the plan is made from, ids as canonical strings.

    Attributes:
        narrators: Narrator id to name.
        links: Every edition_narrators row, (edition_id, narrator_id), any format.
        editions: The audiobook editions, by id.
        holdings: Narrator id to its style rows; absent means none.
        style_fingerprints: Narrator id to a digest of its scout record and tags.
    """

    narrators: Mapping[str, str]
    links: frozenset[EditionLink]
    editions: Mapping[str, AudioEdition] = field(default_factory=dict)
    holdings: Mapping[str, StyleHolding] = field(default_factory=dict)
    style_fingerprints: Mapping[str, str] = field(default_factory=dict)

    def holding(self, narrator_id: str) -> StyleHolding:
        return self.holdings.get(narrator_id, StyleHolding())


@dataclass(frozen=True)
class Answer:
    """What Hardcover said for one audiobook edition, as asked.

    Attributes:
        edition_id: The edition.
        title, author, isbn: What was asked (a later change to the work makes it stale).
        status: FOUND, NO_RECORD, REFUSED (the record guard's reason in `detail`), FAILED (the
            request failed) or NO_AUTHOR (not asked).
        narrators: The record's usable narrator names, in credit order (FOUND only).
        audio_minutes: The record's length (FOUND only).
        detail: Why it was refused or failed.
        selected_isbn: The ISBN of the edition Hardcover's record was built from, "" when none.
        narrators_from: Where the narrators came from: ``selected_edition``,
            ``other_edition``, ``book_credit``, or "" when there are none.
        selected_is_production: The selected edition is a dramatisation, full-cast or radio
            production or an abridgement.
        selected_is_unlabelled: Hardcover gives the selected edition no language (GH #304). In
            a report the key is written only when true: a report made before the key existed
            reads, and hashes, as it did.
    """

    edition_id: str
    title: str
    author: str
    isbn: str
    status: str
    narrators: tuple[str, ...] = ()
    audio_minutes: int | None = None
    detail: str = ""
    selected_isbn: str = ""
    narrators_from: str = ""
    selected_is_production: bool = False
    selected_is_unlabelled: bool = False

    def to_json(self) -> dict[str, Any]:
        unlabelled = {"selected_is_unlabelled": True} if self.selected_is_unlabelled else {}
        return {
            "edition_id": self.edition_id,
            "title": self.title,
            "author": self.author,
            "isbn": self.isbn,
            "status": self.status,
            "narrators": list(self.narrators),
            "audio_minutes": self.audio_minutes,
            "detail": self.detail,
            "selected_isbn": self.selected_isbn,
            "narrators_from": self.narrators_from,
            "selected_is_production": self.selected_is_production,
            **unlabelled,
        }

    @classmethod
    def from_json(cls, raw: object) -> Answer:
        if not isinstance(raw, dict):
            raise ReportError(f"a Hardcover answer is malformed: {raw!r}")
        strings = ("edition_id", "title", "author", "isbn", "status", "detail", "selected_isbn", "narrators_from")
        if not all(isinstance(raw.get(name), str) for name in strings):
            raise ReportError(f"a Hardcover answer is malformed: {raw!r}")
        names, minutes = raw.get("narrators"), raw.get("audio_minutes")
        if not (isinstance(names, list) and all(isinstance(n, str) for n in names)):
            raise ReportError(f"a Hardcover answer's narrators are malformed: {raw!r}")
        if minutes is not None and (isinstance(minutes, bool) or not isinstance(minutes, int)):
            raise ReportError(f"a Hardcover answer's audio_minutes is malformed: {raw!r}")
        if not isinstance(raw.get("selected_is_production"), bool):
            raise ReportError(f"a Hardcover answer's selected_is_production is malformed: {raw!r}")
        if not isinstance(raw.get("selected_is_unlabelled", False), bool):
            raise ReportError(f"a Hardcover answer's selected_is_unlabelled is malformed: {raw!r}")
        if raw["status"] not in STATUSES:
            raise ReportError(f"a Hardcover answer has an unknown status: {raw['status']!r}")
        try:
            edition_id = canonical(raw["edition_id"], "an answer's edition")
        except PlanError as error:
            raise ReportError(str(error)) from error
        return cls(
            edition_id,
            raw["title"],
            raw["author"],
            raw["isbn"],
            raw["status"],
            tuple(names),
            minutes,
            raw["detail"],
            raw["selected_isbn"],
            raw["narrators_from"],
            raw["selected_is_production"],
            raw.get("selected_is_unlabelled", False),
        )


@dataclass(frozen=True)
class PlanInputs:
    """What was decided at dry-run time; recorded in the report and re-used by apply.

    Attributes:
        answers: Hardcover's answer per audiobook edition asked about.
        approve: (edition_id, class, digest) the owner approved; the digest binds the stored
            narrator ids and Hardcover's names that were reviewed (`approval_digest`).
        exclude_narrators: Narrator ids never merged, retired, relinked or chosen.
        survivors: Narrator ids the operator chose to survive their detected group.
    """

    answers: tuple[Answer, ...] = ()
    approve: tuple[Approval, ...] = ()
    exclude_narrators: tuple[str, ...] = ()
    survivors: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "answers": [answer.to_json() for answer in sorted(self.answers, key=lambda a: a.edition_id)],
            "approve": [list(item) for item in self.approve],
            "exclude_narrators": list(self.exclude_narrators),
            "survivors": list(self.survivors),
        }


@dataclass
class Plan:
    """Everything an apply does, in the order it does it, plus the reviewer's sections."""

    inputs: PlanInputs
    creates: list[tuple[str, str]] = field(default_factory=list)  # (name key, display name)
    merge_links: list[Token] = field(default_factory=list)
    style: StylePlan = field(default_factory=lambda: StylePlan(archive={"scouted_style_tags": [], "scout_records": []}))
    merges: list[Token] = field(default_factory=list)
    renames: list[Token] = field(default_factory=list)
    removes: list[Token] = field(default_factory=list)
    adds: list[Token] = field(default_factory=list)
    minutes: list[Token] = field(default_factory=list)
    orphans: list[Token] = field(default_factory=list)
    archive_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    report_only: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def operations(self) -> list[Token]:
        """Every operation as a tagged token, sorted: the reviewed set."""
        tokens = [(CREATE_NARRATOR, key, display) for key, display in self.creates]
        tokens += self.merge_links + self.style.rows + self.style.ops + self.merges + self.renames
        tokens += self.removes + self.adds + self.minutes + self.orphans
        return sorted(tokens)

    def archive_scope(self) -> dict[str, list]:
        """Which style rows the apply deletes (a merge's dropped tags and replaced records)."""
        return {name: sorted(items) for name, items in self.style.archive.items()}

    def counts(self) -> dict[str, int]:
        tally = Counter(token[0] for token in self.operations())
        return {name: tally.get(name, 0) for name in OPERATIONS}


# --- planning (pure) --------------------------------------------------------------------------------


def merge_basis(a: str, b: str) -> str | None:
    """Why two narrator names read as one person, or None.

    Returns:
        PUNCTUATION (the same words in order), WORD_ORDER (the same words, another order),
        SET_COLLAPSE (the same set of words, a different count), INITIALS or SPELLING (the
        author repair's near-duplicate rules), NEAR_DUPLICATE (another of those rules, such as
        an apostrophe dropped), or None.
    """
    words_a, words_b = name_words(a), name_words(b)
    if not words_a or not words_b:
        return None
    if words_a == words_b:
        return PUNCTUATION
    if sorted(words_a) == sorted(words_b):
        return WORD_ORDER
    if set(words_a) == set(words_b):
        return SET_COLLAPSE
    rule = near_duplicate(a, b)
    if rule is None:
        return None
    return rule if rule in _NEAR_DUPLICATE_RULES else NEAR_DUPLICATE


def merge_class(basis: str) -> str:
    """The reviewer's class of a basis: PUNCTUATION, WORD_ORDER, SET_COLLAPSE or NEAR_DUPLICATE."""
    return basis if basis in (PUNCTUATION, WORD_ORDER, SET_COLLAPSE) else NEAR_DUPLICATE


def approval_digest(change: str, stored: Iterable[str], hardcover: Iterable[str]) -> str:
    """A short digest of what an approval was given for: the class, the stored narrator ids and
    Hardcover's names. A plan whose edition no longer gives the same digest refuses."""
    payload = json.dumps([change, sorted(stored), list(hardcover)], separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _key_text(name: str) -> str:
    """A name key as text: the plan names a narrator it creates by it."""
    return " ".join(name_words(name))


def _validate_inputs(catalog: Catalog, inputs: PlanInputs) -> None:
    for what, ids in (("excluded narrator", inputs.exclude_narrators), ("survivor", inputs.survivors)):
        if len(set(ids)) != len(ids):
            raise PlanError(f"a {what} is listed more than once")
        for narrator_id in ids:
            if narrator_id not in catalog.narrators:
                raise PlanError(f"{what} {narrator_id} does not exist")
    if overlap := sorted(set(inputs.exclude_narrators) & set(inputs.survivors)):
        raise PlanError(f"a narrator is both excluded and chosen as a survivor: {', '.join(overlap)}")
    if len({a.edition_id for a in inputs.answers}) != len(inputs.answers):
        raise PlanError("an edition has more than one Hardcover answer")
    approved = [edition for edition, _c, _d in inputs.approve]
    if len(set(approved)) != len(approved):
        raise PlanError("an edition is approved more than once")
    for edition, change, _digest in inputs.approve:
        if change not in APPROVABLE:
            raise PlanError(f"approval {edition} {change!r}: the class must be one of {', '.join(APPROVABLE)}")


def _merge_edges(catalog: Catalog, excluded: set[str]) -> dict[tuple[str, str], str]:
    """Pairs of narrator rows that are one person (see the module docstring): PUNCTUATION pairs
    anywhere, any other basis only between two rows credited on one audiobook edition."""
    edges: dict[tuple[str, str], str] = {}
    by_words: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for narrator_id in sorted(catalog.narrators):
        if narrator_id in excluded:
            continue
        if words := name_words(catalog.narrators[narrator_id]):
            by_words[words].append(narrator_id)
    for members in by_words.values():
        for other in members[1:]:
            edges[(members[0], other)] = PUNCTUATION
    on_edition: dict[str, set[str]] = defaultdict(set)
    for edition, narrator_id in catalog.links:
        if edition in catalog.editions and narrator_id not in excluded:
            on_edition[edition].add(narrator_id)
    for edition in sorted(on_edition):
        candidates = sorted(on_edition[edition])
        for index, first in enumerate(candidates):
            for second in candidates[index + 1 :]:
                if (first, second) in edges:
                    continue
                if basis := merge_basis(catalog.narrators[first], catalog.narrators[second]):
                    edges[(first, second)] = basis
    return edges


def _verified_fill(edition: AudioEdition, answer: Answer) -> bool:
    """Whether Hardcover's narrators may fill an edition with none, unreviewed: they are the
    credits of the edition Hardcover selected, Hardcover labels that edition English, and it
    is this edition (the same ISBN) or, for an edition with no ISBN, a reading rather than
    another production. An edition with no language is never verified, whatever its ISBN:
    the scout took it on its title, ISBN group and country (GH #304)."""
    if answer.narrators_from != SELECTED_EDITION or answer.selected_is_unlabelled:
        return False
    if edition.isbn:
        return answer.selected_isbn == edition.isbn
    return not answer.selected_is_production


def plan_repair(catalog: Catalog, inputs: PlanInputs) -> Plan:
    """Decide every operation. Pure: the same catalog and inputs always give the same plan.

    Raises:
        PlanError: The inputs name rows that do not exist, contradict each other, or approve a
            change that the stored narrators and Hardcover's answer no longer give (another
            class or digest), or one that would touch an excluded narrator.
    """
    _validate_inputs(catalog, inputs)
    plan = Plan(inputs=inputs)
    names = catalog.narrators
    excluded = set(inputs.exclude_narrators)
    editions_of: dict[str, set[str]] = defaultdict(set)
    for edition, narrator_id in catalog.links:
        editions_of[narrator_id].add(edition)

    # 1. Merges.
    def basis_between(a: str, b: str) -> str | None:
        return merge_basis(names[a], names[b])

    def rank(a: str) -> tuple:
        # More editions, then no comma, then the fuller name, then the id.
        return (-len(editions_of[a]), "," in names[a], -len(names[a].split()), -len(names[a]), a)

    grouped = merge_repair.merge_groups(
        names,
        _merge_edges(catalog, excluded),
        basis=basis_between,
        rank=rank,
        link_count=lambda a: len(editions_of[a]),
        chosen=inputs.survivors,
        kind="narrator",
        exclude_flag="--exclude-narrators",
    )
    plan.renames = [(RENAME_NARRATOR, *rename) for rename in grouped.renames]
    survivor_of = grouped.survivor_of

    def resolve(narrator_id: str) -> str:
        return survivor_of.get(narrator_id, narrator_id)

    current = set(catalog.links)
    for survivor, losers in grouped.groups:
        for loser, _basis in losers:
            for edition, _n in sorted(link for link in current if link[1] == loser):
                current.discard((edition, loser))
                if (edition, survivor) in current:
                    plan.merge_links.append((DROP_LINK, edition, loser, survivor))
                else:
                    plan.merge_links.append((REPOINT_LINK, edition, loser, survivor))
                    current.add((edition, survivor))
        plan.style.merge(
            survivor,
            [loser for loser, _b in losers],
            catalog.holding,
            lambda n: catalog.style_fingerprints.get(n, ""),
        )
        plan.merges += [(MERGE_NARRATOR, loser, survivor) for loser, _b in losers]
    name_after = {n: name for n, name in names.items() if n not in survivor_of}
    for survivor, info in grouped.survivor_info.items():
        name_after[survivor] = info["name_after"]

    # 2. Backfill.
    answers = {answer.edition_id: answer for answer in inputs.answers}
    approved = {edition: (change, digest) for edition, change, digest in inputs.approve}
    used_approvals: set[str] = set()
    report_only: dict[str, list[dict[str, Any]]] = {
        "merge_needs_decision": grouped.needs_decision,
        "disagreements_not_approved": [],
        "hardcover_no_record": [],
        "hardcover_refused": [],
        "hardcover_failed": [],
        "hardcover_no_author": [],
        "hardcover_no_narrators": [],
        "audio_minutes_from_unlabelled_edition": [],
        "stored_names_hardcover_lacks": [],
        "excluded_narrators_left_alone": [],
        "stale_answers": [],
        "editions_not_asked": [],
        "unlinked_narrators_kept": [],
    }
    fills: list[dict[str, Any]] = []
    approved_changes: list[dict[str, Any]] = []
    minutes_filled: list[dict[str, Any]] = []
    create_display: dict[str, str] = {}
    removed_from: dict[str, set[str]] = defaultdict(set)
    # Hardcover names resolve by the persist rule against every row as it is, a merged row
    # standing for its survivor; the candidates are ordered so the choice never varies.
    candidates = sorted(names.items())

    def target_of(hardcover_name: str) -> str:
        match = same_person_id(hardcover_name, candidates)
        if match is not None:
            return resolve(match)
        key = _key_text(hardcover_name)
        create_display.setdefault(key, hardcover_name.strip())
        return NEW + key

    def refuse_approval(edition_id: str, why: str) -> None:
        if edition_id in approved:
            raise PlanError(f"approval {edition_id}: {why}")

    for edition_id in sorted(set(catalog.editions) | set(answers)):
        edition = catalog.editions.get(edition_id)
        answer = answers.get(edition_id)
        if edition is None:
            refuse_approval(edition_id, "no such audiobook edition")
            report_only["stale_answers"].append({"edition_id": edition_id, "reason": "not an audiobook edition now"})
            continue
        ref = {"edition_id": edition_id, "work_id": edition.work_id, "title": edition.title}
        if answer is None:
            refuse_approval(edition_id, "Hardcover was not asked about this edition")
            report_only["editions_not_asked"].append(ref)
            continue
        if (answer.title, answer.author, answer.isbn) != (edition.title, edition.author, edition.isbn):
            refuse_approval(edition_id, "the edition changed since Hardcover was asked")
            report_only["stale_answers"].append(
                {**ref, "reason": "the title, author or ISBN changed since it was asked"}
            )
            continue
        if answer.status != FOUND:
            refuse_approval(edition_id, f"Hardcover's answer was {answer.status}")
            report_only[f"hardcover_{answer.status}"].append({**ref, "detail": answer.detail})
            continue
        if edition.audio_minutes is None and answer.audio_minutes and answer.selected_is_unlabelled:
            # GH #304: the length is the selected edition's, as its narrators are. From an
            # edition Hardcover gives no language neither is verified, and a length has no
            # approval of its own: it is listed, never planned.
            report_only["audio_minutes_from_unlabelled_edition"].append(
                {
                    **ref,
                    "audio_minutes": answer.audio_minutes,
                    "selected_isbn": answer.selected_isbn,
                    "reason": "the length is of an edition Hardcover gives no language; it is not filled",
                }
            )
        elif edition.audio_minutes is None and answer.audio_minutes:
            plan.minutes.append((SET_AUDIO_MINUTES, edition_id, str(answer.audio_minutes)))
            minutes_filled.append({**ref, "audio_minutes": answer.audio_minutes})
        hardcover = usable_narrators(list(answer.narrators))
        stored = sorted(n for e, n in current if e == edition_id)
        stored_keys = {name_words(name_after[n]) for n in stored}
        hardcover_keys = {name_words(name) for name in hardcover}
        detail = {
            **ref,
            "stored": [{"narrator_id": n, "name": name_after[n]} for n in stored],
            "hardcover": hardcover,
            "hardcover_provenance": {
                "narrators_from": answer.narrators_from,
                "selected_isbn": answer.selected_isbn,
                "stored_isbn": edition.isbn,
                "selected_is_production": answer.selected_is_production,
                "selected_is_unlabelled": answer.selected_is_unlabelled,
            },
        }
        if not hardcover:
            report_only["hardcover_no_narrators"].append(ref)
            change = None
        elif not stored:
            change = FILL if _verified_fill(edition, answer) else FILL_UNVERIFIED
        elif not stored_keys & hardcover_keys:
            change = REPLACE
        elif hardcover_keys - stored_keys:
            change = ADD
        else:
            change = None
            if stored_keys - hardcover_keys:
                report_only["stored_names_hardcover_lacks"].append(detail)
        digest = approval_digest(change, stored, hardcover) if change else ""
        if edition_id in approved:
            want_change, want_digest = approved[edition_id]
            if (want_change, want_digest) != (change, digest):
                raise PlanError(
                    f"approval {edition_id} {want_change} {want_digest}: the stored narrators and Hardcover's answer "
                    f"now give {change or 'nothing'} {digest}; this is not what was approved. Plan again without it, "
                    "or approve what the new report lists"
                )
            used_approvals.add(edition_id)
        if change is None:
            continue
        to_add = [name for name in hardcover if change == REPLACE or name_words(name) not in stored_keys]
        targets = [target_of(name) for name in to_add]
        touched = (stored if change == REPLACE else []) + [t for t in targets if not t.startswith(NEW)]
        if blocked := sorted(n for n in touched if n in excluded):
            # Never offered for approval either: it could only be refused.
            refuse_approval(edition_id, f"the change would touch an excluded narrator ({', '.join(blocked)})")
            report_only["excluded_narrators_left_alone"].append({**detail, "class": change, "excluded": blocked})
            continue
        if change in APPROVABLE and edition_id not in approved:
            report_only["disagreements_not_approved"].append(
                {**detail, "class": change, "approve_line": f"{edition_id} {change} {digest}"}
            )
            continue
        if change == REPLACE:
            for narrator_id in stored:
                plan.removes.append((REMOVE_NARRATOR, edition_id, narrator_id, change))
                current.discard((edition_id, narrator_id))
                removed_from[narrator_id].add(edition_id)
        for target in targets:
            if (edition_id, target) not in current:
                plan.adds.append((ADD_NARRATOR, edition_id, target, change))
                current.add((edition_id, target))
        (fills if change == FILL else approved_changes).append({**detail, "class": change})

    for edition_id in sorted(set(approved) - used_approvals):
        raise PlanError(f"approval {edition_id}: no such audiobook edition was asked about")

    # 3. Narrators a replace left on no edition. (An excluded one is never removed above.)
    retired: list[dict[str, Any]] = []
    for narrator_id in sorted(removed_from):
        if any(n == narrator_id for _e, n in current):
            continue
        holding = catalog.holding(narrator_id)
        entry = {
            "narrator_id": narrator_id,
            "name": name_after[narrator_id],
            "removed_from": sorted(removed_from[narrator_id]),
        }
        if narrator_id in grouped.survivor_info:
            # Its style rows are decided by the merge in this same plan: keep it.
            report_only["unlinked_narrators_kept"].append({**entry, "reason": "merge survivor"})
        elif holding.empty:
            plan.style.delete(narrator_id, holding, catalog.style_fingerprints.get(narrator_id, ""))
            plan.orphans.append((RETIRE_ORPHAN, narrator_id))
            retired.append(entry)
        else:
            report_only["unlinked_narrators_kept"].append(
                {
                    **entry,
                    "reason": "holds style rows",
                    "scouted_tag_links": holding.links,
                    "scout_record": holding.record_outcome,
                }
            )

    used_new = sorted({token[2][len(NEW) :] for token in plan.adds if token[2].startswith(NEW)})
    plan.creates = [(key, create_display[key]) for key in used_new]

    # 4. The reviewer's sections.
    def editions_json(narrator_id: str) -> list[dict[str, str]]:
        out = []
        for edition in sorted(editions_of[narrator_id]):
            info = catalog.editions.get(edition)
            out.append({"edition_id": edition, "title": info.title if info else ""})
        return out

    plan.sections = {
        "merges": [
            {
                "survivor": {
                    "narrator_id": survivor,
                    "name": names[survivor],
                    "name_after": grouped.survivor_info[survivor]["name_after"],
                    "chosen_by": grouped.survivor_info[survivor]["chosen_by"],
                    "editions": editions_json(survivor),
                    "style_rows": _holding_json(catalog.holding(survivor)),
                },
                "classes": sorted({merge_class(basis) for _loser, basis in losers}),
                "merged": [
                    {
                        "narrator_id": loser,
                        "name": names[loser],
                        "basis": basis,
                        "class": merge_class(basis),
                        "editions": editions_json(loser),
                        "style_rows": _holding_json(catalog.holding(loser)),
                    }
                    for loser, basis in losers
                ],
            }
            for survivor, losers in grouped.groups
        ],
        "fills": fills,
        "approved_changes": approved_changes,
        "audio_minutes_filled": minutes_filled,
        "narrators_created": [{"key": key, "name": display} for key, display in plan.creates],
        "orphans_retired": retired,
    }
    plan.report_only = report_only
    return plan


def _holding_json(holding: StyleHolding) -> dict[str, Any]:
    return {"scouted_tag_links": holding.links, "scout_record": holding.record_outcome}


# --- Hardcover --------------------------------------------------------------------------------------


class _PacedScout:
    """Wraps a scout's request seam: spaces requests and counts them."""

    def __init__(self, scout, interval: float, sleep: Callable[[float], None], clock: Callable[[], float]):
        self.requests = 0
        self._last: float | None = None
        inner = scout._make_request

        def paced(method: str, url: str, **kwargs):
            if self._last is not None:
                wait = interval - (clock() - self._last)
                if wait > 0:
                    sleep(wait)
            self._last = clock()
            self.requests += 1
            return inner(method, url, **kwargs)

        scout._make_request = paced


def ask_hardcover(
    editions: Mapping[str, AudioEdition],
    scout,
    *,
    interval: float = DEFAULT_REQUEST_INTERVAL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[tuple[Answer, ...], int]:
    """Ask Hardcover about each edition. Call with NO database session open.

    Args:
        editions: The audiobook editions to ask about.
        scout: A `HardcoverScout` (its request seam is paced and counted).
        interval: Least seconds between two requests.

    Returns:
        The answers in edition order, and how many requests were made.
    """
    paced = _PacedScout(scout, interval, sleep, clock)
    answers = []
    for edition_id in sorted(editions):
        edition = editions[edition_id]
        asked = {"edition_id": edition_id, "title": edition.title, "author": edition.author, "isbn": edition.isbn}
        if not edition.author:
            answers.append(Answer(**asked, status=NO_AUTHOR, detail="the work credits no author to ask with"))
            continue
        try:
            record = scout.search(edition.title, edition.author, format=AUDIOBOOK, isbn=edition.isbn or None)
        except Exception as error:  # noqa: BLE001 - one edition's failure is reported, not fatal
            # The scout raises SourceUnavailableError when Hardcover did not answer (an outage,
            # a timeout, a bad key): a failure, never "no record".
            answers.append(Answer(**asked, status=FAILED, detail=f"{type(error).__name__}: {error}"[:300]))
            continue
        if not record:
            answers.append(Answer(**asked, status=NO_RECORD))
            continue
        if record.get("lookup_incomplete") is True:
            # GH #230: the scout's second search got no answer and it kept page 1's pick.
            detail = "Hardcover's lookup did not finish (its second search failed)"
            answers.append(Answer(**asked, status=FAILED, detail=detail))
            continue
        refusal = judge_record(record, title=edition.title, author=edition.author)
        if refusal is not None:
            answers.append(Answer(**asked, status=REFUSED, detail=str(refusal)))
            continue
        minutes = record.get("audio_minutes")
        answers.append(
            Answer(
                **asked,
                status=FOUND,
                narrators=tuple(usable_narrators(record.get("narrator_names"))),
                audio_minutes=minutes if isinstance(minutes, int) and not isinstance(minutes, bool) else None,
                selected_isbn=record.get("selected_edition_isbn") or "",
                narrators_from=record.get("narrators_from") or "",
                selected_is_production=record.get("selected_is_production") is True,
                selected_is_unlabelled=record.get("selected_is_unlabelled") is True,
            )
        )
    return tuple(answers), paced.requests


# --- report -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply."""

    generated_at: str
    database: str
    inputs: PlanInputs
    operations: tuple[Token, ...]


def plan_sha256(inputs: PlanInputs, operations: Iterable[Token]) -> str:
    """SHA-256 over the inputs (Hardcover's answers included) and the sorted operation tokens."""
    return merge_repair.plan_sha256(inputs.to_json(), operations)


def summarize(plan: Plan, *, hardcover_requests: int | None = None) -> dict[str, Any]:
    """The counts a report states and a test checks against the database."""
    counts = plan.counts()
    statuses = Counter(answer.status for answer in plan.inputs.answers)
    return {
        "merge_groups": len(plan.sections.get("merges", [])),
        "narrators_merged": counts[MERGE_NARRATOR],
        "narrators_created": counts[CREATE_NARRATOR],
        "narrators_retired": counts[RETIRE_ORPHAN],
        "editions_filled": len(plan.sections.get("fills", [])),
        "editions_changed_with_approval": len(plan.sections.get("approved_changes", [])),
        "audio_minutes_filled": counts[SET_AUDIO_MINUTES],
        "hardcover_answers": {status: statuses.get(status, 0) for status in STATUSES},
        "hardcover_requests": hardcover_requests,
        "operations": len(plan.operations()),
        "by_operation": counts,
        "report_only": {name: len(items) for name, items in plan.report_only.items()},
        "style_archive": {name: len(rows) for name, rows in plan.archive_rows.items()},
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str, hardcover_requests: int | None = None) -> str:
    """Render the report an operator reviews and ``--apply`` reads back."""
    operations = plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "summary": summarize(plan, hardcover_requests=hardcover_requests),
        **plan.sections,
        "report_only": plan.report_only,
        # Every style row the apply deletes, in full (owner rule: style data is test material).
        # Not part of the hash.
        "style_archive": plan.archive_rows,
        "inputs": plan.inputs.to_json(),
        "plan_sha256": plan_sha256(plan.inputs, operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _id_list(raw: object, what: str) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise ReportError(f"the report's {what} are malformed")
    try:
        return tuple(canonical(value, what) for value in raw)
    except PlanError as error:
        raise ReportError(str(error)) from error


def parse_report(report_text: str) -> Report:
    """Read back a report written by `serialize_report`.

    Raises:
        ReportError: Not this tool's report, malformed, or its inputs and operations do not
            match their own hash or count (an edited report).
    """
    try:
        payload = json.loads(report_text)
    except json.JSONDecodeError as error:
        raise ReportError(f"the report is not valid JSON ({error})") from error
    if not isinstance(payload, dict) or payload.get("tool") != TOOL_NAME:
        raise ReportError(f"the file is not a narrator repair report (expected tool {TOOL_NAME!r})")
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
    raw = payload["inputs"]
    answers_raw, approve_raw = raw.get("answers"), raw.get("approve")
    if not isinstance(answers_raw, list) or not isinstance(approve_raw, list):
        raise ReportError("the report's inputs are malformed")
    approve = []
    for item in approve_raw:
        if not (isinstance(item, list) and len(item) == 3 and all(isinstance(v, str) for v in item)):
            raise ReportError(f"an approval is malformed: {item!r}")
        approve.append((_id_list([item[0]], "approved editions")[0], item[1], item[2]))
    inputs = PlanInputs(
        answers=tuple(Answer.from_json(answer) for answer in answers_raw),
        approve=tuple(approve),
        exclude_narrators=_id_list(raw.get("exclude_narrators"), "excluded narrators"),
        survivors=_id_list(raw.get("survivors"), "survivors"),
    )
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
        raise ReportError(
            f"summary.operations is {payload['summary'].get('operations')!r} but the report lists {len(operations)}"
        )
    if payload.get("plan_sha256") != plan_sha256(inputs, operations):
        raise ReportError(
            "the inputs and operations do not match the report's own hash: the report was edited after it was written. "
            "Run a new dry run and review that report."
        )
    return Report(payload["generated_at"], payload["database"], inputs, tuple(sorted(operations)))


# --- database ---------------------------------------------------------------------------------------


def catalog_statements() -> dict[str, Any]:
    """The reads a plan is made from; every one names its columns."""
    return {
        "narrators": select(Narrator.id, Narrator.name),
        "links": select(edition_narrators.c.edition_id, edition_narrators.c.narrator_id),
        "editions": select(Edition.id, Edition.work_id, Edition.isbn_13, Edition.audio_minutes, Work.title)
        .join(Work, Work.id == Edition.work_id)
        .where(Edition.format.ilike("%audio%")),
        "authors": select(WorkContributor.work_id, Author.name)
        .join(Author, Author.id == WorkContributor.author_id)
        .where(WorkContributor.role == AUTHOR_ROLE),
    }


def load_catalog(session: Session) -> Catalog:
    """Read the rows a plan is made from."""
    statements = catalog_statements()
    narrators = {str(row.id): row.name for row in session.execute(statements["narrators"])}
    links = frozenset((str(row.edition_id), str(row.narrator_id)) for row in session.execute(statements["links"]))
    authors: dict[str, list[str]] = defaultdict(list)
    for row in session.execute(statements["authors"]):
        authors[str(row.work_id)].append(row.name)
    editions = {
        str(row.id): AudioEdition(
            work_id=str(row.work_id),
            title=row.title,
            author=min(authors[str(row.work_id)], default=""),
            isbn=row.isbn_13 or "",
            audio_minutes=row.audio_minutes,
        )
        for row in session.execute(statements["editions"])
    }
    holdings = merge_repair.style_holdings(session, Entity.NARRATOR, narrators)
    fingerprints = merge_repair.style_fingerprints(session, Entity.NARRATOR) if holdings else {}
    return Catalog(narrators, links, editions, holdings, fingerprints)


def build_plan(session: Session, inputs: PlanInputs) -> Plan:
    """Plan from the database as this session sees it."""
    return plan_repair(load_catalog(session), inputs)


# Where each operation's tokens hold narrator ids (a `new:` narrator has no id yet).
_NARRATOR_POSITIONS = {
    CREATE_NARRATOR: (),
    REPOINT_LINK: (2, 3),
    DROP_LINK: (2, 3),
    STYLE_ROWS: (1,),
    MOVE_STYLE_TAGS: (1, 2),
    DROP_STYLE_TAGS: (1, 2),
    MERGE_NARRATOR: (1, 2),
    RENAME_NARRATOR: (1,),
    REMOVE_NARRATOR: (2,),
    ADD_NARRATOR: (2,),
    SET_AUDIO_MINUTES: (),
    RETIRE_ORPHAN: (1,),
}


def narrators_in(operations: Iterable[Token]) -> list[str]:
    """Every existing narrator id the operations name, sorted (the order locks are taken in)."""
    ids = {
        token[position]
        for token in operations
        for position in _NARRATOR_POSITIONS[token[0]]
        if position < len(token) and token[position] and not token[position].startswith(NEW)
    }
    return sorted(ids)


def _execute_one(session: Session, statement, what: str) -> None:
    changed = session.execute(statement.execution_options(synchronize_session=False)).rowcount
    if changed != 1:
        raise RepairRefusedError(f"{what} changed {changed} rows, not 1; rolled back, nothing was changed")


def _link_filter(edition: str, narrator: UUID):
    return (edition_narrators.c.edition_id == UUID(edition), edition_narrators.c.narrator_id == narrator)


def execute_plan(session: Session, plan: Plan) -> dict[str, int]:
    """Carry out a plan in the caller's transaction, in its order. The caller commits.

    Returns:
        How many of each operation ran.
    """
    created: dict[str, UUID] = {}
    for key, display in plan.creates:
        created[key] = uuid4()
        session.execute(insert(Narrator).values(id=created[key], name=display))

    def narrator(value: str) -> UUID:
        return created[value[len(NEW) :]] if value.startswith(NEW) else UUID(value)

    for token in plan.merge_links:
        operation, edition, loser, survivor = token
        if operation == DROP_LINK:
            _execute_one(session, delete(edition_narrators).where(*_link_filter(edition, UUID(loser))), str(token))
        else:
            _execute_one(
                session,
                update(edition_narrators).where(*_link_filter(edition, UUID(loser))).values(narrator_id=UUID(survivor)),
                str(token),
            )
    merge_repair.execute_style(session, Entity.NARRATOR, plan.style.merges, plan.style.ops)
    for token in plan.merges:
        _execute_one(session, delete(Narrator).where(Narrator.id == UUID(token[1])), str(token))
    # After the deletes: the new name's lower-case key may belong to a row deleted just above.
    for token in plan.renames:
        _, narrator_id, old_name, new_name = token
        _execute_one(
            session,
            update(Narrator).where(Narrator.id == UUID(narrator_id), Narrator.name == old_name).values(name=new_name),
            str(token),
        )
    for token in plan.removes:
        _execute_one(session, delete(edition_narrators).where(*_link_filter(token[1], UUID(token[2]))), str(token))
    for token in plan.adds:
        session.execute(insert(edition_narrators).values(edition_id=UUID(token[1]), narrator_id=narrator(token[2])))
    for token in plan.minutes:
        _execute_one(
            session,
            update(Edition)
            .where(Edition.id == UUID(token[1]), Edition.audio_minutes.is_(None))
            .values(audio_minutes=int(token[2])),
            str(token),
        )
    for token in plan.orphans:
        _execute_one(session, delete(Narrator).where(Narrator.id == UUID(token[1])), str(token))
    return plan.counts()


def apply_report(session: Session, report: Report) -> tuple[Plan, dict[str, int]]:
    """Apply exactly the reviewed operations, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Another apply of this tool or a style re-scout apply is running;
            the tables could not be locked in time; or the plan made now differs from the
            report (`DriftError`). Nothing was changed.
        legacy_styles.LegacyStyleRowsError: A narrator the plan deletes still has a row in a
            live legacy style table. Nothing was changed.
    """
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another narrator repair apply is running; nothing was changed")
    if not session.execute(NO_RESCOUT_RUNNING, {"namespace": RESCOUT_LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("a style re-scout apply is running against this database; nothing was changed")
    try:
        session.execute(LOCK_TABLES)
        if style_tag_merge.has_style_tables(session):
            # Lock, then plan, then write: a scout stored while this waits is seen by the plan.
            for narrator_id in narrators_in(report.operations):
                service.lock_entity(session, Entity.NARRATOR, UUID(narrator_id))
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error
    try:
        plan = build_plan(session, report.inputs)
    except PlanError as error:
        raise RepairRefusedError(f"the database has drifted from the report; nothing was changed: {error}") from error
    fresh, reviewed = set(plan.operations()), set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    deleted = [UUID(token[1]) for token in plan.merges + plan.orphans]
    legacy_styles.refuse_if_referenced(session, narrator_ids=deleted)
    return plan, execute_plan(session, plan)


# --- CLI ----------------------------------------------------------------------------------------------


def parse_approve_file(content: str) -> tuple[Approval, ...]:
    """``<edition_id> <class> <digest>`` per line, copied from the report's ``approve_line``."""
    items = []
    for line in input_lines(content):
        fields = line.split()
        if len(fields) != 3 or fields[1] not in APPROVABLE or not fields[2].isalnum():
            raise PlanError(
                f"approve line is not '<edition_id> <{'|'.join(APPROVABLE)}> <digest>' (copy the report's "
                f"approve_line): {line!r}"
            )
        items.append((canonical(fields[0], line), fields[1], fields[2].lower()))
    if len({edition for edition, _c, _d in items}) != len(items):
        raise PlanError("an edition is listed more than once in the approve file")
    return tuple(sorted(items))


def parse_exclude_file(content: str) -> tuple[str, ...]:
    """One narrator UUID per line; blank lines and # comments ignored."""
    ids = [canonical(line, f"exclude line {line!r}") for line in input_lines(content)]
    if len(set(ids)) != len(ids):
        raise PlanError("a narrator is listed more than once in the exclude file")
    return tuple(sorted(ids))


def format_summary(plan: Plan, database: str, hardcover_requests: int | None) -> str:
    """The dry run's printed summary: counts only."""
    summary = summarize(plan, hardcover_requests=hardcover_requests)
    lines = [
        "Narrator repair (GH #193, #236) - dry run (nothing was changed)",
        f"Database: {database}",
        f"Hardcover: {summary['hardcover_requests']} requests; answers {summary['hardcover_answers']}",
        f"Merge groups: {summary['merge_groups']} ({summary['narrators_merged']} narrators merged)",
        f"Editions filled: {summary['editions_filled']}  changed with approval: "
        f"{summary['editions_changed_with_approval']}  lengths filled: {summary['audio_minutes_filled']}",
        f"Narrators created: {summary['narrators_created']}  retired: {summary['narrators_retired']}",
        "Operations:",
    ]
    lines += [f"  {name}: {count}" for name, count in summary["by_operation"].items() if count]
    lines.append("Report only (not applied):")
    lines += [f"  {name}: {count}" for name, count in summary["report_only"].items()]
    return "\n".join(lines)


def _hardcover_scout():
    from agentic_librarian.scouts.metadata_scout import HardcoverScout

    scout = HardcoverScout()
    if not scout.api_key:
        raise RepairRefusedError("HARDCOVER_API_KEY is not set; the backfill cannot ask Hardcover")
    return scout


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    approve = parse_approve_file(read_text(args.approve, "approve file")) if args.approve else ()
    exclude = parse_exclude_file(read_text(args.exclude_narrators, "exclude file")) if args.exclude_narrators else ()
    survivors = tuple(sorted(canonical(value, "--survivor") for value in args.survivor or ()))
    where = location(args.report)
    database = database_label(db_manager.engine)
    scout = _hardcover_scout()
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        catalog = load_catalog(session)
        # The merges, and so the style rows they delete, do not depend on Hardcover: plan them
        # now and copy those rows in this snapshot, before the session closes.
        merge_only = plan_repair(catalog, PlanInputs(exclude_narrators=exclude, survivors=survivors))
        archive_rows = merge_repair.load_archive(
            session, Entity.NARRATOR, merge_only.archive_scope(), catalog.narrators
        )
        session.rollback()
    asked = dict(sorted(catalog.editions.items())[: args.limit] if args.limit else catalog.editions)
    answers, requests = ask_hardcover(asked, scout, interval=args.request_interval)
    failed = [answer for answer in answers if answer.status == FAILED]
    if len(failed) > args.allow_failed:
        raise RepairRefusedError(
            f"Hardcover failed for {len(failed)} of {len(answers)} editions ({requests} requests); no report was "
            f"written. First failure: {failed[0].detail}. Check HARDCOVER_API_KEY and Hardcover's status, then plan "
            "again (--allow-failed N plans anyway, listing them under report_only.hardcover_failed)."
        )
    if failed:
        print(
            f"WARNING: Hardcover failed for {len(failed)} editions; they are left alone (report_only.hardcover_failed)."
        )
    plan = plan_repair(
        catalog, PlanInputs(answers=answers, approve=approve, exclude_narrators=exclude, survivors=survivors)
    )
    if plan.archive_scope() != merge_only.archive_scope():  # pragma: no cover - a backfill never deletes style rows
        raise RepairRefusedError("the backfill changed which style rows are deleted; nothing was written")
    plan.archive_rows = archive_rows
    data = serialize_report(
        plan, generated_at=datetime.now(UTC).isoformat(), database=database, hardcover_requests=requests
    ).encode("utf-8")
    try:
        report_store.create(where, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, database, requests))
    print(f"Report written to: {where}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --require-report-sha256 <that SHA-256>"
    )


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    if not args.require_report_sha256:
        raise RepairRefusedError("--apply needs --require-report-sha256 <the approved report's SHA-256>")
    where = location(args.report)
    try:
        data = report_store.read(where)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {where}: {error}") from error
    sha = report_store.sha256(data)
    print(f"Report: {where}  SHA-256 {sha}")
    check_report_pin(sha, args.require_report_sha256, flag="--require-report-sha256")
    try:
        report = parse_report(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error
    target = database_label(db_manager.engine)
    print(f"Narrator repair - apply ({len(report.operations)} operations in the report)")
    print(f"Database: {target}")
    print(f"Report generated at {report.generated_at} against {report.database}")
    if report.database != target:
        if args.accept_report_database != report.database:
            raise RepairRefusedError(
                f"the report was generated against {report.database}, not {target}; nothing was changed. If that "
                f"is this database through another address, pass --accept-report-database '{report.database}'"
            )
        print(f"NOTE: applying a report generated against {report.database} (--accept-report-database).")
    with db_manager.get_session() as session:
        plan, counts = apply_report(session, report)
    print("APPLIED:")
    for name, count in counts.items():
        if count:
            print(f"  {name}: {count}")
    for token in plan.merges + plan.orphans:
        print(f"  deleted narrator {token[1]} ({token[0]})")


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #193/#236: merge name-variant narrators and backfill Hardcover's narrators and length onto "
        "audiobook editions. Dry run by default."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write the report; change nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Apply exactly the operations in --report.")
    parser.add_argument(
        "--report",
        required=True,
        help="A local path or gs://bucket/object. Dry run: the report to create (never overwritten). Apply: the "
        "reviewed report.",
    )
    parser.add_argument(
        "--approve",
        help="Dry run: file of '<edition_id> <fill_unverified|add|replace> <digest>' lines the owner approved, "
        "copied unchanged from the report's approve_line (local or gs://).",
    )
    parser.add_argument("--exclude-narrators", help="Dry run: file of narrator UUIDs never merged (local or gs://).")
    parser.add_argument(
        "--survivor",
        action="append",
        metavar="NARRATOR_ID",
        help="Dry run, repeatable: the row (and name) that survives its detected merge group.",
    )
    parser.add_argument(
        "--request-interval",
        type=float,
        default=DEFAULT_REQUEST_INTERVAL,
        help="Dry run: least seconds between two Hardcover requests (default 1).",
    )
    parser.add_argument("--limit", type=int, help="Dry run: ask Hardcover about only the first N editions (a trial).")
    parser.add_argument(
        "--allow-failed",
        type=int,
        default=0,
        help="Dry run: write the report even if Hardcover failed for up to N editions (default 0: any failure refuses).",
    )
    parser.add_argument(
        "--require-report-sha256",
        help="Apply (required): refuse unless the report's bytes have this SHA-256 (the dry run prints it).",
    )
    parser.add_argument(
        "--accept-report-database",
        help="Apply: the report's 'database' value, when that is this database reached another way.",
    )
    return parser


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
        if args.apply:
            if args.approve or args.exclude_narrators or args.survivor or args.limit or args.allow_failed:
                raise RepairRefusedError(
                    "--approve, --exclude-narrators, --survivor, --limit and --allow-failed are dry-run inputs; an "
                    "apply uses the ones recorded in the report"
                )
            _apply(db_manager, args)
        else:
            if args.require_report_sha256 or args.accept_report_database:
                raise RepairRefusedError("--require-report-sha256 and --accept-report-database are for --apply only")
            if args.request_interval < 0 or args.allow_failed < 0 or (args.limit is not None and args.limit < 1):
                raise RepairRefusedError("--request-interval and --allow-failed must be >= 0 and --limit >= 1")
            _dry_run(db_manager, args)
    except (RepairRefusedError, style_tag_merge.StyleMergeDriftError, legacy_styles.LegacyStyleRowsError) as refusal:
        print(f"REFUSED: {refusal}")
        return 1
    except DBAPIError as error:
        # A deadlock abort, a lock timeout mid-apply or a foreign key that still points at a
        # row: the session rolled the whole transaction back before this point.
        print(f"REFUSED: the database rejected the run and it was rolled back; nothing was changed: {error.orig}")
        return 1
    finally:
        db_manager.engine.dispose()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
