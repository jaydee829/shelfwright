"""Repair author credits that came from the wrong record or were stored joined (GH #203; ADR-082).

Three kinds of bad author data predate the #197 record guard and the #142 import fix, and
nothing cleaned them:

* **Combined credits**: one author row named "James Patterson & Candice Fox" or "James
  Patterson, David Ellis" (or "Casualfarmer, CasualFarmer"), style-scouted as one author.
* **Near-duplicate authors on one work**: "Edward Robertson" and "Edward W. Robertson" both
  linked to *What Lies Beyond*; "Grabrielle Zevin" beside "Gabrielle Zevin".
* **Contributors from another book**: *Tomorrow, and Tomorrow, and Tomorrow* also credits
  three comics creators.

What evidence is stored (checked 2026-12-13): none about where a contributor came from.
`work_contributors` is (work_id, author_id, role) with no source, timestamp or order; the
scout record a contributor came from was never kept (ADR-075); `works` has no creation time.
So the third class cannot be decided from the database. The dry run lists the best
structural signal as REPORT-ONLY candidates (a contributor whose only work in the catalog is
this one, on a work with other contributors, and not corroborated by a combined credit on the
same work) and the operator names the links that are wrong in a `--remove-links` file; the
plan then carries exactly those removals. #201's second source is what would make this
decidable later.

The first two classes are planned from structural facts (CLAUDE.md rule 7), never from a
comma alone:

* a row is a combined credit when `author_credit_names.credit_shape` splits it AND every part
  names an existing author row (case-insensitive, the key `uq_authors_name_lower` enforces).
  A duplicated credit ("X, X") whose one name has no row gets that row created; parts that
  match no row are created only with `--create-missing-authors`, only when at least one part
  matched and the rest are full names. Anything else is listed and left alone;
* two rows are near-duplicates only when both are linked to the SAME work and
  `author_credit_names.near_duplicate` says one person. The survivor is the row with more
  links. Left for the operator: a spelling difference with equal links, and a group where
  any two names are not near-duplicates of each other (two different initials). The
  survivor row never keeps an ALL-CAPS or oddly spaced name when a well-formed variant is in
  the group (`rename_author`); accents are not judged. `--survivor` lets the operator pick
  the row and name in a detected group (and settle a tied pair), never create a merge.

Every style row the apply deletes is copied in full into the report's `style_archive`
(owner rule: style data is test material and is never thrown out).

What happens to every row that references a retired or merged author (the FKs have no ON
DELETE action, so nothing is left to them):

    work_contributors          remove_link: deleted (operator-named links).
                               merge: re-pointed to the survivor, or deleted where the
                               survivor already holds that (work, role).
                               combined: one link per real author added where missing, then
                               the combined row's link deleted.
    author_styles (legacy)     merge: moved to the survivor, or deleted where it holds that
                               (style, attribute) already. combined / orphan: deleted.
    author_scouted_style_tags  merge: the house rule (`style_tag_merge`): the survivor keeps
    style_scout_records        its own; with none it takes the loser's tags and record;
                               otherwise the loser's are deleted. combined / orphan: deleted
                               (a combined credit's profile describes two people blended and
                               is never moved to either).
    author_style_tags (blend)  derived: deleted with the author; recomputed for every
                               surviving author whose works changed (survivors, real authors
                               of a split credit, authors who lost a link).
    authors                    the merged, combined and orphaned rows are deleted. An author
                               left with no work by this plan's link removals is an orphan.

Not touched, on purpose: work style tags and legacy work styles (they describe the book, not
who is credited), narrators (#203 is about authors), embeddings (no author row has one; the
vocabulary's and legacy styles' are per tag), `availability_cache` (keyed by a normalized
author string, no foreign key, expires in hours), `import_rows.raw_author` (the reader's own
input, kept as the audit log), chat text.

Plan -> report -> apply, as the other catalog repairs (CLAUDE.md rule 6):

* The dry run writes a JSON report (a local path or ``gs://bucket/object`` through
  `report_store`, never overwriting) with a readable section per class and the full list of
  operations. Every operation is tagged with what it does (``repoint_link`` vs
  ``drop_link`` on the same link are different operations); the list and the operator's
  inputs are hashed together.
* ``--apply --report`` refuses an edited report (hash), a report for another database, or
  any other bytes than ``--expect-report-sha256`` when given. In one transaction it takes
  this tool's lock, refuses while a style re-scout apply holds its lock, locks `authors`,
  `work_contributors` and `author_styles` against writers, takes every listed author's
  style lock, re-plans from the report's own inputs and refuses unless the operations are
  exactly the reviewed ones, both ways: a new link to a retired author, a near-duplicate
  that changed survivor, a scout stored since the report or a link that vanished is drift.
  Then it applies that plan. Any failure rolls the whole transaction back.

SCHEMA: runs against the schema at head (after `b8c9d0e1f2a3`). It is not a migration gate,
so there is no earlier schema it has to tolerate (CLAUDE.md rule 11). Every statement names
its columns; style rows are read and written only through `style_vocab/service.py` (via
`style_tag_merge`), their only writer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyle,
    AuthorStyleTag,
    Style,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store, style_tag_merge
from agentic_librarian.etl.author_credit_names import (
    COMBINED,
    SPELLING,
    credit_shape,
    full_name_shaped,
    name_key,
    near_duplicate,
    well_formed,
)
from agentic_librarian.etl.style_rescout import APPLY_LOCK_NAMESPACE as RESCOUT_LOCK_NAMESPACE
from agentic_librarian.etl.style_rescout import database_label
from agentic_librarian.etl.style_tag_merge import StyleMergeOp
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import DROP, MOVE, NOTHING, StyleHolding
from agentic_librarian.style_vocab.vocabulary import Entity

TOOL_NAME = "author-credit-repair-203"
FORMAT_VERSION = 2  # 2: `survivors` input, rename_author, the style archive
AUTHOR_ROLE = "Author"
NEW = "new:"  # an author the plan creates, named by its name key until it has an id

# Advisory-lock class of this tool's apply (72, 137, 163 and 173 are taken).
LOCK_NAMESPACE = 203
TOOL_LOCK = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('author-credit-repair-apply'))")
# The style re-scout apply's session lock, tried for this transaction: a re-scout scouts
# author rows, so the two never run at once.
NO_RESCOUT_RUNNING = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('style-rescout-apply'))")
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '10s'")
# Every writer of these waits until the apply commits; readers do not.
LOCK_TABLES = text("LOCK TABLE authors, work_contributors, author_styles IN SHARE ROW EXCLUSIVE MODE")
READ_ONLY_SNAPSHOT = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
TRANSACTION_READ_ONLY = text("SHOW transaction_read_only")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# Operation names, each a token's first element.
REMOVE_LINK = "remove_link"
REPOINT_LINK = "repoint_link"
DROP_LINK = "drop_link"
ADD_LINK = "add_link"
CREATE_AUTHOR = "create_author"
MOVE_LEGACY_STYLE = "move_legacy_style"
DROP_LEGACY_STYLE = "drop_legacy_style"
DELETE_LEGACY_STYLE = "delete_legacy_style"
STYLE_ROWS = "style_rows"
MOVE_STYLE_TAGS = "move_style_tags"
DROP_STYLE_TAGS = "drop_style_tags"
MERGE_AUTHOR = "merge_author"
RETIRE_COMBINED = "retire_combined"
RETIRE_ORPHAN = "retire_orphan"
RENAME_AUTHOR = "rename_author"
RECOMPUTE_PROFILE = "recompute_author_profile"
OPERATIONS = (
    REMOVE_LINK,
    REPOINT_LINK,
    DROP_LINK,
    ADD_LINK,
    CREATE_AUTHOR,
    MOVE_LEGACY_STYLE,
    DROP_LEGACY_STYLE,
    DELETE_LEGACY_STYLE,
    STYLE_ROWS,
    MOVE_STYLE_TAGS,
    DROP_STYLE_TAGS,
    MERGE_AUTHOR,
    RETIRE_COMBINED,
    RETIRE_ORPHAN,
    RENAME_AUTHOR,
    RECOMPUTE_PROFILE,
)

Link = tuple[str, str, str]  # (work_id, author_id, role)
Token = tuple[str, ...]


class RepairRefusedError(Exception):
    """Nothing was changed; the message says why."""


class PlanError(RepairRefusedError):
    """The operator's inputs cannot be planned (a link that does not exist, a removal that
    would leave a work with no author, inputs that contradict each other)."""


class ReportError(RepairRefusedError):
    """The report is not one this tool wrote, or it was edited."""


class DriftError(RepairRefusedError):
    """The database no longer gives the reviewed plan."""

    def __init__(self, added: Sequence[Token], gone: Sequence[Token]):
        self.added, self.gone = tuple(added), tuple(gone)
        lines = ["the database has drifted from the report; nothing was changed."]
        lines += [f"  now planned, not in the report: {list(token)}" for token in self.added]
        lines += [f"  in the report, no longer planned: {list(token)}" for token in self.gone]
        lines.append("Run a new dry run and review that report before applying.")
        super().__init__("\n".join(lines))


# --- what is read -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Catalog:
    """The rows the plan is made from, ids as canonical strings.

    Attributes:
        authors: Author id to name.
        links: Every work_contributors row.
        titles: Work id to title (for the reviewer only; never compared).
        legacy_styles: Author id to its author_styles (style_id, attribute_type) pairs.
        holdings: Author id to its style rows; absent means none.
        style_fingerprints: Author id to a digest of its scout record (when, how many
            attempts) and scouted tags (which, with provenance), so a re-scout that leaves
            the counts unchanged still changes the plan. The blend is left out: it is
            derived and always deleted or recomputed.
    """

    authors: Mapping[str, str]
    links: frozenset[Link]
    titles: Mapping[str, str] = field(default_factory=dict)
    legacy_styles: Mapping[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)
    holdings: Mapping[str, StyleHolding] = field(default_factory=dict)
    style_fingerprints: Mapping[str, str] = field(default_factory=dict)

    def holding(self, author_id: str) -> StyleHolding:
        return self.holdings.get(author_id, StyleHolding())


@dataclass(frozen=True)
class PlanInputs:
    """What the operator decided at dry-run time; recorded in the report and re-used by apply.

    Attributes:
        exclude_authors: Author ids never retired, merged, split or relinked.
        remove_links: Links the operator judged wrong, (work_id, author_id, role).
        create_missing_authors: Split a combined credit whose other parts have no row yet,
            creating them.
        survivors: Author ids the operator chose to survive their detected near-duplicate
            group, with their own name. Each must belong to a group the tool detected.
    """

    exclude_authors: tuple[str, ...] = ()
    remove_links: tuple[Link, ...] = ()
    create_missing_authors: bool = False
    survivors: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {
            "exclude_authors": list(self.exclude_authors),
            "remove_links": [list(link) for link in self.remove_links],
            "create_missing_authors": self.create_missing_authors,
            "survivors": list(self.survivors),
        }


@dataclass
class Plan:
    """Everything an apply does, in the order it does it, plus the reviewer's sections."""

    inputs: PlanInputs
    creates: list[tuple[str, str]] = field(default_factory=list)  # (name key, display name)
    link_ops: list[Token] = field(default_factory=list)
    legacy_ops: list[Token] = field(default_factory=list)
    style_rows: list[Token] = field(default_factory=list)
    # (survivor, [losers in order]) per merge group; (author, None) per plain delete.
    style_merges: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    style_ops: list[Token] = field(default_factory=list)
    deletes: list[Token] = field(default_factory=list)
    # (survivor, old name, new name): run after the deletes, which free the name's
    # lower-case key held by the merged row (uq_authors_name_lower).
    renames: list[Token] = field(default_factory=list)
    recompute: list[str] = field(default_factory=list)
    # What the style archive holds, decided with the plan (see `archive_scope`).
    archive: dict[str, list] = field(default_factory=dict)
    # The full rows of that scope, read by the dry run (`load_archive`); report only, not hashed.
    archive_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    sections: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    report_only: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    def operations(self) -> list[Token]:
        """Every operation as a tagged token, sorted: the reviewed set."""
        tokens = [(CREATE_AUTHOR, key, display) for key, display in self.creates]
        tokens += self.link_ops + self.legacy_ops + self.style_rows + self.style_ops + self.deletes + self.renames
        tokens += [(RECOMPUTE_PROFILE, author_id) for author_id in self.recompute]
        return sorted(tokens)

    def archive_scope(self) -> dict[str, list]:
        """Which style rows the apply deletes, so the dry run can copy them into the report.

        ``legacy_author_styles``: (author, style, attribute) of every legacy link deleted;
        ``scouted_style_tags``: authors whose scouted tags are dropped (a move keeps them);
        ``scout_records``: authors whose scout record is deleted, by a drop or because a
        move replaces the survivor's own; ``blended_profiles``: deleted authors with a blend.
        """
        return {name: sorted(items) for name, items in self.archive.items()}

    def counts(self) -> dict[str, int]:
        tally = Counter(token[0] for token in self.operations())
        return {name: tally.get(name, 0) for name in OPERATIONS}


