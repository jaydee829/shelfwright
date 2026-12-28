"""The title label against Hardcover's series links, and the vote that settles a disagreement
(GH #300, ADR-104). Pure: no database, no network.

A Goodreads export writes a book's series into its title: "Unsouled (Cradle, #1)". Hardcover
lists every series a book is in. When both speak, each entry of the label is compared with
Hardcover's links by key (`names.series_key`).

A DISAGREEMENT is one of two things:
- `ANOTHER_POSITION`: Hardcover has the label's series, at another place: another position,
  or a compilation (a range, or a link Hardcover marks as one) where the label has a single
  volume, or the other way round. Book 1 and the boxed set that starts at book 1 are two
  different volumes.
- `ANOTHER_SERIES`: Hardcover lists one or more series and none of them is the label's.

NOT a disagreement: the label names one of several series Hardcover lists; the names differ
only by what the key drops; the names differ only by one trailing Duet, Duology, Trilogy,
Quartet, Saga or Series AND the place is the same (`_same_but_a_kind_word`; the owner,
2026-12-25: Hardcover's link is stored, under Hardcover's name); Hardcover has no position and both are the same kind of volume
(the label's place is taken); both are a compilation from the same position and only one says
where it ends (that end is taken; in both of these the stored link's `source` is the label,
which gave the place);
Hardcover gave no links at all, which is no answer, not "in no series" (the label is then
used alone).

TWO OF THREE. On a disagreement Open Library is the third source (`names.open_library_claims`):

| the dispute      | Open Library says                         | stored                                         | outcome              |
|------------------|-------------------------------------------|------------------------------------------------|----------------------|
| another position | the series at Hardcover's position        | all of Hardcover's links                       | `LABEL_OUTVOTED`     |
| another position | the series at the label's position        | Hardcover's links, this one at the label's     | `HARDCOVER_OUTVOTED` |
|                  |                                           | position (source label, agreed_with OL)        |                      |
| another series   | the label's series (also when it names    | Hardcover's links and the label's entry        | `SECOND_NAME`        |
|                  | one of Hardcover's too)                   | (source label, agreed_with OL)                 |                      |
| another series   | one of Hardcover's (at Hardcover's        | all of Hardcover's links                       | `LABEL_OUTVOTED`     |
|                  | position, when both give one), not the    |                                                |                      |
|                  | label's                                   |                                                |                      |
| either           | no series, or one that agrees with        | NOTHING for the book                           | `NO_TWO_AGREE`       |
|                  | neither, or both positions                |                                                |                      |
| another position | the label's position, when Hardcover      | NOTHING for the book                           | `NO_TWO_AGREE`       |
|                  | lists SEVERAL series under the label's    |                                                |                      |
|                  | key (which of them would be rewritten?)   |                                                |                      |
| either           | no answer (`claims is None`)              | NOTHING for the book, for now                  | `NOT_SETTLED`        |
| another position | anything, when the book is a later volume | NOTHING for the book                           | `NO_TWO_AGREE`       |
|                  | TITLED AS ITS SERIES ("Saga (Saga, #2)")  |                                                |                      |

"Nothing for the book" is none of its links, Hardcover's undisputed ones included: a dispute
nobody can settle is also a sign that one record may be the wrong book. The exception is a
label with several entries of which one AGREES with Hardcover: the two sources then already
agree about the book, Hardcover's other links are stored, and only the disputed series is
left out.

A claim with a position supports a side only at that side's position, and only when that
side is a single volume: Open Library gives one number, which cannot corroborate a range
("#1-3") or a compilation, so neither is ever stored as settled on the strength of it. A
claim with no position (a subject) supports a series and can never settle a position.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from agentic_librarian.series import names
from agentic_librarian.series.names import (
    MAX_NAME_CHARS,
    OPEN_LIBRARY,
    SeriesClaim,
    SeriesLink,
    series_key,
    subjects_work_key,
)

ANOTHER_POSITION = "another_position"
ANOTHER_SERIES = "another_series"

LABEL_OUTVOTED = "label_outvoted"
HARDCOVER_OUTVOTED = "hardcover_outvoted"
SECOND_NAME = "possible_second_name"
NO_TWO_AGREE = "no_two_agree"
NOT_SETTLED = "not_settled"
# The outcomes that leave a series, or the whole book, with nothing stored.
OPEN_OUTCOMES = frozenset({NO_TWO_AGREE, NOT_SETTLED})


@dataclass(frozen=True)
class Dispute:
    """One label entry Hardcover does not agree with.

    Attributes:
        kind: `ANOTHER_POSITION` or `ANOTHER_SERIES`.
        label: The label's entry.
        hardcover: For another position, Hardcover's links to the label's series; for another
            series, all of Hardcover's links.
    """

    kind: str
    label: SeriesLink
    hardcover: tuple[SeriesLink, ...]


@dataclass(frozen=True)
class Ruling:
    """A dispute and how the vote came out (one of the outcome constants)."""

    dispute: Dispute
    outcome: str


@dataclass(frozen=True)
class SeriesPlan:
    """The links to store for one book, and what was decided on the way.

    Attributes:
        links: Every link to write. Empty when no source has a series, or when a dispute
            was left open.
        rulings: One per dispute, in the label's order. Empty when nothing was disputed.
    """

    links: tuple[SeriesLink, ...]
    rulings: tuple[Ruling, ...] = ()

    @property
    def withheld(self) -> bool:
        """Whether a dispute was left open, so a series (or the whole book) got nothing."""
        return any(ruling.outcome in OPEN_OUTCOMES for ruling in self.rulings)


def _same_place(a: SeriesLink, b: SeriesLink) -> bool:
    """Whether two links put the book at one place: the same position, both a single volume
    or both a compilation, and the same end (or one compilation gives no end)."""
    if a.position != b.position or a.is_compilation != b.is_compilation:
        return False
    return a.position_end == b.position_end or (a.is_compilation and None in (a.position_end, b.position_end))


def _agrees(entry: SeriesLink, link: SeriesLink) -> bool:
    """Whether a label entry and a Hardcover link to its series say the same thing: the same
    place, or Hardcover gives no position and both are the same kind of volume. "No position"
    is not agreement about the kind: a link Hardcover marks as a compilation does not agree
    with a single-volume label, nor the other way round."""
    if link.position is None:
        return link.is_compilation == entry.is_compilation
    return _same_place(entry, link)


def _same_but_a_kind_word(entry: SeriesLink, link: SeriesLink) -> bool:
    """Whether a label entry and one of Hardcover's links for the SAME BOOK name one series
    whose names differ only by a trailing Duet, Duology, Trilogy, Quartet, Saga or Series, at
    the same place (the owner, 2026-12-25). The place must be EQUAL, not merely compatible: a
    label's "#0" against Hardcover's 0.5 is a dispute (the owner ruled one such book 0.5), and
    so is a link with no position. Hardcover's link is then stored as Hardcover gives it; the
    label's name is not stored, no row is renamed and no two rows are joined by this.

    What it changes in practice: it is asked only when the keys DIFFER, and the key already
    drops one trailing Series, Saga, Trilogy, Duology or Quartet, so it adds "Duet" and stacked
    words ("Saga Series"). Pairs whose keys match keep the old rule, where a position on one
    side only is enough: no pair that agreed before now disagrees."""
    return (
        link.position is not None
        and names.without_kind_word(entry.key) == names.without_kind_word(link.key)
        and _same_place(entry, link)
    )


def find_disputes(label: Sequence[SeriesLink], hardcover: Sequence[SeriesLink]) -> list[Dispute]:
    """The label entries Hardcover's links do not agree with (the module docstring's rule).

    Args:
        label: The label's entries (`names.label_links`).
        hardcover: Hardcover's links; with none there is nothing to disagree with.
    """
    if not hardcover:
        return []
    disputes = []
    for entry in label:
        same_series = tuple(link for link in hardcover if link.key == entry.key)
        if not same_series and any(_same_but_a_kind_word(entry, link) for link in hardcover):
            continue
        if not same_series:
            disputes.append(Dispute(ANOTHER_SERIES, entry, tuple(hardcover)))
        elif not any(_agrees(entry, link) for link in same_series):
            disputes.append(Dispute(ANOTHER_POSITION, entry, same_series))
    return disputes


def subjects_wanted(label: Sequence[SeriesLink], hardcover: Sequence[SeriesLink] | None, record: object) -> str | None:
    """The Open Library work whose subjects the vote needs, or None: the ONE request the vote
    can add to what the scouts already fetched. One rule for the fast pass and the backfill.

    Wanted only when the label names a series Hardcover does not list for the book ("another
    series") and no claim of the record is about the label's series or one of Hardcover's
    (`names.subjects_work_key`). Never for "another position": a subject names a series and
    cannot settle a position.

    Args:
        label: The label's entries.
        hardcover: Hardcover's links; None or empty is no answer, so nothing is disputed.
        record: `OpenLibraryScout`'s `open_library_series` for a record the guard accepted.
    """
    in_dispute = {d.label.key for d in find_disputes(label, hardcover or []) if d.kind == ANOTHER_SERIES}
    if not in_dispute:
        return None
    return subjects_work_key(record, in_dispute | {link.key for link in hardcover or []})


def _backs(claim: SeriesClaim, link: SeriesLink) -> bool:
    """Whether a claim of Open Library's supports a link: the same series, and, when the
    claim gives a position, the link a single volume, at that number if it has one. A
    claim's one number never corroborates a range or a compilation, placed or not."""
    if claim.key != link.key:
        return False
    if claim.position is None:
        return True
    if link.is_compilation or link.position_end is not None:
        return False
    return link.position is None or claim.position == link.position


def _names_hardcovers(claim: SeriesClaim, link: SeriesLink) -> bool:
    """Whether a claim of Open Library's names one of Hardcover's series for the book, in an
    "another series" dispute: the same series, "at Hardcover's position, when it gives one"
    (the design's table). When either gives no position there is none to compare, and the
    series alone counts, whatever kind of volume Hardcover's link is: Hardcover's links are
    stored as Hardcover gives them, so nothing of the claim's is attached to them. When both
    give a position, the claim's number must be Hardcover's, and it never corroborates a
    range or a compilation placed there (as in `_backs`)."""
    if claim.key != link.key:
        return False
    if claim.position is None or link.position is None:
        return True
    return not link.is_compilation and link.position_end is None and claim.position == link.position


def titled_as_its_series(title: object, entry: SeriesLink) -> bool:
    """Whether a book's title, without its label, is the name of the label's own series while
    the label says it is NOT the first single volume: "Saga (Saga, #2)", "Mistborn (Mistborn,
    #1-3)". Every source is searched for the title without its label (`record_guard.
    search_title`), so for such a book they are all asked for "Saga" and all find volume 1:
    what they say about the position is about another book."""
    if not isinstance(title, str) or len(title) > 2 * MAX_NAME_CHARS:
        return False
    cut = title.rstrip().rfind("(")
    if cut <= 0 or series_key(title[:cut]) != entry.key:
        return False
    return not (entry.position == 1 and entry.position_end is None and not entry.is_compilation)


def _rule(dispute: Dispute, claims: Sequence[SeriesClaim] | None, title: object = None) -> str:
    entry = dispute.label
    if dispute.kind == ANOTHER_POSITION and titled_as_its_series(title, entry):
        # No source was asked about THIS volume, so no two of them can agree about it,
        # whatever they say and whether or not Open Library answered (asking again would
        # ask the same question). Nothing is stored; the book is for the owner.
        return NO_TWO_AGREE
    if claims is None:
        return NOT_SETTLED
    if dispute.kind == ANOTHER_POSITION:
        # The series is not in question, so only a claim that gives a position says anything.
        placed = [claim for claim in claims if claim.position is not None]
        for_label = any(_backs(claim, entry) for claim in placed)
        for_hardcover = any(_backs(claim, link) for link in dispute.hardcover for claim in placed)
        if for_hardcover and not for_label:
            return LABEL_OUTVOTED
        if for_label and not for_hardcover:
            # The one outcome that REWRITES Hardcover's links. When Hardcover lists several
            # series under the label's key ("Mistborn" and "The Mistborn Saga"), nothing says
            # which of them the label and Open Library mean, and every one of them would be
            # moved to the label's position: for the owner instead.
            several = len({link.hardcover_series_id for link in dispute.hardcover}) > 1
            return NO_TWO_AGREE if several else HARDCOVER_OUTVOTED
        return NO_TWO_AGREE
    # Another series. The label's entry would be stored as settled, so its place must be
    # backed too (`_backs`). Hardcover's side: `_names_hardcovers`.
    if any(_backs(claim, entry) for claim in claims):
        return SECOND_NAME
    if any(_names_hardcovers(claim, link) for link in dispute.hardcover for claim in claims):
        return LABEL_OUTVOTED
    return NO_TWO_AGREE


def plan_links(
    label: Sequence[SeriesLink],
    hardcover: Sequence[SeriesLink] | None,
    claims: Sequence[SeriesClaim] | None = None,
    *,
    title: object = None,
) -> SeriesPlan:
    """The series links to store for one book.

    Args:
        label: The entries of the title's label (`names.label_links`); empty for a bare title.
        hardcover: Hardcover's links (`names.hardcover_links`). None or empty is no answer.
        claims: Open Library's series for the book (`names.open_library_claims`); None when
            it gave no answer. Read only when there is a dispute.
        title: The book's title as stored, label included. With it, a disputed position of
            a later volume titled as its series is never settled (`titled_as_its_series`).
    """
    label = list(label)
    if not hardcover:
        return SeriesPlan(tuple(label))
    by_key = {entry.key: entry for entry in label}
    links = []
    for link in hardcover:
        entry = by_key.get(link.key)
        # In both cases below the stored place is the label's statement, so the label is the
        # link's source (`SeriesLink.source`); Hardcover's id still says which series it is.
        if entry is not None and link.position is None and _agrees(entry, link):
            # One side has the series with no position: the other's is taken.
            link = replace(
                link,
                position=entry.position,
                position_end=entry.position_end,
                position_text=entry.position_text,
                is_compilation=link.is_compilation or entry.is_compilation,
                source=entry.source,
            )
        elif entry is not None and link.position_end is None and entry.position_end and _same_place(entry, link):
            # Both a compilation from the same position; only the label says where it ends.
            link = replace(
                link, position_end=entry.position_end, position_text=entry.position_text, source=entry.source
            )
        links.append(link)
    disputes = find_disputes(label, hardcover)
    if not disputes:
        return SeriesPlan(tuple(links))
    rulings = tuple(Ruling(dispute, _rule(dispute, claims, title)) for dispute in disputes)
    an_entry_agrees = len(disputes) < len(label)
    if any(ruling.outcome in OPEN_OUTCOMES for ruling in rulings) and not an_entry_agrees:
        return SeriesPlan((), rulings)
    for ruling in rulings:
        entry = ruling.dispute.label
        if ruling.dispute.kind == ANOTHER_SERIES:
            if ruling.outcome == SECOND_NAME:
                links.append(replace(entry, agreed_with=OPEN_LIBRARY))
        elif ruling.outcome == HARDCOVER_OUTVOTED:
            links = [
                replace(
                    link,
                    position=entry.position,
                    position_end=entry.position_end,
                    position_text=entry.position_text,
                    is_compilation=entry.is_compilation,
                    source=entry.source,
                    agreed_with=OPEN_LIBRARY,
                )
                if link.key == entry.key
                else link
                for link in links
            ]
        elif ruling.outcome in OPEN_OUTCOMES:
            links = [link for link in links if link.key != entry.key]
    return SeriesPlan(tuple(links), rulings)


def _place(link: SeriesLink) -> str:
    return f"{link.name!r} #{link.position_text or '?'}"


def describe(plan: SeriesPlan) -> list[str]:
    """One line per ruling, for a log or a report: series names and positions only."""
    return [
        f"{ruling.dispute.kind} {_place(ruling.dispute.label)} vs Hardcover "
        f"{', '.join(_place(link) for link in ruling.dispute.hardcover)}: {ruling.outcome}"
        for ruling in plan.rulings
    ]
