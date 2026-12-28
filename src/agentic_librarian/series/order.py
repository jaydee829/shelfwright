"""Whether a series' order matters (GH #300, ADR-111): the data rule, the table that joins it
with the scout's answer, and every write of the `order_*` columns of `series`.

INVARIANT: this module is the only writer of `series.order_matters`, `order_decided_by`,
`order_decided_at`, `order_reason` and `order_evidence`. Two callers write them: the order
report's reviewed apply (etl/series_order.py) and the task of a newly stored series
(enrichment/new_series_order.py, ADR-119). Nothing here calls a model, the network or an
embedder, and no function commits: the caller owns the transaction.

WHO MAY DECIDE (the stored-judgement pattern of trope_vocab/service.py). Three deciders,
held to these values by the database (`ck_series_order_decided_by`):
- `data`: the universe rule below agreed with the scout that order does not matter;
- `scout`: the grounded model answered alone (the data rule said nothing);
- `owner`: the owner's ruling.
A model decision (`data` or `scout`) may only decide a row nobody has decided, and never a
row ruled not a series: the statement itself says so in its WHERE, so a row decided between
a plan and its apply changes nothing and the apply refuses. The owner may decide any row,
naming the decision he replaces, and may put a row back as a new row starts (`clear`).
A row with no decision counts as "order matters" (`order_matters` defaults to true).

`order_evidence` keeps what each decider last said ({"data": ..., "scout": ..., "owner":
...}), also when nothing was decided (the deciders disagreed, or the scout was unsure), so a
series is not asked twice and the owner sees both answers when he rules. It holds catalog
and web data only.

THE CLAIM (ADR-119). While the task of a new series asks, `order_evidence[ASKING]` holds its
token and the time, beside whatever the row kept: no second task asks about the series, and an
answer is written only while the claim that asked for it still stands. A claim decides nothing
and is no part of what the deciders said: readers drop it (`without_claim`). One older than
`CLAIM_LEASE_SECONDS` is a run that died, and the next task takes it over. The order report
neither takes a claim nor heeds one.

THE DATA RULE ("is it a universe list?", the design's (a)), on Hardcover's series-side request
(`etl/series_order.py`, checked live on 2026-12-26):
1. the series' main volumes: a whole-number position of 1 or more, not a compilation, one book
   per position (the first one Hardcover lists there; the request orders by readers);
2. a main volume SITS IN A SMALLER SERIES when it is also a main volume of another series
   whose main-book count (`primary_books_count`) is known, above 0 and smaller than this
   series' own (a link to a duplicate row Hardcover marks is read as its canonical series);
3. a universe list has at least `MIN_MAIN_VOLUMES` main volumes and MORE than half of them sit
   in a smaller series. Otherwise the rule says nothing.
It says nothing, too, for a series with no Hardcover id, one Hardcover now marks a duplicate,
and one with no main-book count. Its named blind spots (the design's list) are a loose
series with no sub-series, sub-series Hardcover has not entered, an umbrella whose parts are
read in order (seen live: "The Realm of the Elderlings", 16 of 16) and two numberings of the
same books (a near-duplicate list, or a duplicate row Hardcover has not marked canonical,
counts as a smaller series). The scout's answer is the check on the third; the report lists
pairs of series that share most of their books for the fourth.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, Text, case, cast, func, null, or_, select, true, update
from sqlalchemy.dialects.postgresql import JSONB

from agentic_librarian.db.models import SERIES_ORDER_DECIDERS
from agentic_librarian.series.service import SERIES

DATA, SCOUT, OWNER = SERIES_ORDER_DECIDERS
MODEL_DECIDERS = (DATA, SCOUT)

MATTERS = "matters"
DOES_NOT_MATTER = "does_not_matter"
UNSURE = "unsure"
SCOUT_ANSWERS = (MATTERS, DOES_NOT_MATTER, UNSURE)

UNIVERSE_LIST = "universe_list"
# The design's two numbers (its "(call)"): a list must be long enough for sub-series to be a
# pattern, and most of it must be sub-series.
MIN_MAIN_VOLUMES = 4

# Why a series is listed for the owner's ruling.
DISAGREE = "data_and_scout_disagree"
SCOUT_UNSURE = "scout_unsure"

REASON_MAX = 300
MAX_POSITION = Decimal(1_000_000)
# The key of `order_evidence` an owner's clear writes (`clear_statement`).
CLEARED_AT = "cleared_at"
# The key a claim writes (`claim_statement`), and how long a claim keeps others out: the longest
# a request can live on Cloud Run (its default 300 s, which deploy.yml leaves as it is).
ASKING = "asking"
CLAIM_LEASE_SECONDS = 300


class OrderWriteError(ValueError):
    """A write the rules forbid; nothing was written."""


# --- Hardcover's series-side answer -----------------------------------------------------------------


def _place(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        place = Decimal(str(value))
    except InvalidOperation:
        return None
    # No series has a millionth volume; a larger number is junk, and its text would be huge.
    return place if place.is_finite() and abs(place) < MAX_POSITION else None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(place: Decimal | None) -> str | None:
    return None if place is None else format(place.normalize(), "f")


@dataclass(frozen=True)
class OtherLink:
    """One series a volume is in (its own list included), as the series-side answer gives it."""

    series_id: int
    position: Decimal | None
    compilation: bool
    primary_books_count: int | None

    def to_json(self) -> list[Any]:
        return [self.series_id, _text(self.position), self.compilation, self.primary_books_count]

    @classmethod
    def from_json(cls, raw: object) -> OtherLink:
        if not (isinstance(raw, list) and len(raw) == 4 and _count(raw[0]) is not None and isinstance(raw[2], bool)):
            raise ValueError(f"a recorded series link is malformed: {raw!r}")
        return cls(raw[0], _place(raw[1]), raw[2], _count(raw[3]))


@dataclass(frozen=True)
class Volume:
    """One book of the series, at one position, with every series it is in."""

    book_id: int | None
    title: str
    position: Decimal | None
    compilation: bool
    others: tuple[OtherLink, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "book_id": self.book_id,
            "title": self.title,
            "position": _text(self.position),
            "compilation": self.compilation,
            "series": [link.to_json() for link in self.others],
        }

    @classmethod
    def from_json(cls, raw: object) -> Volume:
        if not (
            isinstance(raw, dict)
            and isinstance(raw.get("title"), str)
            and isinstance(raw.get("compilation"), bool)
            and isinstance(raw.get("series"), list)
        ):
            raise ValueError(f"a recorded volume is malformed: {raw!r}")
        return cls(
            _count(raw.get("book_id")),
            raw["title"],
            _place(raw.get("position")),
            raw["compilation"],
            tuple(OtherLink.from_json(item) for item in raw["series"]),
        )


@dataclass(frozen=True)
class SeriesBooks:
    """Hardcover's answer to the series-side request, as the rule reads it."""

    series_id: int
    name: str
    primary_books_count: int | None
    canonical_id: int | None
    volumes: tuple[Volume, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "series_id": self.series_id,
            "name": self.name,
            "primary_books_count": self.primary_books_count,
            "canonical_id": self.canonical_id,
            "volumes": [volume.to_json() for volume in self.volumes],
        }

    @classmethod
    def from_json(cls, raw: object) -> SeriesBooks:
        if not (
            isinstance(raw, dict)
            and _count(raw.get("series_id")) is not None
            and isinstance(raw.get("name"), str)
            and isinstance(raw.get("volumes"), list)
        ):
            raise ValueError(f"a recorded series answer is malformed: {str(raw)[:200]}")
        return cls(
            raw["series_id"],
            raw["name"],
            _count(raw.get("primary_books_count")),
            _count(raw.get("canonical_id")),
            tuple(Volume.from_json(item) for item in raw["volumes"]),
        )


