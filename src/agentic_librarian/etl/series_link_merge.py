"""What the works-merge tool does with series links (GH #300; ADR-104).

`work_series.work_id` references `works` with no ON DELETE action, so the tool that deletes a
losing work must first move or drop the links that hang off it. Each series is handled on its
own, for a loser merged into a survivor (`merge_operation`):

    a series the survivor is not in: the loser's link MOVES to the survivor;
    the same series at DIFFERENT places (both with a position), or one link a compilation
        and the other a single volume: a CONFLICT (`LinkPlace.contradicts`). Two works at
        positions 1 and 2 of one series are two books (so are book 1 and the omnibus 1-3),
        and the cluster is not merged at all (`position_conflicts`, read by
        `dedup_backfill._why_not_applyable`), whatever the links' sources;
    otherwise ONE of the two links is kept and the other deleted: the loser's link is
        DROPPED (the survivor keeps its own), or it REPLACES the survivor's. Which:
        1. a link the operator wrote or a second source settled is never deleted in favour
           of a weaker one (`service.link_rank`: operator > settled > Hardcover > label);
        2. else the link that has a position is kept over the one that has none;
        3. else (the same place, or neither has one) the stronger is kept, and between
           equals the survivor's.

So series data is a safety check on every works merge, whatever class paired the works.

This module plans those operations (read-only, so a dry run lists them by id and each is a
token of the reviewed report) and applies them through `series/service.py`, the only writer
of the tables. A token carries the operation AND both links as they are (place, source, who
agreed), and the report line prints them, so the reviewer sees which link survives and
where each came from. Apply re-decides each operation from the rows as they are at that
moment and REFUSES when its token differs from the planned one: a link must not be moved or
dropped that the reviewed report did not describe, and that includes a link whose position
or source changed while the operation stayed the same.

Every caller's path asks `has_series_tables` first. The works-merge tool is written to run
against a database that has not had every migration; before `e1f2a3b4c5d6` there are no such
tables and nothing here may touch them (test_series_pre_migration_db.py runs the dry run and
the apply with both tables dropped). Every statement names its columns (the service's).

Residuals:
- A wrong link blocks a merge that is right. It is corrected through the links backfill
  tool's reviewed corrections (etl/series_backfill.py, `--corrections`; ADR-105), and the
  merge is planned again afterwards. The conflict line says a correction is needed.
- Rule 1 keeps a protected link that has NO position over a weaker link that has one, and
  the position is then lost with the deleted link (the report line shows both). That is an
  operator's link, and also a settled one (`agreed_with` set): the rule is on the rank, not
  on the source. The writer cannot produce an unplaced settled link today (a vote settles a
  place), so in practice this is the operator's "in the series, place unknown".
- A replace deletes the survivor's link and re-points the loser's, so the kept row carries
  the loser's `created_at`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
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
        link: The loser's link to the series.
        kept: The survivor's link to the series as it is when the loser's meets it (its own,
            or one an earlier loser of the cluster brought); None for a move.
        series_name: The series' name; display only.
    """

    operation: str
    loser_id: UUID
    survivor_id: UUID
    series_id: UUID
    link: LinkPlace
    kept: LinkPlace | None = None
    series_name: str | None = None

    @property
    def token(self) -> str:
        """An opaque plan token. The operation is part of it, so a move that became a drop
        between review and apply is a new token; so are the loser's link and the survivor's
        (`LinkPlace.signature`), so a position, a compilation mark or a source that changed
        while the operation stayed the same is a new token too."""
        links = self.link.signature() + (f":{self.kept.signature()}" if self.kept is not None else "")
        return f"{self.operation}_series_link:{(self.loser_id, self.survivor_id, self.series_id)}:{links}"

    def describe(self) -> str:
        series = f"{self.series_name!r} ({self.series_id})" if self.series_name else f"series {self.series_id}"
        place = self.link.describe()
        where = f"at {place}" if place.startswith("#") else f"with {place}"
        theirs = f"({self.kept.describe()} [{self.kept.provenance()}])" if self.kept is not None else ""
        outcome = {
            MOVE: f"move to {self.survivor_id}",
            DROP: f"drop; {self.survivor_id} keeps its own {theirs}",
            REPLACE: f"move to {self.survivor_id}, replacing its link {theirs}",
            CONFLICT: f"CONFLICT with {self.survivor_id}'s link there {theirs}; these works must not be merged",
        }[self.operation]
        return f"series link of work {self.loser_id} to {series} {where} [{self.link.provenance()}]: {outcome}"


def has_series_tables(session: Session) -> bool:
    """Whether the series tables exist in the database this session talks to."""
    return service.tables_exist(session)