# --- planning (pure) --------------------------------------------------------------------------------


def _canonical(value: object, what: str) -> str:
    try:
        canonical = str(UUID(str(value)))
    except ValueError as error:
        raise PlanError(f"{what} is not a UUID: {value!r}") from error
    return canonical


class _Merges:
    """Union-find over author ids."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, item: str) -> str:
        self.parent.setdefault(item, item)
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, a: str, b: str) -> None:
        root_a, root_b = self.find(a), self.find(b)
        if root_a != root_b:
            self.parent[max(root_a, root_b)] = min(root_a, root_b)


def _work_refs(catalog: Catalog, links: Iterable[Link]) -> list[dict[str, str]]:
    return [
        {"work_id": work, "title": catalog.titles.get(work, ""), "role": role} for work, _author, role in sorted(links)
    ]


def _validate_inputs(catalog: Catalog, inputs: PlanInputs) -> None:
    for author_id in inputs.exclude_authors:
        if author_id not in catalog.authors:
            raise PlanError(f"excluded author {author_id} does not exist")
    if len(set(inputs.remove_links)) != len(inputs.remove_links):
        raise PlanError("a link is listed more than once in the removals")
    if len(set(inputs.survivors)) != len(inputs.survivors):
        raise PlanError("a survivor is listed more than once")
    for author_id in inputs.survivors:
        if author_id not in catalog.authors:
            raise PlanError(f"survivor {author_id} does not exist")
    for link in inputs.remove_links:
        if link not in catalog.links:
            raise PlanError(f"cannot remove {list(link)}: no such work_contributors row")
        if link[1] in inputs.exclude_authors:
            raise PlanError(f"cannot remove {list(link)}: its author is excluded")


def plan_repair(catalog: Catalog, inputs: PlanInputs) -> Plan:
    """Decide every operation. Pure: the same catalog and inputs always give the same plan.

    Args:
        catalog: The rows as they are.
        inputs: The operator's decisions.

    Returns:
        The plan.

    Raises:
        PlanError: The inputs name rows that do not exist, contradict each other or would
            leave a work with no author.
    """
    _validate_inputs(catalog, inputs)
    plan = Plan(inputs=inputs)
    excluded = set(inputs.exclude_authors)
    removals = set(inputs.remove_links)
    # Built in id order so a (theoretical) key shared by two rows resolves the same way on
    # every run; a plan that differed between dry run and apply would read as drift.
    by_key: dict[str, str] = {}
    for author_id in sorted(catalog.authors):
        by_key.setdefault(name_key(catalog.authors[author_id]), author_id)
    kept_links = catalog.links - removals
    links_of: dict[str, set[Link]] = defaultdict(set)
    authors_on: dict[str, set[str]] = defaultdict(set)
    for link in kept_links:
        links_of[link[1]].add(link)
        authors_on[link[0]].add(link[1])

    report_only: dict[str, list[dict[str, Any]]] = {
        "combined_credit_partial": [],
        "combined_credit_excluded": [],
        "near_duplicate_needs_decision": [],
        "contributor_review": [],
        "separator_names_left_alone": [],
    }

    # 1. Combined credits.
    shapes = {author_id: credit_shape(name) for author_id, name in catalog.authors.items()}
    combined_targets: dict[str, list[tuple[str, str, str | None]]] = {}  # id -> [(part, key, target id)]
    create_display: dict[str, str] = {}
    for author_id in sorted(catalog.authors, key=lambda a: (name_key(catalog.authors[a]), a)):
        shape, name = shapes[author_id], catalog.authors[author_id]
        if shape.kind != COMBINED:
            if shape.kind != "single":
                report_only["separator_names_left_alone"].append(
                    {"author_id": author_id, "name": name, "reason": shape.kind}
                )
            continue
        parts: list[tuple[str, str, str | None]] = []
        for part in shape.parts:
            key = name_key(part)
            if any(existing_key == key for _p, existing_key, _t in parts):
                continue
            target = by_key.get(key)
            parts.append((part, key, target if target != author_id else None))
        missing = [part for part, _key, target in parts if target is None]
        matched = [target for _part, _key, target in parts if target is not None]
        entry = {"author_id": author_id, "name": name, "parts": [part for part, _k, _t in parts]}
        if missing and not shape.duplicated:
            creatable = inputs.create_missing_authors and matched and all(full_name_shaped(p) for p in missing)
            if not creatable:
                if matched:
                    report_only["combined_credit_partial"].append({**entry, "parts_without_a_row": missing})
                else:
                    report_only["separator_names_left_alone"].append(
                        {"author_id": author_id, "name": name, "reason": "parts_match_no_author"}
                    )
                continue
        if author_id in excluded or any(target in excluded for target in matched):
            report_only["combined_credit_excluded"].append(entry)
            continue
        combined_targets[author_id] = parts
        for part, key, target in parts:
            if target is None:
                create_display.setdefault(key, part)
    # A part never names a combined row (a part holds no separator), but a target must never
    # be retired by the same plan.
    for author_id, parts in list(combined_targets.items()):
        if any(target in combined_targets for _p, _k, target in parts):
            report_only["combined_credit_excluded"].append(
                {"author_id": author_id, "name": catalog.authors[author_id], "parts": [p for p, _k, _t in parts]}
            )
            del combined_targets[author_id]

    # 2. Near-duplicates on one work, among rows that are neither combined nor excluded.
    merges = _Merges()
    edges: dict[tuple[str, str], str] = {}
    for work in sorted(authors_on):
        # Every combined-shaped row stays out, split or not: two joined credits are not one person.
        candidates = sorted(a for a in authors_on[work] if shapes[a].kind != COMBINED and a not in excluded)
        for index, first in enumerate(candidates):
            for second in candidates[index + 1 :]:
                basis = near_duplicate(catalog.authors[first], catalog.authors[second])
                if basis:
                    edges[(first, second)] = basis
                    merges.union(first, second)
    groups: dict[str, list[str]] = defaultdict(list)
    for first, second in edges:
        for member in (first, second):
            root = merges.find(member)
            if member not in groups[root]:
                groups[root].append(member)

    def basis_between(a: str, b: str) -> str | None:
        return edges.get((min(a, b), max(a, b))) or near_duplicate(catalog.authors[a], catalog.authors[b])

    survivor_of: dict[str, str] = {}
    merge_groups: list[tuple[str, list[tuple[str, str]]]] = []
    chosen = set(inputs.survivors)
    used_choices: set[str] = set()
    survivor_info: dict[str, dict[str, str]] = {}  # survivor -> {"chosen_by", "name_after"}

    def rank(a: str) -> tuple:
        # More links, then a display name with no comma ("Edward Robertson", not
        # "Robertson, Edward"), then the fuller name (more initials), then the id.
        name = catalog.authors[a]
        return (-len(links_of[a]), "," in name, -len(name.split()), -len(name), a)

    for members in sorted((sorted(m) for m in groups.values()), key=lambda m: m[0]):
        # Every pair must read as one person, not only each loser against the survivor:
        # "Edward W." and "Edward Q." both match a bare "Edward Robertson" and are two people.
        conflicting = any(
            basis_between(first, second) is None
            for index, first in enumerate(members)
            for second in members[index + 1 :]
        )
        picked = sorted(chosen & set(members))
        if len(picked) > 1:
            raise PlanError(f"more than one survivor chosen in one near-duplicate group: {', '.join(picked)}")
        if picked and conflicting:
            raise PlanError(
                f"survivor {picked[0]} is in a group whose names are not near-duplicates of each other "
                f"({', '.join(repr(catalog.authors[a]) for a in members)}); exclude the other person with "
                "--exclude-authors and plan again"
            )
        used_choices.update(picked)
        ranked = sorted(members, key=rank)
        survivor = picked[0] if picked else ranked[0]
        losers = sorted(a for a in members if a != survivor)
        bases = {loser: basis_between(survivor, loser) for loser in losers}
        tied_spelling = not picked and any(
            len(links_of[loser]) == len(links_of[survivor]) and bases[loser] == SPELLING for loser in losers
        )
        if tied_spelling or conflicting:
            report_only["near_duplicate_needs_decision"].append(
                {
                    "authors": [
                        {"author_id": a, "name": catalog.authors[a], "links": len(links_of[a])} for a in members
                    ],
                    "reason": "spelling differs and the link counts tie (choose one with --survivor)"
                    if tied_spelling
                    else "two of these names are not near-duplicates of each other",
                }
            )
            continue
        name_after = catalog.authors[survivor]
        if not picked and not well_formed(name_after):
            # Keep the better-linked row, but not an ALL-CAPS or oddly spaced name when a
            # well-formed variant of it is in the group.
            better = sorted((a for a in losers if well_formed(catalog.authors[a])), key=rank)
            if better:
                name_after = catalog.authors[better[0]]
                plan.renames.append((RENAME_AUTHOR, survivor, catalog.authors[survivor], name_after))
        survivor_info[survivor] = {"chosen_by": "operator" if picked else "links", "name_after": name_after}
        merge_groups.append((survivor, [(loser, bases[loser]) for loser in losers]))
        for loser in losers:
            survivor_of[loser] = survivor

    for author_id in sorted(chosen - used_choices):
        raise PlanError(
            f"survivor {author_id} ({catalog.authors[author_id]!r}) is in no detected near-duplicate group; "
            "--survivor only chooses within a group the tool found"
        )

    def resolve(author_id: str) -> str:
        return survivor_of.get(author_id, author_id)

    # 3. Links, simulated in exactly the order apply runs them.
    current = set(catalog.links)

    def add(link: Link, why: str) -> None:
        if link in removals:
            raise PlanError(
                f"conflicting inputs: {list(link)} is listed for removal, but {why} would link it again. "
                "Exclude one of the authors or drop the removal."
            )
        current.add(link)

    for link in sorted(removals):
        plan.link_ops.append((REMOVE_LINK, *link))
        current.discard(link)
    for survivor, losers in merge_groups:
        for loser, _basis in losers:
            for work, _author, role in sorted(link for link in current if link[1] == loser):
                current.discard((work, loser, role))
                if (work, survivor, role) in current:
                    plan.link_ops.append((DROP_LINK, work, loser, role))
                else:
                    plan.link_ops.append((REPOINT_LINK, work, loser, survivor, role))
                    add(
                        (work, survivor, role), f"merging {catalog.authors[loser]!r} into {catalog.authors[survivor]!r}"
                    )
    resolved_targets: dict[str, list[str]] = {}
    for author_id in sorted(combined_targets):
        targets: list[str] = []
        for _part, key, target in combined_targets[author_id]:
            final = resolve(target) if target is not None else NEW + key
            if final not in targets:
                targets.append(final)
        resolved_targets[author_id] = targets
        for work, _author, role in sorted(link for link in current if link[1] == author_id):
            for target in targets:
                if (work, target, role) not in current:
                    plan.link_ops.append((ADD_LINK, work, target, role))
                    add((work, target, role), f"splitting {catalog.authors[author_id]!r}")
            plan.link_ops.append((DROP_LINK, work, author_id, role))
            current.discard((work, author_id, role))

    merged = {loser for _s, losers in merge_groups for loser, _b in losers}
    retired = set(combined_targets) | merged
    removal_authors = {link[1] for link in removals}
    still_linked = {link[1] for link in current}
    orphans = sorted(a for a in removal_authors if a not in retired and a not in still_linked)

    # 4. No work may lose its last contributor or its last Author credit.
    before_any = {link[0] for link in catalog.links}
    before_author = {link[0] for link in catalog.links if link[2] == AUTHOR_ROLE}
    after_any = {link[0] for link in current}
    after_author = {link[0] for link in current if link[2] == AUTHOR_ROLE}
    for work in sorted((before_any - after_any) | (before_author - after_author)):
        raise PlanError(
            f"the removals would leave work {work} ({catalog.titles.get(work, '')!r}) with no "
            f"{'contributor' if work not in after_any else 'Author credit'}; nothing was planned"
        )

    # 5. Created authors.
    used_new = sorted({t[len(NEW) :] for targets in resolved_targets.values() for t in targets if t.startswith(NEW)})
    plan.creates = [(key, create_display[key]) for key in used_new]

    # 6. Legacy styles, style rows, deletes; and which deleted style rows the report archives.
    archive: dict[str, list] = {
        "legacy_author_styles": [],
        "scouted_style_tags": [],
        "scout_records": [],
        "blended_profiles": [],
    }

    def archive_dropped(author_id: str, holding: StyleHolding) -> None:
        if holding.links:
            archive["scouted_style_tags"].append(author_id)
        if holding.record_outcome is not None:
            archive["scout_records"].append(author_id)

    for survivor, losers in merge_groups:
        kept = set(catalog.legacy_styles.get(survivor, ()))
        holding = catalog.holding(survivor)
        # Whose scout record sits on the survivor now: a move deletes it before taking the loser's.
        record_owner = survivor if holding.record_outcome is not None else None
        # The survivor's own scout is snapshotted too: a move deletes its record first, so a
        # scout stored on it since the report must change the plan (Codex review, PR #217).
        _add_style_rows(plan, survivor, holding, catalog.style_fingerprints.get(survivor, ""))
        for loser, _basis in losers:
            for style_id, attribute in sorted(catalog.legacy_styles.get(loser, ())):
                if (style_id, attribute) in kept:
                    plan.legacy_ops.append((DROP_LEGACY_STYLE, loser, style_id, attribute))
                    archive["legacy_author_styles"].append((loser, style_id, attribute))
                else:
                    plan.legacy_ops.append((MOVE_LEGACY_STYLE, loser, survivor, style_id, attribute))
                    kept.add((style_id, attribute))
            loser_holding = catalog.holding(loser)
            _add_style_rows(plan, loser, loser_holding, catalog.style_fingerprints.get(loser, ""))
            operation = service.style_merge_operation(holding, loser_holding)
            if operation == MOVE:
                plan.style_ops.append((MOVE_STYLE_TAGS, loser, survivor))
                if record_owner is not None:
                    archive["scout_records"].append(record_owner)
                record_owner = loser if loser_holding.record_outcome is not None else None
                holding = StyleHolding(loser_holding.links, loser_holding.record_outcome, holding.profile_links)
            elif operation == DROP:
                plan.style_ops.append((DROP_STYLE_TAGS, loser, survivor))
                archive_dropped(loser, loser_holding)
            if loser_holding.profile_links:
                archive["blended_profiles"].append(loser)
            plan.deletes.append((MERGE_AUTHOR, loser, survivor))
        plan.style_merges.append((survivor, tuple(loser for loser, _b in losers)))
    for author_id, operation in [(a, RETIRE_COMBINED) for a in sorted(combined_targets)] + [
        (a, RETIRE_ORPHAN) for a in orphans
    ]:
        for style_id, attribute in sorted(catalog.legacy_styles.get(author_id, ())):
            plan.legacy_ops.append((DELETE_LEGACY_STYLE, author_id, style_id, attribute))
            archive["legacy_author_styles"].append((author_id, style_id, attribute))
        holding = catalog.holding(author_id)
        _add_style_rows(plan, author_id, holding, catalog.style_fingerprints.get(author_id, ""))
        if not holding.empty:
            plan.style_ops.append((DROP_STYLE_TAGS, author_id, ""))
            archive_dropped(author_id, holding)
            if holding.profile_links:
                archive["blended_profiles"].append(author_id)
        plan.style_merges.append((author_id, ()))
        plan.deletes.append((operation, author_id))

    plan.archive = archive

    # 7. Blends to recompute: every surviving author whose works changed.
    recompute = {survivor for survivor, _l in merge_groups}
    recompute |= {t for targets in resolved_targets.values() for t in targets}
    recompute |= removal_authors
    plan.recompute = sorted(recompute - retired - set(orphans))

    # 8. The reviewer's sections.
    def part_json(part: str, key: str, target: str | None) -> dict[str, Any]:
        if target is None:
            return {"part": part, "author_id": None, "author_name": create_display[key], "created": True}
        final = resolve(target)
        return {"part": part, "author_id": final, "author_name": catalog.authors[final], "created": False}

    plan.sections = {
        "combined_credits": [
            {
                "author_id": author_id,
                "name": catalog.authors[author_id],
                "parts": [part_json(*part) for part in combined_targets[author_id]],
                "works": _work_refs(catalog, (link for link in kept_links if link[1] == author_id)),
                "legacy_styles": len(catalog.legacy_styles.get(author_id, ())),
                "style_rows": _holding_json(catalog.holding(author_id)),
            }
            for author_id in sorted(combined_targets)
        ],
        "near_duplicates": [
            {
                "survivor": {
                    "author_id": survivor,
                    "name": catalog.authors[survivor],
                    "name_after": survivor_info[survivor]["name_after"],
                    "chosen_by": survivor_info[survivor]["chosen_by"],
                    "works": _work_refs(catalog, links_of[survivor]),
                },
                "merged": [
                    {
                        "author_id": loser,
                        "name": catalog.authors[loser],
                        "basis": basis,
                        "works": _work_refs(catalog, links_of[loser]),
                        "legacy_styles": len(catalog.legacy_styles.get(loser, ())),
                        "style_rows": _holding_json(catalog.holding(loser)),
                    }
                    for loser, basis in losers
                ],
            }
            for survivor, losers in merge_groups
        ],
        "link_removals": [
            {
                "work_id": work,
                "title": catalog.titles.get(work, ""),
                "author_id": author_id,
                "name": catalog.authors[author_id],
                "role": role,
                "author_retired": author_id in orphans,
            }
            for work, author_id, role in sorted(removals)
        ],
        "orphans_retired": [
            {
                "author_id": author_id,
                "name": catalog.authors[author_id],
                "legacy_styles": len(catalog.legacy_styles.get(author_id, ())),
                "style_rows": _holding_json(catalog.holding(author_id)),
            }
            for author_id in orphans
        ],
    }
    report_only["contributor_review"] = _contributor_review(catalog, kept_links, combined_targets, survivor_of, shapes)
    plan.report_only = report_only
    return plan


def _add_style_rows(plan: Plan, author_id: str, holding: StyleHolding, fingerprint: str) -> None:
    if not holding.empty:
        plan.style_rows.append(
            (
                STYLE_ROWS,
                author_id,
                str(holding.links),
                holding.record_outcome or "",
                str(holding.profile_links),
                fingerprint,
            )
        )


def _holding_json(holding: StyleHolding) -> dict[str, Any]:
    return {
        "scouted_tag_links": holding.links,
        "scout_record": holding.record_outcome,
        "blended_profile_links": holding.profile_links,
    }


def _contributor_review(
    catalog: Catalog,
    kept_links: frozenset[Link] | set[Link],
    combined: Mapping[str, Any],
    merged: Mapping[str, str],
    shapes: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """REPORT ONLY. Contributors whose only work in the catalog is this one, on a work with
    other contributors, not named as a part of a combined credit on the same work (which
    corroborates them) and not in this plan already. The operator decides; a link judged
    wrong goes into a ``--remove-links`` file (its ``remove_line``)."""
    works_of: dict[str, set[str]] = defaultdict(set)
    authors_on: dict[str, set[str]] = defaultdict(set)
    for work, author_id, _role in kept_links:
        works_of[author_id].add(work)
        authors_on[work].add(author_id)
    corroborated: dict[str, set[str]] = defaultdict(set)  # work -> part keys of combined credits on it
    for author_id, shape in shapes.items():
        if shape.kind == COMBINED:
            for work in works_of.get(author_id, ()):
                corroborated[work] |= {name_key(part) for part in shape.parts}
    out = []
    for work, author_id, role in sorted(kept_links):
        # A combined-shaped row is its own class (split, or listed as partial), not a review item.
        if author_id in combined or author_id in merged or shapes[author_id].kind == COMBINED:
            continue
        if len(works_of[author_id]) != 1:
            continue
        others = sorted(a for a in authors_on[work] if a != author_id)
        if not others or name_key(catalog.authors[author_id]) in corroborated[work]:
            continue
        out.append(
            {
                "work_id": work,
                "title": catalog.titles.get(work, ""),
                "author_id": author_id,
                "name": catalog.authors[author_id],
                "role": role,
                "other_contributors": [catalog.authors[a] for a in others],
                "remove_line": f"{work} {author_id} {role}",
            }
        )
    return out


# --- report -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Report:
    """The reviewed artifact, as read back for an apply."""

    generated_at: str
    database: str
    inputs: PlanInputs
    operations: tuple[Token, ...]


def plan_sha256(inputs: PlanInputs, operations: Sequence[Token]) -> str:
    """SHA-256 over the inputs and the sorted operation tokens: what an apply consumes."""
    canonical = json.dumps(
        {"inputs": inputs.to_json(), "operations": [list(token) for token in sorted(operations)]},
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def summarize(plan: Plan) -> dict[str, Any]:
    """The counts a report states and a test checks against the database."""
    counts = plan.counts()
    return {
        "combined_credits": len(plan.sections.get("combined_credits", [])),
        "near_duplicate_groups": len(plan.sections.get("near_duplicates", [])),
        "link_removals": len(plan.sections.get("link_removals", [])),
        "orphans_retired": len(plan.sections.get("orphans_retired", [])),
        "authors_created": counts[CREATE_AUTHOR],
        "authors_deleted": counts[MERGE_AUTHOR] + counts[RETIRE_COMBINED] + counts[RETIRE_ORPHAN],
        "authors_renamed": counts[RENAME_AUTHOR],
        "operations": len(plan.operations()),
        "by_operation": counts,
        "report_only": {name: len(items) for name, items in plan.report_only.items()},
        "style_archive": {name: len(rows) for name, rows in plan.archive_rows.items()},
    }


def serialize_report(plan: Plan, *, generated_at: str, database: str) -> str:
    """Render the report an operator reviews and ``--apply`` reads back."""
    operations = plan.operations()
    payload = {
        "tool": TOOL_NAME,
        "format_version": FORMAT_VERSION,
        "generated_at": generated_at,
        "database": database,
        "inputs": plan.inputs.to_json(),
        "summary": summarize(plan),
        **plan.sections,
        "report_only": plan.report_only,
        # Owner rule: style data is test material and is never thrown out. Every style row the
        # apply deletes is copied here in full; it is not part of the hash.
        "style_archive": plan.archive_rows,
        "plan_sha256": plan_sha256(plan.inputs, operations),
        "operations": [list(token) for token in operations],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _link(value: object, what: str) -> Link:
    if not (isinstance(value, list) and len(value) == 3 and all(isinstance(v, str) for v in value)):
        raise ReportError(f"{what} is not [work_id, author_id, role]")
    return (_canonical(value[0], what), _canonical(value[1], what), value[2])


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
        raise ReportError(f"the file is not an author-credit repair report (expected tool {TOOL_NAME!r})")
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
    raw_inputs = payload["inputs"]
    try:
        excluded = raw_inputs.get("exclude_authors")
        links = raw_inputs.get("remove_links")
        create = raw_inputs.get("create_missing_authors")
        survivors = raw_inputs.get("survivors")
        if not all(isinstance(v, list) for v in (excluded, links, survivors)) or not isinstance(create, bool):
            raise ReportError("the report's inputs are malformed")
        inputs = PlanInputs(
            exclude_authors=tuple(_canonical(a, "an excluded author") for a in excluded),
            remove_links=tuple(_link(link, "a removed link") for link in links),
            create_missing_authors=create,
            survivors=tuple(_canonical(a, "a survivor") for a in survivors),
        )
    except PlanError as error:
        raise ReportError(str(error)) from error
    operations = []
    for index, raw in enumerate(payload["operations"]):
        if not (isinstance(raw, list) and raw and all(isinstance(v, str) for v in raw)) or raw[0] not in OPERATIONS:
            raise ReportError(f"operation {index} is malformed: {raw!r}")
        operations.append(tuple(raw))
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
        "authors": select(Author.id, Author.name),
        "links": select(WorkContributor.work_id, WorkContributor.author_id, WorkContributor.role),
        "titles": select(Work.id, Work.title),
        "legacy_styles": select(AuthorStyle.author_id, AuthorStyle.style_id, AuthorStyle.attribute_type),
    }


def style_fingerprint_statements() -> dict[str, Any]:
    """What a scout of an author leaves, for the fingerprint; every one names its columns."""
    return {
        "records": select(
            StyleScoutRecord.author_id,
            StyleScoutRecord.scouted_at,
            StyleScoutRecord.attempts,
            StyleScoutRecord.last_failed_at,
        ).where(StyleScoutRecord.author_id.is_not(None)),
        "tags": select(
            AuthorScoutedStyleTag.author_id,
            AuthorScoutedStyleTag.vocabulary_id,
            AuthorScoutedStyleTag.provenance,
            AuthorScoutedStyleTag.scouted_at,
        ),
    }


def _style_fingerprints(session: Session) -> dict[str, str]:
    statements = style_fingerprint_statements()
    parts: dict[str, list[list[str]]] = defaultdict(list)
    for row in session.execute(statements["records"]):
        parts[str(row.author_id)].append(["record", str(row.scouted_at), str(row.attempts), str(row.last_failed_at)])
    for row in session.execute(statements["tags"]):
        parts[str(row.author_id)].append(["tag", str(row.vocabulary_id), row.provenance, str(row.scouted_at)])
    return {
        author_id: hashlib.sha256(json.dumps(sorted(items)).encode("utf-8")).hexdigest()[:16]
        for author_id, items in parts.items()
    }


def load_catalog(session: Session) -> Catalog:
    """Read the rows a plan is made from."""
    statements = catalog_statements()
    authors = {str(row.id): row.name for row in session.execute(statements["authors"])}
    links = frozenset((str(row.work_id), str(row.author_id), row.role) for row in session.execute(statements["links"]))
    titles = {str(row.id): row.title for row in session.execute(statements["titles"])}
    legacy: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for row in session.execute(statements["legacy_styles"]):
        legacy[str(row.author_id)].append((str(row.style_id), row.attribute_type))
    holdings: dict[str, StyleHolding] = {}
    fingerprints: dict[str, str] = {}
    if authors and style_tag_merge.has_style_tables(session):
        found = service.style_holdings(session, Entity.AUTHOR, [UUID(a) for a in authors])
        holdings = {str(author_id): holding for author_id, holding in found.items() if not holding.empty}
        fingerprints = _style_fingerprints(session)
    return Catalog(
        authors=authors,
        links=links,
        titles=titles,
        legacy_styles={author_id: tuple(sorted(pairs)) for author_id, pairs in legacy.items()},
        holdings=holdings,
        style_fingerprints=fingerprints,
    )


def build_plan(session: Session, inputs: PlanInputs) -> Plan:
    """Plan from the database as this session sees it."""
    return plan_repair(load_catalog(session), inputs)


_RECORD_ARCHIVE_COLUMNS = (
    "id",
    "author_id",
    "scouted_at",
    "outcome",
    "outcome_reason",
    "search_fired",
    "search_queries",
    "research_attempts",
    "source_count",
    "verified",
    "memory_gate",
    "memory_gate_reason",
    "evidence_fields",
    "memory_fields",
    "empty_fields",
    "thin",
    "research_note",
    "attempts",
    "last_failed_at",
    "last_failure_reason",
    "prompt_versions",
)


def archive_statements(author_ids: Sequence[UUID]) -> dict[str, Any]:
    """The reads that copy deleted style rows into the report; every one names its columns."""
    return {
        "legacy_author_styles": select(
            AuthorStyle.author_id,
            AuthorStyle.style_id,
            AuthorStyle.attribute_type,
            Style.name.label("style_name"),
            Style.category,
            Style.description,
        )
        .join(Style, Style.id == AuthorStyle.style_id)
        .where(AuthorStyle.author_id.in_(author_ids)),
        "scouted_style_tags": select(
            AuthorScoutedStyleTag.author_id,
            AuthorScoutedStyleTag.vocabulary_id,
            AuthorScoutedStyleTag.entity,
            AuthorScoutedStyleTag.field,
            AuthorScoutedStyleTag.kind,
            StyleVocabularyTag.name.label("tag_name"),
            StyleVocabularyTag.status,
            AuthorScoutedStyleTag.provenance,
            AuthorScoutedStyleTag.scouted_at,
        )
        .join(StyleVocabularyTag, StyleVocabularyTag.id == AuthorScoutedStyleTag.vocabulary_id)
        .where(AuthorScoutedStyleTag.author_id.in_(author_ids)),
        "scout_records": select(*(getattr(StyleScoutRecord, name) for name in _RECORD_ARCHIVE_COLUMNS)).where(
            StyleScoutRecord.author_id.in_(author_ids)
        ),
        "blended_profiles": select(
            AuthorStyleTag.author_id,
            AuthorStyleTag.vocabulary_id,
            AuthorStyleTag.entity,
            AuthorStyleTag.field,
            AuthorStyleTag.kind,
            StyleVocabularyTag.name.label("tag_name"),
            StyleVocabularyTag.status,
            AuthorStyleTag.computed_at,
        )
        .join(StyleVocabularyTag, StyleVocabularyTag.id == AuthorStyleTag.vocabulary_id)
        .where(AuthorStyleTag.author_id.in_(author_ids)),
    }


def _plain(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def load_archive(session: Session, plan: Plan, authors: Mapping[str, str]) -> dict[str, list[dict[str, Any]]]:
    """Copy, in full, every style row the plan's apply deletes (its `archive_scope`).

    Read in the dry run's own snapshot, so the copy is of exactly the rows the plan saw.
    """
    scope = plan.archive_scope()
    out: dict[str, list[dict[str, Any]]] = {name: [] for name in scope}
    if not style_tag_merge.has_style_tables(session):
        scope = {**scope, "scouted_style_tags": [], "scout_records": [], "blended_profiles": []}
    wanted_legacy = set(scope["legacy_author_styles"])
    owners = {
        "legacy_author_styles": sorted({author_id for author_id, _s, _a in wanted_legacy}),
        "scouted_style_tags": scope["scouted_style_tags"],
        "scout_records": scope["scout_records"],
        "blended_profiles": scope["blended_profiles"],
    }
    for name, author_ids in owners.items():
        if not author_ids:
            continue
        statement = archive_statements([UUID(a) for a in author_ids])[name]
        for row in session.execute(statement).mappings():
            item = {key: _plain(value) for key, value in row.items()}
            if (
                name == "legacy_author_styles"
                and (
                    item["author_id"],
                    item["style_id"],
                    item["attribute_type"],
                )
                not in wanted_legacy
            ):
                continue  # moved to the survivor, not deleted
            item["author_name"] = authors.get(item["author_id"], "")
            out[name].append(item)
        out[name].sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))
    return out


# Where each operation's tokens hold author ids (a `new:` author has no id yet).
_AUTHOR_POSITIONS = {
    REMOVE_LINK: (2,),
    DROP_LINK: (2,),
    REPOINT_LINK: (2, 3),
    ADD_LINK: (2,),
    CREATE_AUTHOR: (),
    MOVE_LEGACY_STYLE: (1, 2),
    DROP_LEGACY_STYLE: (1,),
    DELETE_LEGACY_STYLE: (1,),
    STYLE_ROWS: (1,),
    MOVE_STYLE_TAGS: (1, 2),
    DROP_STYLE_TAGS: (1, 2),
    MERGE_AUTHOR: (1, 2),
    RETIRE_COMBINED: (1,),
    RETIRE_ORPHAN: (1,),
    RENAME_AUTHOR: (1,),
    RECOMPUTE_PROFILE: (1,),
}


def authors_in(operations: Iterable[Token]) -> list[str]:
    """Every existing author id the operations name, sorted (the order locks are taken in)."""
    ids = {
        token[position]
        for token in operations
        for position in _AUTHOR_POSITIONS[token[0]]
        if position < len(token) and token[position] and not token[position].startswith(NEW)
    }
    return sorted(ids)


def _id(value: str, created: Mapping[str, UUID]) -> UUID:
    return created[value[len(NEW) :]] if value.startswith(NEW) else UUID(value)


def _execute_one(session: Session, statement, what: str) -> None:
    changed = session.execute(statement.execution_options(synchronize_session=False)).rowcount
    if changed != 1:
        raise RepairRefusedError(f"{what} changed {changed} rows, not 1; rolled back, nothing was changed")


def _link_filter(work: str, author: UUID, role: str):
    return (
        WorkContributor.work_id == UUID(work),
        WorkContributor.author_id == author,
        WorkContributor.role == role,
    )


def execute_plan(session: Session, plan: Plan) -> dict[str, int]:
    """Carry out a plan in the caller's transaction, in its order. The caller commits.

    Returns:
        How many of each operation ran, plus ``authors_recomputed``.
    """
    created: dict[str, UUID] = {}
    for key, display in plan.creates:
        new_id = uuid4()
        session.execute(insert(Author).values(id=new_id, name=display))
        created[key] = new_id
    for token in plan.link_ops:
        operation = token[0]
        if operation in (REMOVE_LINK, DROP_LINK):
            _, work, author, role = token
            _execute_one(session, delete(WorkContributor).where(*_link_filter(work, UUID(author), role)), str(token))
        elif operation == REPOINT_LINK:
            _, work, loser, survivor, role = token
            _execute_one(
                session,
                update(WorkContributor)
                .where(*_link_filter(work, UUID(loser), role))
                .values(author_id=_id(survivor, created)),
                str(token),
            )
        elif operation == ADD_LINK:
            _, work, target, role = token
            session.execute(
                insert(WorkContributor).values(work_id=UUID(work), author_id=_id(target, created), role=role)
            )
    for token in plan.legacy_ops:
        legacy = (AuthorStyle.author_id == UUID(token[1]),)
        if token[0] == MOVE_LEGACY_STYLE:
            _, loser, survivor, style_id, attribute = token
            where = (*legacy, AuthorStyle.style_id == UUID(style_id), AuthorStyle.attribute_type == attribute)
            _execute_one(session, update(AuthorStyle).where(*where).values(author_id=UUID(survivor)), str(token))
        else:
            _, _author, style_id, attribute = token
            where = (*legacy, AuthorStyle.style_id == UUID(style_id), AuthorStyle.attribute_type == attribute)
            _execute_one(session, delete(AuthorStyle).where(*where), str(token))
    planned_style = {(token[1], token[2]): token[0] for token in plan.style_ops}
    for owner, losers in plan.style_merges:
        if losers:
            ops = [
                StyleMergeOp(
                    "author",
                    MOVE if planned_style[(loser, owner)] == MOVE_STYLE_TAGS else DROP,
                    UUID(loser),
                    UUID(owner),
                )
                for loser in losers
                if (loser, owner) in planned_style
            ]
            style_tag_merge.apply_merges(session, Entity.AUTHOR, UUID(owner), [UUID(loser) for loser in losers], ops)
        elif style_tag_merge.has_style_tables(session):
            done = service.delete_style_tags(session, Entity.AUTHOR, UUID(owner)).operation
            expected = DROP if (owner, "") in planned_style else NOTHING
            if done != expected:
                raise style_tag_merge.StyleMergeDriftError(
                    f"style rows of author {owner} changed since the plan: planned {expected!r}, now {done!r}"
                )
    for token in plan.deletes:
        _execute_one(session, delete(Author).where(Author.id == UUID(token[1])), str(token))
    # After the deletes: the new name's lower-case key may belong to a row deleted just above.
    for token in plan.renames:
        _, author_id, old_name, new_name = token
        _execute_one(
            session,
            update(Author).where(Author.id == UUID(author_id), Author.name == old_name).values(name=new_name),
            str(token),
        )
    recomputed = style_tag_merge.recompute_author_profiles(session, [_id(a, created) for a in plan.recompute])
    counts = plan.counts()
    counts["authors_recomputed"] = recomputed
    return counts


def apply_report(session: Session, report: Report) -> tuple[Plan, dict[str, int]]:
    """Apply exactly the reviewed operations, or refuse. The caller commits on return.

    Raises:
        RepairRefusedError: Another apply of this tool, or a style re-scout apply, is
            running; the tables could not be locked within the timeout; or the plan made now
            differs from the report (`DriftError`). Nothing was changed.
    """
    if session.get_bind().dialect.name != "postgresql":
        raise RepairRefusedError("this tool only runs against PostgreSQL")
    session.execute(LOCK_TIMEOUT)
    if not session.execute(TOOL_LOCK, {"namespace": LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("another author-credit repair apply is running; nothing was changed")
    if not session.execute(NO_RESCOUT_RUNNING, {"namespace": RESCOUT_LOCK_NAMESPACE}).scalar():
        raise RepairRefusedError("a style re-scout apply is running against this database; nothing was changed")
    try:
        session.execute(LOCK_TABLES)
        if style_tag_merge.has_style_tables(session):
            # Lock, then plan, then write: a scout stored while this waits is seen by the plan.
            for author_id in authors_in(report.operations):
                service.lock_entity(session, Entity.AUTHOR, UUID(author_id))
    except OperationalError as error:
        raise RepairRefusedError(f"could not take the locks in time; nothing was changed: {error.orig}") from error
    plan = build_plan(session, report.inputs)
    fresh = set(plan.operations())
    reviewed = set(report.operations)
    if fresh != reviewed:
        raise DriftError(sorted(fresh - reviewed), sorted(reviewed - fresh))
    return plan, execute_plan(session, plan)


# --- CLI ----------------------------------------------------------------------------------------------


def _location(value: str) -> str:
    try:
        report_store.parse_location(value)
    except ValueError as error:
        raise RepairRefusedError(str(error)) from error
    return value


def _read_text(location: str, what: str) -> str:
    try:
        return report_store.read(_location(location)).decode("utf-8")
    except (report_store.ReportStoreError, UnicodeDecodeError) as error:
        raise RepairRefusedError(f"cannot read the {what} at {location}: {error}") from error


def _lines(content: str) -> list[str]:
    return [line.split("#", 1)[0].strip() for line in content.splitlines() if line.split("#", 1)[0].strip()]


def parse_exclude_file(content: str) -> tuple[str, ...]:
    """One author UUID per line; blank lines and # comments ignored."""
    ids = [_canonical(line, f"exclude line {line!r}") for line in _lines(content)]
    if len(set(ids)) != len(ids):
        raise PlanError("an author is listed more than once in the exclude file")
    return tuple(sorted(ids))