def _link_of(raw: object) -> OtherLink | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("series"), dict):
        return None
    series = raw["series"]
    canonical = series.get("canonical")
    # A link to a duplicate series row is a link to its canonical series, when that came back
    # (the scout's own rule, `HardcoverScout._series_links`).
    if isinstance(canonical, dict) and _count(canonical.get("id")) is not None:
        series = canonical
    series_id = _count(series.get("id"))
    if series_id is None:
        return None
    return OtherLink(
        series_id,
        _place(raw.get("position")),
        raw.get("compilation") is True,
        _count(series.get("primary_books_count")),
    )


def series_books_of(raw: Mapping[str, Any]) -> SeriesBooks:
    """One `series` row of the series-side request, parsed.

    Raises:
        ValueError: The row has no numeric id or no list of books.
    """
    series_id = _count(raw.get("id"))
    if series_id is None or not isinstance(raw.get("book_series"), list):
        raise ValueError("the series answer has no id or no list of books")
    volumes = []
    for entry in raw["book_series"]:
        if not isinstance(entry, dict):
            continue
        book = entry.get("book") if isinstance(entry.get("book"), dict) else {}
        others = book.get("book_series") if isinstance(book.get("book_series"), list) else []
        volumes.append(
            Volume(
                _count(book.get("id")),
                book.get("title") if isinstance(book.get("title"), str) else "",
                _place(entry.get("position")),
                entry.get("compilation") is True,
                tuple(link for link in (_link_of(item) for item in others) if link is not None),
            )
        )
    name = raw.get("name") if isinstance(raw.get("name"), str) else ""
    return SeriesBooks(
        series_id, name, _count(raw.get("primary_books_count")), _count(raw.get("canonical_id")), tuple(volumes)
    )