def merge_operation(survivor: LinkPlace | None, loser: LinkPlace) -> str:
    """What merging a loser's link into the survivor's (None: it has none) calls for (the
    rule in the module docstring). `DROP` keeps the survivor's link, `REPLACE` the loser's."""
    if survivor is None:
        return MOVE
    if survivor.contradicts(loser):
        return CONFLICT
    keep_stronger = REPLACE if loser.rank > survivor.rank else DROP
    if survivor.rank != loser.rank and max(survivor.rank, loser.rank) >= service.SETTLED_RANK:
        return keep_stronger
    if survivor.placed != loser.placed:
        return REPLACE if loser.placed else DROP
    return keep_stronger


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
        for series_id, link in _ordered(places.get(loser_id, {})):
            kept = held.get(series_id)
            operation = merge_operation(kept, link)
            operations.append(
                SeriesLinkOp(operation, loser_id, survivor_id, series_id, link, kept, (names or {}).get(series_id))
            )
            if operation in (MOVE, REPLACE):
                held[series_id] = link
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
        (op.loser_id, op.series_id): op for op in planned if op.survivor_id == survivor_id and op.loser_id in loser_ids
    }
    for loser_id in loser_ids:
        places = service.links_of_works(session, [survivor_id, loser_id])
        held = places[survivor_id]
        for series_id, link in _ordered(places[loser_id]):
            kept = held.get(series_id)
            now = SeriesLinkOp(merge_operation(kept, link), loser_id, survivor_id, series_id, link, kept)
            if now.operation == CONFLICT:
                raise SeriesLinkDriftError(
                    f"works {loser_id} and {survivor_id} are {link.differs_from(kept)} series {series_id} "
                    f"({link.describe()} / {kept.describe()}): two volumes are two books. Nothing may "
                    "be applied; run a new dry run, which lists them as blocked."
                )
            was = expected.pop((loser_id, series_id), None)
            if was is None or was.token != now.token:
                raise SeriesLinkDriftError(
                    f"the link of work {loser_id} to series {series_id} is not as planned: planned "
                    f"{was.token if was else 'nothing'!r}, now {now.token!r}. Nothing may be applied; run a new dry run."
                )
            if now.operation == DROP:
                done = service.delete_link(session, work_id=loser_id, series_id=series_id)
            else:
                if now.operation == REPLACE:
                    service.delete_link(session, work_id=survivor_id, series_id=series_id)
                done = service.move_link(session, series_id=series_id, from_work=loser_id, to_work=survivor_id)
                held = {**held, series_id: link}
            if done != 1:
                raise SeriesLinkDriftError(
                    f"the link of work {loser_id} to series {series_id} was gone when it was to be merged. "
                    "Nothing may be applied; run a new dry run."
                )
            counts[now.operation] += 1
    if expected:
        was = sorted(expected.values(), key=lambda op: op.token)[0]
        raise SeriesLinkDriftError(
            f"the link of work {was.loser_id} to series {was.series_id} was planned ({was.token!r}) and is gone. "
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


def series_keys(session: Session, series_ids: Iterable[UUID]) -> dict[UUID, tuple[str, ...]]:
    """READ ONLY. Every folded name of each series, its key first; empty before the series tables exist. The columns
    are those of migration e1f2a3b4c5d6, so a schema from before the owner's rulings is read too."""
    ids = sorted(set(series_ids), key=str)
    if not ids or not has_series_tables(session):
        return {}
    rows = session.execute(
        select(service.SERIES.c.id, service.SERIES.c.match_key, service.SERIES.c.alias_keys).where(
            service.SERIES.c.id.in_(ids)
        )
    ).all()
    return {series_id: (key, *(aliases or ())) for series_id, key, aliases in rows}


def position_conflicts(series_by_work: SeriesByWork, work_ids: Sequence[UUID]) -> list[str]:
    """One line per pair of `work_ids` and series in which the two links contradict each
    other (`LinkPlace.contradicts`: different places, both with a position; or a compilation
    beside a single volume). A cluster that has one is never merged."""
    lines = []
    for index, a in enumerate(work_ids):
        for b in work_ids[index + 1 :]:
            first, second = series_by_work.get(a, {}), series_by_work.get(b, {})
            for series_id in sorted(set(first) & set(second), key=str):
                (name, place_a), (_name, place_b) = first[series_id], second[series_id]
                if place_a.contradicts(place_b):
                    lines.append(
                        f"{a} and {b} are {place_a.differs_from(place_b)} the series {name!r} ({series_id}): "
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