def parse_remove_links_file(content: str) -> tuple[Link, ...]:
    """``<work_id> <author_id> <role>`` per line (the report's ``remove_line``)."""
    links = []
    for line in _lines(content):
        fields = line.split(None, 2)
        if len(fields) != 3:
            raise PlanError(f"remove-links line is not '<work_id> <author_id> <role>': {line!r}")
        links.append((_canonical(fields[0], line), _canonical(fields[1], line), fields[2].strip()))
    if len(set(links)) != len(links):
        raise PlanError("a link is listed more than once in the remove-links file")
    return tuple(sorted(links))


def check_report_pin(actual_sha256: str, expected: str | None) -> None:
    """Refuse unless the report is byte for byte the approved one (when a pin is given)."""
    if expected is None:
        return
    pinned = expected.strip().lower()
    if not _SHA256_HEX.fullmatch(pinned):
        raise RepairRefusedError(f"--expect-report-sha256 {expected!r} is not a SHA-256 (64 hex digits)")
    if pinned != actual_sha256:
        raise RepairRefusedError(
            f"the report's SHA-256 is {actual_sha256}, not the approved {pinned}: nothing was changed"
        )


def format_summary(plan: Plan, database: str) -> str:
    """The dry run's printed summary: counts only."""
    summary = summarize(plan)
    lines = [
        "GH #203 author-credit repair - dry run (nothing was changed)",
        f"Database: {database}",
        f"Combined credits to split: {summary['combined_credits']}",
        f"Near-duplicate groups to merge: {summary['near_duplicate_groups']}",
        f"Links to remove (operator-named): {summary['link_removals']}",
        f"Authors left with no work, retired: {summary['orphans_retired']}",
        f"Authors created: {summary['authors_created']}  deleted: {summary['authors_deleted']}",
        "Operations:",
    ]
    lines += [f"  {name}: {count}" for name, count in summary["by_operation"].items() if count]
    lines.append("Report only (not applied):")
    lines += [f"  {name}: {count}" for name, count in summary["report_only"].items()]
    return "\n".join(lines)


