"""The plan -> report -> apply machinery shared by the person repairs.

`etl/author_credit_repair.py` (GH #203, ADR-082) was built first; `etl/narrator_repair.py`
(GH #193, #236) merges narrator rows the same way. What both need lives here, unchanged in
behaviour from the author repair:

* the refusals (`RepairRefusedError` and its kinds) and the gate's statements;
* the report's hash over the operator's inputs and the operation tokens, and the SHA-256 pin;
* near-duplicate groups: union of the detected pairs, every pair of a group must read as one
  person, survivor by the tool's rank or the operator's `--survivor`, a tied spelling pair or
  a conflicting group left for decision, and a well-formed name kept on the survivor;
* the house rule for the style rows of a merged or deleted row (`style_tag_merge`): what is
  planned, the fingerprint that makes a re-scout between dry run and apply drift, the copy of
  every deleted style row the report keeps, and the apply.

Each statement names its columns. Style rows are read and written only through
`style_vocab/service.py` (via `style_tag_merge`), their only writer.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from agentic_librarian.db.models import (
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
)
from agentic_librarian.etl import report_store, style_tag_merge
from agentic_librarian.etl.author_credit_names import SPELLING, well_formed
from agentic_librarian.etl.style_tag_merge import StyleMergeOp
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.service import DROP, MOVE, NOTHING, StyleHolding
from agentic_librarian.style_vocab.vocabulary import Entity

# The style re-scout apply's session lock, tried for this transaction: a re-scout scouts
# author and narrator rows, so a repair of either never runs beside it.
NO_RESCOUT_RUNNING = text("SELECT pg_try_advisory_xact_lock(:namespace, hashtext('style-rescout-apply'))")
LOCK_TIMEOUT = text("SET LOCAL lock_timeout = '10s'")
READ_ONLY_SNAPSHOT = text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
TRANSACTION_READ_ONLY = text("SHOW transaction_read_only")
SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# Operation names both repairs use for style rows, each a token's first element.
STYLE_ROWS = "style_rows"
MOVE_STYLE_TAGS = "move_style_tags"
DROP_STYLE_TAGS = "drop_style_tags"

Token = tuple[str, ...]


class RepairRefusedError(Exception):
    """Nothing was changed; the message says why."""


class PlanError(RepairRefusedError):
    """The operator's inputs cannot be planned (a row that does not exist, inputs that
    contradict each other, a removal the repair forbids)."""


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


# --- small shared pieces ------------------------------------------------------------------------------


def canonical(value: object, what: str) -> str:
    """`value` as a canonical UUID string.

    Raises:
        PlanError: It is not a UUID.
    """
    try:
        return str(UUID(str(value)))
    except ValueError as error:
        raise PlanError(f"{what} is not a UUID: {value!r}") from error


class Merges:
    """Union-find over row ids."""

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


def plan_sha256(inputs_json: Mapping[str, Any], operations: Iterable[Token]) -> str:
    """SHA-256 over the operator's inputs (as JSON) and the sorted operation tokens: what an
    apply consumes."""
    canonical_json = json.dumps(
        {"inputs": inputs_json, "operations": [list(token) for token in sorted(operations)]},
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def check_report_pin(actual_sha256: str, expected: str | None, *, flag: str = "--expect-report-sha256") -> None:
    """Refuse unless the report is byte for byte the approved one (when a pin is given)."""
    if expected is None:
        return
    pinned = expected.strip().lower()
    if not SHA256_HEX.fullmatch(pinned):
        raise RepairRefusedError(f"{flag} {expected!r} is not a SHA-256 (64 hex digits)")
    if pinned != actual_sha256:
        raise RepairRefusedError(
            f"the report's SHA-256 is {actual_sha256}, not the approved {pinned}: nothing was changed"
        )


def location(value: str) -> str:
    """A report location (local path or ``gs://bucket/object``), checked."""
    try:
        report_store.parse_location(value)
    except ValueError as error:
        raise RepairRefusedError(str(error)) from error
    return value


def read_text(where: str, what: str) -> str:
    """The UTF-8 text at a local path or ``gs://`` location."""
    try:
        return report_store.read(location(where)).decode("utf-8")
    except (report_store.ReportStoreError, UnicodeDecodeError) as error:
        raise RepairRefusedError(f"cannot read the {what} at {where}: {error}") from error


def input_lines(content: str) -> list[str]:
    """An input file's lines, without blank lines and ``#`` comments."""
    return [line.split("#", 1)[0].strip() for line in content.splitlines() if line.split("#", 1)[0].strip()]


def plain(value: Any) -> Any:
    """A database value as JSON can hold it."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


# --- near-duplicate groups ------------------------------------------------------------------------------


@dataclass
class MergeGroups:
    """What `merge_groups` decided.

    Attributes:
        groups: (survivor, [(loser, basis), ...]) per planned merge, losers sorted.
        survivor_of: Loser id to its survivor.
        survivor_info: Survivor id to ``{"chosen_by": "links" | "operator", "name_after": ...}``.
        renames: (survivor, old name, new name) where the survivor takes a well-formed name.
        needs_decision: Groups left for the operator (report only).
    """

    groups: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)
    survivor_of: dict[str, str] = field(default_factory=dict)
    survivor_info: dict[str, dict[str, str]] = field(default_factory=dict)
    renames: list[tuple[str, str, str]] = field(default_factory=list)
    needs_decision: list[dict[str, Any]] = field(default_factory=list)


def merge_groups(
    names: Mapping[str, str],
    edges: Mapping[tuple[str, str], str],
    *,
    basis: Callable[[str, str], str | None],
    rank: Callable[[str], tuple],
    link_count: Callable[[str], int],
    chosen: Iterable[str],
    kind: str,
    exclude_flag: str,
    tie_left_to_operator: Mapping[str, str] | None = None,
) -> MergeGroups:
    """Turn detected pairs into merge groups (ADR-082's rules, for any kind of person row).

    Args:
        names: Row id to name.
        edges: (lower id, higher id) to the basis the pair was detected on.
        basis: The basis between any two rows of a group, or None when they are not one person.
        rank: Sort key; the first row of a group survives unless the operator chose one.
        link_count: How many links a row has (a spelling pair with equal counts is left).
        chosen: Row ids the operator chose to survive their group.
        kind: ``author`` or ``narrator``: names the report's keys.
        exclude_flag: The option that leaves a row alone, named in a refusal.
        tie_left_to_operator: Basis to what differs ("spelling differs"): a pair on one of
            these bases whose rows have equal link counts is not decided by `rank` but left
            for the operator. The spelling basis only, when not given.

    Raises:
        PlanError: Two survivors chosen in one group, a survivor in a conflicting group, or a
            survivor in no detected group.
    """
    merges = Merges()
    for first, second in edges:
        merges.union(first, second)
    members_of: dict[str, list[str]] = defaultdict(list)
    for first, second in edges:
        for member in (first, second):
            root = merges.find(member)
            if member not in members_of[root]:
                members_of[root].append(member)

    def between(a: str, b: str) -> str | None:
        return edges.get((min(a, b), max(a, b))) or basis(a, b)

    out = MergeGroups()
    chosen_set = set(chosen)
    used_choices: set[str] = set()
    for members in sorted((sorted(m) for m in members_of.values()), key=lambda m: m[0]):
        # Every pair must read as one person, not only each loser against the survivor:
        # "Edward W." and "Edward Q." both match a bare "Edward Robertson" and are two people.
        conflicting = any(
            between(first, second) is None for index, first in enumerate(members) for second in members[index + 1 :]
        )
        picked = sorted(chosen_set & set(members))
        if len(picked) > 1:
            raise PlanError(f"more than one survivor chosen in one near-duplicate group: {', '.join(picked)}")
        if picked and conflicting:
            raise PlanError(
                f"survivor {picked[0]} is in a group whose names are not near-duplicates of each other "
                f"({', '.join(repr(names[a]) for a in members)}); exclude the other person with "
                f"{exclude_flag} and plan again"
            )
        used_choices.update(picked)
        ranked = sorted(members, key=rank)
        survivor = picked[0] if picked else ranked[0]
        losers = sorted(a for a in members if a != survivor)
        bases = {loser: between(survivor, loser) for loser in losers}
        undecided = tie_left_to_operator if tie_left_to_operator is not None else {SPELLING: "spelling differs"}
        tied = (
            []
            if picked
            else [
                bases[loser]
                for loser in losers
                if link_count(loser) == link_count(survivor) and bases[loser] in undecided
            ]
        )
        if tied or conflicting:
            out.needs_decision.append(
                {
                    f"{kind}s": [{f"{kind}_id": a, "name": names[a], "links": link_count(a)} for a in members],
                    "reason": f"{undecided[tied[0]]} and the link counts tie (choose one with --survivor)"
                    if tied
                    else "two of these names are not near-duplicates of each other",
                }
            )
            continue
        name_after = names[survivor]
        if not picked and not well_formed(name_after):
            # Keep the better-linked row, but not an ALL-CAPS or oddly spaced name when a
            # well-formed variant of it is in the group.
            better = sorted((a for a in losers if well_formed(names[a])), key=rank)
            if better:
                name_after = names[better[0]]
                out.renames.append((survivor, names[survivor], name_after))
        out.survivor_info[survivor] = {"chosen_by": "operator" if picked else "links", "name_after": name_after}
        out.groups.append((survivor, [(loser, bases[loser]) for loser in losers]))
        for loser in losers:
            out.survivor_of[loser] = survivor

    for row_id in sorted(chosen_set - used_choices):
        raise PlanError(
            f"survivor {row_id} ({names[row_id]!r}) is in no detected near-duplicate group; "
            "--survivor only chooses within a group the tool found"
        )
    return out


# --- style rows of merged and deleted rows ---------------------------------------------------------------


def style_rows_token(row_id: str, holding: StyleHolding, fingerprint: str) -> Token | None:
    """The token that pins a row's style rows as the plan saw them (None when it has none)."""
    if holding.empty:
        return None
    return (
        STYLE_ROWS,
        row_id,
        str(holding.links),
        holding.record_outcome or "",
        str(holding.profile_links),
        fingerprint,
    )


@dataclass
class StylePlan:
    """The style part of a plan.

    Attributes:
        rows: STYLE_ROWS tokens (fingerprints) of every row whose style rows the apply touches.
        ops: MOVE_STYLE_TAGS / DROP_STYLE_TAGS tokens: (op, loser, survivor or "").
        merges: (survivor, (losers in order)) per merge group; (row, ()) per plain delete.
        archive: Which style rows the apply deletes, by kind (see `archive_statements`).
    """

    rows: list[Token] = field(default_factory=list)
    ops: list[Token] = field(default_factory=list)
    merges: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    archive: dict[str, list] = field(default_factory=dict)

    def _pin(self, row_id: str, holding: StyleHolding, fingerprint: str) -> None:
        if token := style_rows_token(row_id, holding, fingerprint):
            self.rows.append(token)

    def _archive_dropped(self, row_id: str, holding: StyleHolding) -> None:
        if holding.links:
            self.archive.setdefault("scouted_style_tags", []).append(row_id)
        if holding.record_outcome is not None:
            self.archive.setdefault("scout_records", []).append(row_id)

    def merge(
        self,
        survivor: str,
        losers: Sequence[str],
        holding: Callable[[str], StyleHolding],
        fingerprint: Callable[[str], str],
    ) -> None:
        """Plan the house merge rule for one group, simulated in loser order."""
        current = holding(survivor)
        # Whose scout record sits on the survivor now: a move deletes it before taking the loser's.
        record_owner = survivor if current.record_outcome is not None else None
        # The survivor's own scout is pinned too: a move deletes its record first, so a scout
        # stored on it since the report must change the plan (Codex review, PR #217).
        self._pin(survivor, current, fingerprint(survivor))
        for loser in losers:
            loser_holding = holding(loser)
            self._pin(loser, loser_holding, fingerprint(loser))
            operation = service.style_merge_operation(current, loser_holding)
            if operation == MOVE:
                self.ops.append((MOVE_STYLE_TAGS, loser, survivor))
                if record_owner is not None:
                    self.archive.setdefault("scout_records", []).append(record_owner)
                record_owner = loser if loser_holding.record_outcome is not None else None
                current = StyleHolding(loser_holding.links, loser_holding.record_outcome, current.profile_links)
            elif operation == DROP:
                self.ops.append((DROP_STYLE_TAGS, loser, survivor))
                self._archive_dropped(loser, loser_holding)
            if loser_holding.profile_links:
                self.archive.setdefault("blended_profiles", []).append(loser)
        self.merges.append((survivor, tuple(losers)))

    def delete(self, row_id: str, holding: StyleHolding, fingerprint: str) -> None:
        """Plan dropping the style rows of a row deleted with no survivor."""
        self._pin(row_id, holding, fingerprint)
        if not holding.empty:
            self.ops.append((DROP_STYLE_TAGS, row_id, ""))
            self._archive_dropped(row_id, holding)
            if holding.profile_links:
                self.archive.setdefault("blended_profiles", []).append(row_id)
        self.merges.append((row_id, ()))


_STYLE_OWNERS: dict[Entity, tuple[type, str]] = {
    Entity.AUTHOR: (AuthorScoutedStyleTag, "author_id"),
    Entity.NARRATOR: (NarratorStyleTag, "narrator_id"),
}

RECORD_ARCHIVE_COLUMNS = (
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


def owner_column(entity: Entity) -> str:
    """The column that names the owning row (``author_id`` / ``narrator_id``)."""
    return _STYLE_OWNERS[entity][1]


def style_fingerprint_statements(entity: Entity) -> dict[str, Any]:
    """What a scout of an author or narrator leaves, for the fingerprint; every one names its columns."""
    tags, column = _STYLE_OWNERS[entity]
    record_owner = getattr(StyleScoutRecord, column)
    return {
        "records": select(
            record_owner,
            StyleScoutRecord.scouted_at,
            StyleScoutRecord.attempts,
            StyleScoutRecord.last_failed_at,
        ).where(record_owner.is_not(None)),
        "tags": select(getattr(tags, column), tags.vocabulary_id, tags.provenance, tags.scouted_at),
    }


def style_fingerprints(session: Session, entity: Entity) -> dict[str, str]:
    """Row id to a digest of its scout record (when, how many attempts) and scouted tags
    (which, with provenance), so a re-scout that leaves the counts unchanged still changes
    the plan."""
    statements = style_fingerprint_statements(entity)
    parts: dict[str, list[list[str]]] = defaultdict(list)
    for row in session.execute(statements["records"]):
        parts[str(row[0])].append(["record", str(row.scouted_at), str(row.attempts), str(row.last_failed_at)])
    for row in session.execute(statements["tags"]):
        parts[str(row[0])].append(["tag", str(row.vocabulary_id), row.provenance, str(row.scouted_at)])
    return {
        row_id: hashlib.sha256(json.dumps(sorted(items)).encode("utf-8")).hexdigest()[:16]
        for row_id, items in parts.items()
    }


def style_holdings(session: Session, entity: Entity, row_ids: Iterable[str]) -> dict[str, StyleHolding]:
    """Row id to its style rows, for the rows that hold any (none before the tag tables exist)."""
    ids = [UUID(row_id) for row_id in row_ids]
    if not ids or not style_tag_merge.has_style_tables(session):
        return {}
    found = service.style_holdings(session, entity, ids)
    return {str(row_id): holding for row_id, holding in found.items() if not holding.empty}


def archive_statements(entity: Entity, row_ids: Sequence[UUID]) -> dict[str, Any]:
    """The reads that copy deleted style rows into the report; every one names its columns.
    Narrators have no blended profile."""
    tags, column = _STYLE_OWNERS[entity]
    record_columns = [name if name != "author_id" else column for name in RECORD_ARCHIVE_COLUMNS]
    statements = {
        "scouted_style_tags": select(
            getattr(tags, column),
            tags.vocabulary_id,
            tags.entity,
            tags.field,
            tags.kind,
            StyleVocabularyTag.name.label("tag_name"),
            StyleVocabularyTag.status,
            tags.provenance,
            tags.scouted_at,
        )
        .join(StyleVocabularyTag, StyleVocabularyTag.id == tags.vocabulary_id)
        .where(getattr(tags, column).in_(row_ids)),
        "scout_records": select(*(getattr(StyleScoutRecord, name) for name in record_columns)).where(
            getattr(StyleScoutRecord, column).in_(row_ids)
        ),
    }
    if entity is Entity.AUTHOR:
        statements["blended_profiles"] = (
            select(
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
            .where(AuthorStyleTag.author_id.in_(row_ids))
        )
    return statements


def load_archive(
    session: Session, entity: Entity, scope: Mapping[str, Sequence[str]], names: Mapping[str, str]
) -> dict[str, list[dict[str, Any]]]:
    """Copy, in full, every style row in `scope` (kind -> row ids), read in the dry run's own
    snapshot so the copy is of exactly the rows the plan saw. Each row also carries its
    owner's name (``author_name`` / ``narrator_name``)."""
    column = owner_column(entity)
    name_key = column.replace("_id", "_name")
    out: dict[str, list[dict[str, Any]]] = {name: [] for name in scope}
    if not style_tag_merge.has_style_tables(session):
        return out
    for kind, row_ids in scope.items():
        if not row_ids:
            continue
        statement = archive_statements(entity, [UUID(r) for r in row_ids])[kind]
        for row in session.execute(statement).mappings():
            item = {key: plain(value) for key, value in row.items()}
            item[name_key] = names.get(item[column], "")
            out[kind].append(item)
        out[kind].sort(key=lambda item: json.dumps(item, sort_keys=True, default=str))
    return out


def execute_style(
    session: Session, entity: Entity, merges: Sequence[tuple[str, tuple[str, ...]]], ops: Iterable[Token]
) -> None:
    """Carry out the planned style operations, refusing when a row's style rows now call for
    something else than the plan said (`style_tag_merge.StyleMergeDriftError`)."""
    planned = {(token[1], token[2]): token[0] for token in ops}
    for owner, losers in merges:
        if losers:
            merge_ops = [
                StyleMergeOp(
                    entity.value,
                    MOVE if planned[(loser, owner)] == MOVE_STYLE_TAGS else DROP,
                    UUID(loser),
                    UUID(owner),
                )
                for loser in losers
                if (loser, owner) in planned
            ]
            style_tag_merge.apply_merges(session, entity, UUID(owner), [UUID(loser) for loser in losers], merge_ops)
        elif style_tag_merge.has_style_tables(session):
            done = service.delete_style_tags(session, entity, UUID(owner)).operation
            expected = DROP if (owner, "") in planned else NOTHING
            if done != expected:
                raise style_tag_merge.StyleMergeDriftError(
                    f"style rows of {entity.value} {owner} changed since the plan: planned {expected!r}, now {done!r}"
                )