# --- the data rule --------------------------------------------------------------------------------


@dataclass(frozen=True)
class DataVerdict:
    """What the data rule said: `UNIVERSE_LIST` or None (nothing), with its counts and reason."""

    verdict: str | None
    main_volumes: int
    in_smaller: int
    reason: str

    def to_json(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict,
            "main_volumes": self.main_volumes,
            "in_smaller": self.in_smaller,
            "reason": self.reason,
        }

    @classmethod
    def from_json(cls, raw: object) -> DataVerdict:
        if not (
            isinstance(raw, dict)
            and raw.get("verdict") in (UNIVERSE_LIST, None)
            and _count(raw.get("main_volumes")) is not None
            and _count(raw.get("in_smaller")) is not None
            and isinstance(raw.get("reason"), str)
            and raw["reason"]
        ):
            raise ValueError(f"a recorded data verdict is malformed: {raw!r}")
        return cls(raw["verdict"], raw["main_volumes"], raw["in_smaller"], raw["reason"])


def _main(place: Decimal | None, compilation: bool) -> bool:
    return place is not None and not compilation and place >= 1 and place == place.to_integral_value()


def main_volumes(books: SeriesBooks) -> list[Volume]:
    """The series' main volumes, one per position, in Hardcover's order."""
    seen: set[Decimal] = set()
    found = []
    for volume in books.volumes:
        if _main(volume.position, volume.compilation) and volume.position not in seen:
            seen.add(volume.position)
            found.append(volume)
    return found


def no_hardcover_verdict() -> DataVerdict:
    """The rule's word on a series with no Hardcover id: nothing."""
    return DataVerdict(None, 0, 0, "the series has no Hardcover id")


def universe_verdict(books: SeriesBooks) -> DataVerdict:
    """The data rule (the module docstring)."""
    if books.canonical_id is not None:
        return DataVerdict(None, 0, 0, f"Hardcover marks this series a duplicate of series {books.canonical_id}")
    size = books.primary_books_count
    if size is None:
        return DataVerdict(None, 0, 0, "Hardcover gives no main-book count for this series")
    mains = main_volumes(books)

    def in_smaller(volume: Volume) -> bool:
        return any(
            link.series_id != books.series_id
            and _main(link.position, link.compilation)
            and link.primary_books_count is not None
            and 0 < link.primary_books_count < size
            for link in volume.others
        )

    inner = sum(1 for volume in mains if in_smaller(volume))
    universe = len(mains) >= MIN_MAIN_VOLUMES and 2 * inner > len(mains)
    return DataVerdict(
        UNIVERSE_LIST if universe else None,
        len(mains),
        inner,
        f"{inner} of {len(mains)} main volumes are in smaller series",
    )


# --- the scout's answer and the table ---------------------------------------------------------------


def clean_reason(value: object, what: str = "reason") -> str:
    """One line of at most `REASON_MAX` characters.

    Raises:
        OrderWriteError: Empty, or more than one line.
    """
    if not isinstance(value, str) or not value.strip():
        raise OrderWriteError(f"the {what} must be one line of text")
    line = value.strip()
    if "\n" in line or "\r" in line:
        raise OrderWriteError(f"the {what} must be one line, not several")
    return line[:REASON_MAX]


