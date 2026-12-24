"""What the works-merge tool does with series links (GH #300; ADR-103).

`work_series.work_id` references `works` with no ON DELETE action, so the tool that deletes a
losing work must first move or drop the links that hang off it. Each series is handled on its
own, for a loser merged into a survivor:

    a series the survivor is not in: the loser's link MOVES to the survivor;
    the same series at the same place, or the loser's link has no position: the loser's
        link is DROPPED and the survivor keeps its own;
    the survivor's link has no position and the loser's has one: the loser's link REPLACES
        the survivor's (the position is the thing worth keeping);
    the same series at DIFFERENT places: a CONFLICT. Two works at positions 1 and 2 of one
        series are two books (so are book 1 and the omnibus 1-3), and the cluster is not
        merged at all (`position_conflicts`, read by `dedup_backfill._why_not_applyable`).

So series data is a safety check on every works merge, whatever class paired the works.

This module plans those operations (read-only, so a dry run lists them by id and each is a
token of the reviewed report) and applies them through `series/service.py`, the only writer
of the tables. Apply re-decides each operation from the rows as they are at that moment and
REFUSES when it differs from the planned one: a link must not be moved or dropped that the
reviewed report did not say would be.

Every caller's path asks `has_series_tables` first. The works-merge tool is written to run
against a database that has not had every migration; before `e1f2a3b4c5d6` there are no such
tables and nothing here may touch them (test_series_pre_migration_db.py runs the dry run and
the apply with both tables dropped). Every statement names its columns (the service's).

Residual: a wrong link blocks a merge that is right, and until the series backfill tool
exists nothing but a hand-written statement corrects a link. The conflict line says so.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session

from agentic_librarian.series import service
from agentic_librarian.series.service import LinkPlace

MOVE = "move"
DROP = "drop"
REPLACE = "replace"
CONFLICT = "conflict"
NOTHING = "nothing"

# {work id: {series id: (series name, where the work sits in it)}}
SeriesByWork = Mapping[UUID, Mapping[UUID, tuple[str, LinkPlace]]]


class SeriesLinkDriftError(ValueError):
    """The series links changed between the plan and the apply, or two works to be merged
    sit at different positions of one series. The caller's transaction must be rolled back;
    nothing may be half-merged."""


@dataclass(frozen=True)
class SeriesLinkOp:
    """One planned operation on a loser's link to a series.

    Attributes:
        operation: `MOVE`, `DROP` or `REPLACE`; `CONFLICT` for a pair that must not be
            merged (never applied: the apply refuses it).
        loser_id: The work about to be deleted.
        survivor_id: The work that stays.
        series_id: The series the link is to.
        place: Where the loser's link puts it ("#2", "#1-3", "no position"); display only.
        series_name: The series' name; display only.
    """

    operation: str
    loser_id: UUID
    survivor_id: UUID
    series_id: UUID
    place: str
    series_name: str | None = None

    @property
    def token(self) -> str:
        """An opaque plan token: the operation is part of it, so a move that became a drop
        between review and apply is a new token."""
        return f"{self.operation}_series_link:{(self.loser_id, self.survivor_id, self.series_id)}"

    def describe(self) -> str:
        series = f"{self.series_name!r} ({self.series_id})" if self.series_name else f"series {self.series_id}"
        where = f"at {self.place}" if self.place.startswith("#") else f"with {self.place}"
        outcome = {
            MOVE: f"move to {self.survivor_id}",
            DROP: f"drop; {self.survivor_id} keeps its own",
            REPLACE: f"move to {self.survivor_id}, replacing its link that has no position",
            CONFLICT: f"CONFLICT with {self.survivor_id}'s position there; these works must not be merged",
        }[self.operation]
        return f"series link of work {self.loser_id} to {series} {where}: {outcome}"


def has_series_tables(session: Session) -> bool:
    """Whether the series tables exist in the database this session talks to."""
    return service.tables_exist(session)


def merge_operation(survivor: LinkPlace | None, loser: LinkPlace) -> str:
    """What merging a loser's link into the survivor's (None: it has none) calls for."""
    if survivor is None:
        return MOVE
    if not loser.placed:
        return DROP
    if not survivor.placed:
        return REPLACE
    return DROP if survivor == loser else CONFLICT


def _ordered(links: Mapping[UUID, LinkPlace]) -> list[tuple[UUID, LinkPlace]]:
    return sorted(links.items(), key=lambda item: str(item[0]))


def plan_from_places(
    places: Mapping[UUID, Mapping[UUID, LinkPlace]],
    survivor_id: UUID,
    loser_ids: Sequence[UUID],
    names: Mapping[UUID, str] | None = None,
) -> list[SeriesLinkOp]:
    """Pure. What merging each loser into the survivor, in order, does with its links.

    Simulated in order: once the survivor has taken one loser's link to a series, a later
    loser's link to it is compared with that one. Series are taken in id order.
    """
    held = dict(places.get(survivor_id, {}))
    operations = []
    for loser_id in loser_ids:
        for series_id, place in _ordered(places.get(loser_id, {})):
            operation = merge_operation(held.get(series_id), place)
            operations.append(
                SeriesLinkOp(
                    operation, loser_id, survivor_id, series_id, place.describe(), (names or {}).get(series_id)
                )
            )
            if operation in (MOVE, REPLACE):
                held[series_id] = place
    return operations


def plan_merges(session: Session, survivor_id: UUID, loser_ids: Sequence[UUID]) -> list[SeriesLinkOp]:
    """READ ONLY. `plan_from_places` on the works' links as they are stored; empty before the
    series tables exist."""
    if not loser_ids or not has_series_tables(session):
        return []
    places = service.links_of_works(session, [survivor_id, *loser_ids])
    names = service.series_names(session, {series_id for loser_id in loser_ids for series_id in places[loser_id]})
    return plan_from_places(places, survivor_id, loser_ids, names)


def apply_merges(
    session: Session, survivor_id: UUID, loser_ids: Iterable[UUID], planned: Iterable[SeriesLinkOp]
) -> dict[str, int]:
    """Merge each loser's series links into the survivor's, exactly as planned.

    Args:
        session: An open session; the caller commits.
        survivor_id: The work that stays.
        loser_ids: The works about to be deleted, in the planned order.
        planned: The plan's operations (only these losers' into this survivor are compared).

    Returns:
        ``{"move": n, "drop": n, "replace": n}``.

    Raises:
        SeriesLinkDriftError: What a loser's link calls for now is not what was planned
            (a link added, removed or changed since), or it is a conflict.
    """
    counts = {MOVE: 0, DROP: 0, REPLACE: 0}
    if not has_series_tables(session):
        return counts
    loser_ids = list(loser_ids)
    expected = {
        (op.loser_id, op.series_id): op.operation
        for op in planned
        if op.survivor_id == survivor_id and op.loser_id in loser_ids
    }
    for loser_id in loser_ids:
        places = service.links_of_works(session, [survivor_id, loser_id])
        held = places[survivor_id]
        for series_id, place in _ordered(places[loser_id]):
            operation = merge_operation(held.get(series_id), place)
            if operation == CONFLICT:
                raise SeriesLinkDriftError(
                    f"works {loser_id} and {survivor_id} are at different positions of series {series_id} "
                    f"({place.describe()} / {held[series_id].describe()}): two volumes are two books. Nothing may "
                    "be applied; run a new dry run, which lists them as blocked."
                )
            if operation != expected.pop((loser_id, series_id), NOTHING):
                raise SeriesLinkDriftError(
                    f"the link of work {loser_id} to series {series_id} changed since the plan (now {operation!r}). "
                    "Nothing may be applied; run a new dry run."
                )
            if operation == DROP:
                done = service.delete_link(session, work_id=loser_id, series_id=series_id)
            else:
                if operation == REPLACE:
                    service.delete_link(session, work_id=survivor_id, series_id=series_id)
                done = service.move_link(session, series_id=series_id, from_work=loser_id, to_work=survivor_id)
                held = {**held, series_id: place}
            if done != 1:
                raise SeriesLinkDriftError(
                    f"the link of work {loser_id} to series {series_id} was gone when it was to be merged. "
                    "Nothing may be applied; run a new dry run."
                )
            counts[operation] += 1
    if expected:
        (loser_id, series_id), operation = sorted(expected.items(), key=str)[0]
        raise SeriesLinkDriftError(
            f"the link of work {loser_id} to series {series_id} was planned as {operation!r} and is gone. "
            "Nothing may be applied; run a new dry run."
        )
    return counts


def catalog_series(session: Session) -> dict[UUID, dict[UUID, tuple[str, LinkPlace]]]:
    """READ ONLY. Every work's series links, {work id: {series id: (name, place)}}, for the
    plan's per-work stats; empty before the series tables exist."""
    if not has_series_tables(session):
        return {}
    links = service.all_links(session)
    names = service.series_names(session, {series_id for held in links.values() for series_id in held})
    return {
        work_id: {series_id: (names.get(series_id, "?"), place) for series_id, place in held.items()}
        for work_id, held in links.items()
    }