def _dry_run(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    inputs = PlanInputs(
        exclude_authors=parse_exclude_file(_read_text(args.exclude_authors, "exclude file"))
        if args.exclude_authors
        else (),
        remove_links=parse_remove_links_file(_read_text(args.remove_links, "remove-links file"))
        if args.remove_links
        else (),
        create_missing_authors=args.create_missing_authors,
        survivors=tuple(sorted(_canonical(value, "--survivor") for value in args.survivor or ())),
    )
    location = _location(args.report)
    database = database_label(db_manager.engine)
    with db_manager.get_session() as session:
        session.execute(READ_ONLY_SNAPSHOT)
        if session.execute(TRANSACTION_READ_ONLY).scalar() != "on":
            raise RepairRefusedError("the dry-run transaction is not READ ONLY; nothing was read")
        catalog = load_catalog(session)
        plan = plan_repair(catalog, inputs)
        plan.archive_rows = load_archive(session, plan, catalog.authors)
        session.rollback()
    data = serialize_report(plan, generated_at=datetime.now(UTC).isoformat(), database=database).encode("utf-8")
    try:
        report_store.create(location, data)
    except report_store.ReportStoreError as error:
        raise RepairRefusedError(str(error)) from error
    print(format_summary(plan, database))
    print(f"Report written to: {location}")
    print(f"Report SHA-256: {report_store.sha256(data)}")
    print(
        "Review it, then apply exactly this report with: --apply --report <that location> --expect-report-sha256 <that SHA-256>"
    )


def _apply(db_manager: DatabaseManager, args: argparse.Namespace) -> None:
    location = _location(args.report)
    try:
        data = report_store.read(location)
    except report_store.ReportStoreError as error:
        raise ReportError(f"cannot read the report at {location}: {error}") from error
    sha = report_store.sha256(data)
    print(f"Report: {location}  SHA-256 {sha}")
    check_report_pin(sha, args.expect_report_sha256)
    try:
        report = parse_report(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise ReportError(f"the report is not UTF-8 text ({error})") from error
    target = database_label(db_manager.engine)
    print(f"GH #203 author-credit repair - apply ({len(report.operations)} operations in the report)")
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
    for token in plan.deletes:
        print(f"  deleted author {token[1]} ({token[0]})")


def build_parser() -> argparse.ArgumentParser:
    """The command line."""
    parser = argparse.ArgumentParser(
        description="GH #203: split combined author credits, merge near-duplicate authors on one work and remove "
        "operator-named wrong contributor links. Dry run by default."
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
    parser.add_argument("--exclude-authors", help="Dry run: file of author UUIDs to leave alone (local or gs://).")
    parser.add_argument(
        "--remove-links",
        help="Dry run: file of '<work_id> <author_id> <role>' lines, links judged wrong (local or gs://).",
    )
    parser.add_argument(
        "--create-missing-authors",
        action="store_true",
        help="Dry run: also split combined credits whose other parts have no author row yet, creating them.",
    )
    parser.add_argument(
        "--survivor",
        action="append",
        metavar="AUTHOR_ID",
        help="Dry run, repeatable: the row (and name) that survives its detected near-duplicate group. Also "
        "resolves a group left for decision. Refused if the author is in no detected group.",
    )
    parser.add_argument(
        "--expect-report-sha256",
        help="Apply: refuse unless the report's bytes have this SHA-256 (the dry run prints it).",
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
            if args.exclude_authors or args.remove_links or args.create_missing_authors or args.survivor:
                raise RepairRefusedError(
                    "--exclude-authors, --remove-links, --create-missing-authors and --survivor are dry-run inputs; "
                    "an apply uses the ones recorded in the report"
                )
            _apply(db_manager, args)
        else:
            if args.expect_report_sha256 or args.accept_report_database:
                raise RepairRefusedError("--expect-report-sha256 and --accept-report-database are for --apply only")
            _dry_run(db_manager, args)
    except (RepairRefusedError, style_tag_merge.StyleMergeDriftError) as refusal:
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