@dataclass(frozen=True)
class ScoutAnswer:
    """The scout's valid answer: `MATTERS`, `DOES_NOT_MATTER` or `UNSURE`, one line of reason,
    and what the call reports about itself (model, prompt version, searches, sources)."""

    answer: str
    reason: str
    evidence: Mapping[str, Any]

    def to_json(self) -> dict[str, Any]:
        return {"answer": self.answer, "reason": self.reason, **dict(self.evidence)}

    @classmethod
    def from_json(cls, raw: object) -> ScoutAnswer:
        if not isinstance(raw, dict) or raw.get("answer") not in SCOUT_ANSWERS:
            raise ValueError(f"a recorded scout answer is malformed: {raw!r}")
        try:
            reason = clean_reason(raw.get("reason"))
        except OrderWriteError as error:
            raise ValueError(f"a recorded scout answer is malformed: {raw!r}") from error
        rest = {key: value for key, value in raw.items() if key not in ("answer", "reason")}
        return cls(raw["answer"], reason, rest)


@dataclass(frozen=True)
class Decision:
    """One row of the design's table.

    Attributes:
        order_matters: The flag to set; None when nothing is decided (both answers are kept).
        decided_by: `DATA` or `SCOUT`; None when nothing is decided.
        reason: The decider's reason; None when nothing is decided.
        for_owner: `DISAGREE` or `SCOUT_UNSURE` when the series waits for the owner's ruling.
    """

    order_matters: bool | None
    decided_by: str | None
    reason: str | None
    for_owner: str | None


def decide(data: DataVerdict, scout: ScoutAnswer | None) -> Decision | None:
    """The design's table ("How the flag is set"). None when the scout gave no valid answer:
    nothing is stored, and the next run asks again."""
    if scout is None:
        return None
    if scout.answer == UNSURE:
        return Decision(None, None, None, SCOUT_UNSURE)
    if data.verdict == UNIVERSE_LIST:
        if scout.answer == DOES_NOT_MATTER:
            return Decision(False, DATA, data.reason, None)
        return Decision(None, None, None, DISAGREE)
    return Decision(scout.answer == MATTERS, SCOUT, scout.reason, None)


def evidence_of(data: DataVerdict, scout: ScoutAnswer) -> dict[str, Any]:
    """What the two deciders said, as `order_evidence` keeps it."""
    return {"data": data.to_json(), "scout": scout.to_json()}


def put_to_both(evidence: object) -> bool:
    """Whether stored evidence holds both deciders' answers (the series is not asked again)."""
    return (
        isinstance(evidence, dict)
        and isinstance(evidence.get("data"), dict)
        and isinstance(evidence.get("scout"), dict)
    )


# --- the only writer -----------------------------------------------------------------------------


def _decided_by_is(was: str | None):
    return SERIES.c.order_decided_by.is_(None) if was is None else SERIES.c.order_decided_by == was


def decision_statement(
    series_id: UUID,
    *,
    order_matters: bool,
    decided_by: str,
    reason: str,
    evidence: Mapping[str, Any],
    was_decided_by: str | None = None,
):
    """Set the flag. A model decider may only decide a row nobody decided and that is not
    ruled out; the owner names the decider he replaces (None for none).

    Raises:
        OrderWriteError: An unknown decider, a reason that is not one line, or a model
            decision of a row someone decided.
    """
    if decided_by not in SERIES_ORDER_DECIDERS:
        raise OrderWriteError(f"decided_by must be one of {SERIES_ORDER_DECIDERS}, not {decided_by!r}")
    reason = clean_reason(reason)
    where = [SERIES.c.id == series_id, _decided_by_is(was_decided_by)]
    if decided_by in MODEL_DECIDERS:
        if was_decided_by is not None:
            raise OrderWriteError("a model decision may decide only rows nobody decided")
        where.append(SERIES.c.not_a_series_at.is_(None))
    return (
        update(SERIES)
        .where(*where)
        .values(
            order_matters=order_matters,
            order_decided_by=decided_by,
            order_decided_at=func.now(),
            order_reason=reason,
            order_evidence=dict(evidence),
        )
    )


def answers_statement(series_id: UUID, evidence: Mapping[str, Any]):
    """Keep both answers on a row nobody decided, deciding nothing (a disagreement, or an
    unsure scout: order matters stays in force)."""
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, SERIES.c.order_decided_by.is_(None), SERIES.c.not_a_series_at.is_(None))
        .values(order_evidence=dict(evidence))
    )


def clear_statement(series_id: UUID, *, was_decided_by: str | None):
    """The owner's undo: the row as a new row starts (order matters, no decision, no answers
    kept), with the time of the clear in `order_evidence[CLEARED_AT]`, so the next order report
    asks both deciders afresh and does not replay answers kept from before."""
    return (
        update(SERIES)
        .where(SERIES.c.id == series_id, _decided_by_is(was_decided_by))
        .values(
            order_matters=true(),
            order_decided_by=null(),
            order_decided_at=null(),
            order_reason=null(),
            # Stamped, not emptied: the order report replays no answer kept from before this
            # clear (a checkpoint line records the stamp it was asked under).
            order_evidence=func.jsonb_build_object(CLEARED_AT, func.now()),
        )
    )