def position_conflicts(series_by_work: SeriesByWork, work_ids: Sequence[UUID]) -> list[str]:
    """One line per pair of `work_ids` and series in which the two sit at different places
    (both with a position). A cluster that has one is never merged."""
    lines = []
    for index, a in enumerate(work_ids):
        for b in work_ids[index + 1 :]:
            first, second = series_by_work.get(a, {}), series_by_work.get(b, {})
            for series_id in sorted(set(first) & set(second), key=str):
                (name, place_a), (_name, place_b) = first[series_id], second[series_id]
                if place_a.placed and place_b.placed and place_a != place_b:
                    lines.append(
                        f"{a} and {b} are at different positions of the series {name!r} ({series_id}): "
                        f"{place_a.describe()} / {place_b.describe()}. Two volumes are two books; if one link is "
                        "wrong, it must be corrected before these can be merged"
                    )
    return lines


def series_line(work_id: UUID, series: Mapping[UUID, tuple[str, LinkPlace]]) -> str | None:
    """A work's series as one line of the plan, or None when it has none."""
    if not series:
        return None
    listed = "; ".join(
        f"{name!r} {place.describe()}" for _id, (name, place) in sorted(series.items(), key=lambda item: str(item[0]))
    )
    return f"      series of {work_id}: {listed}"