def claim_of(evidence: object) -> str | None:
    """The token of the claim in a row's evidence, or None. It may be past its lease."""
    claim = evidence.get(ASKING) if isinstance(evidence, dict) else None
    token = claim.get("token") if isinstance(claim, dict) else None
    return token if isinstance(token, str) else None


def without_claim(evidence: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A row's evidence as the deciders and the owner left it; None when it held only a claim."""
    if evidence is None:
        return None
    kept = {key: value for key, value in evidence.items() if key != ASKING}
    return kept or (None if ASKING in evidence else {})


def claim_statement(series_id: UUID, token: str):
    """Claim a series for one round of questions: one row changed, or none when someone decided
    it, it is ruled out, or another claim is younger than the lease. A second claimer waits for
    the first one's commit and then finds its claim. The database's clock times the lease."""
    claimed_at = SERIES.c.order_evidence[ASKING]["at"].astext
    kept = case(
        (func.jsonb_typeof(SERIES.c.order_evidence) == "object", SERIES.c.order_evidence), else_=cast({}, JSONB)
    )
    claim = func.jsonb_build_object(
        cast(ASKING, Text), func.jsonb_build_object("token", cast(token, Text), "at", func.now())
    )
    return (
        update(SERIES)
        .where(
            SERIES.c.id == series_id,
            SERIES.c.order_decided_by.is_(None),
            SERIES.c.not_a_series_at.is_(None),
            or_(
                claimed_at.is_(None),
                cast(claimed_at, DateTime(timezone=True)) < func.now() - timedelta(seconds=CLAIM_LEASE_SECONDS),
            ),
        )
        .values(order_evidence=kept.op("||")(claim))
    )


def release_statement(series_id: UUID, token: str):
    """Take a claim off a row nobody decided, leaving what it kept: only the claim this token
    made."""
    return (
        update(SERIES)
        .where(
            SERIES.c.id == series_id,
            SERIES.c.order_decided_by.is_(None),
            SERIES.c.order_evidence[ASKING]["token"].astext == token,
        )
        .values(order_evidence=func.nullif(SERIES.c.order_evidence.op("-")(cast(ASKING, Text)), cast({}, JSONB)))
    )


ORDER_COLUMNS = (
    SERIES.c.id,
    SERIES.c.order_matters,
    SERIES.c.order_decided_by,
    SERIES.c.order_reason,
    SERIES.c.order_evidence,
    SERIES.c.not_a_series_at,
)


def lock_rows_statement(series_ids: Sequence[UUID]):
    """The rows an apply writes, locked in id order until it commits: a decision made meanwhile
    waits. FOR NO KEY UPDATE, so a `work_series` insert's foreign-key check (FOR KEY SHARE) on
    one of these rows does not wait; an UPDATE of a row's unique Hardcover id (an adoption) does."""
    return (
        select(*ORDER_COLUMNS)
        .where(SERIES.c.id.in_(list(series_ids)))
        .order_by(SERIES.c.id)
        .with_for_update(key_share=True)
    )


def record_decision(session, series_id: UUID, **values: Any) -> int:
    """`decision_statement`, executed. Returns the rows changed (1, or 0 when the row was
    decided meanwhile or is gone)."""
    return session.execute(decision_statement(series_id, **values)).rowcount


def record_answers(session, series_id: UUID, evidence: Mapping[str, Any]) -> int:
    """`answers_statement`, executed. Returns the rows changed."""
    return session.execute(answers_statement(series_id, evidence)).rowcount


def clear_decision(session, series_id: UUID, *, was_decided_by: str | None) -> int:
    """`clear_statement`, executed. Returns the rows changed."""
    return session.execute(clear_statement(series_id, was_decided_by=was_decided_by)).rowcount


def claim(session, series_id: UUID, token: str) -> bool:
    """`claim_statement`, executed. Whether the series is now this token's to ask about."""
    return session.execute(claim_statement(series_id, token)).rowcount == 1


def release_claim(session, series_id: UUID, token: str) -> int:
    """`release_statement`, executed. Returns the rows changed (0: the claim no longer stood)."""
    return session.execute(release_statement(series_id, token)).rowcount
