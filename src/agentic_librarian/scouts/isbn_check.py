"""Is the ISBN about to be stored this book's? A second source decides (GH #201, ADR-083).

By the time an ISBN reaches this check it has passed everything ADR-075 asks of it: it comes
from a record the record guard accepted as the book asked for, from an English edition in the
medium asked for, and it is in an English-language registration group. What none of that
catches is a source filing a wrong ISBN under the right book. So before `ScoutManager.enrich`
stores an ISBN, another source is asked what book that ISBN is, and its answer is judged with
the record guard's own rule (`record_guard.judge_record`):

- AGREED: two sources supplied the same ISBN in this enrichment. Trusted, no extra call.
- CONFIRMED: a source that did not supply it resolves it to this book. Stored.
- REFUTED: a source resolves it to another title, a derivative (a study guide, a boxed set) or
  the same title by another author. Dropped, and the next source's ISBN, if any, is checked.
- UNCONFIRMED: no source asked has a record for it, the ones asked did not answer, the
  lookup budget ran out, or the answer was only a weak subtitle match that the guard would
  refuse for want of evidence rather than because it names another book. Stored, as it was
  before this check: the cross-check adds evidence and must not turn "Open Library lacks this
  ISBN" into "this book has no ISBN". The log line names it as unconfirmed.

Only the ISBN is affected. The rest of the record that supplied a refuted ISBN (its page
count, dates) has already passed the record guard and stays: that is ADR-083's residual.

Cost: at most `MAX_LOOKUPS` lookups per enrichment. Asked in `isbn_lookup_order` (Open
Library first: free and keyless; Google Books second: its daily quota), never the source that
supplied the ISBN.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentic_librarian.scouts.record_guard import contributor_names, judge_record, record_title, search_title

if TYPE_CHECKING:
    from agentic_librarian.scouts.metadata_scout import BaseScout

logger = logging.getLogger(__name__)

MAX_LOOKUPS = 2

AGREED, CONFIRMED, UNCONFIRMED, NONE = "agreed", "confirmed", "unconfirmed", "none"
REFUTED, UNKNOWN = "refuted", "unknown"


@dataclass(frozen=True)
class Decision:
    """What the cross-check decided.

    Attributes:
        isbn: The ISBN to store, or None when every candidate was refuted.
        status: AGREED, CONFIRMED, UNCONFIRMED, or NONE (nothing to store).
        lookups: How many lookups were sent.
        dropped: The ISBNs refuted, in the order they were checked.
    """

    isbn: str | None
    status: str
    lookups: int
    dropped: tuple[str, ...] = ()


def judge_lookup(record: dict, *, title: str, author: str) -> tuple[str, str | None]:
    """Whether a record found by ISBN is the book asked for.

    Returns:
        (CONFIRMED, None); (REFUTED, why) when the guard refuses it on its title, as a
        derivative or on its author; (UNKNOWN, why) when it refuses only a weak subtitle match.
        The title is judged as asked and as searched (`search_title`: without a Goodreads-style
        "(Series, #1)"), and the kinder verdict stands: the guard cuts a subtitle only from a
        title without that parenthetical, and a refusal here drops an ISBN.
    """
    # One record, no search around it: there is no direct match elsewhere among results.
    candidate = {**record, "direct_candidate": False}
    verdicts = []
    for asked in dict.fromkeys((title, search_title(title))):
        refusal = judge_record(candidate, title=asked, author=author)
        if refusal is None:
            return CONFIRMED, None
        verdicts.append((UNKNOWN if refusal.startswith("subtitle match:") else REFUTED, refusal))
    return next((v for v in verdicts if v[0] == UNKNOWN), verdicts[0])


def cross_check(
    candidates: list[tuple[str, str]],
    verifiers: list[BaseScout],
    *,
    title: str,
    author: str,
    max_lookups: int = MAX_LOOKUPS,
) -> Decision:
    """Pick the ISBN to store from the candidates the accepted records supplied.

    Args:
        candidates: (ISBN, source name) in source priority order, one per record that
            supplied an ISBN.
        verifiers: The sources that can look an ISBN up (`isbn_lookup_order` set).
        title: The title asked for.
        author: The author asked for.
        max_lookups: The most lookups to send.

    Returns:
        The decision. A candidate is stored when it is agreed, confirmed, or the first one
        that is not refuted; checking stops at the first such candidate.
    """
    suppliers: dict[str, set[str]] = {}
    for isbn, source in candidates:
        suppliers.setdefault(isbn, set()).add(source)
    if not suppliers:
        return Decision(None, NONE, 0)
    for isbn, sources in suppliers.items():
        if len(sources) >= 2:
            logger.info("ISBN %s agreed by %s for %r (GH #201)", isbn, sorted(sources), title)
            return Decision(isbn, AGREED, 0)

    ordered = sorted(verifiers, key=lambda scout: scout.isbn_lookup_order)
    lookups = 0
    dropped: list[str] = []
    for isbn, sources in suppliers.items():
        refuted = False
        unanswered = []
        for verifier in ordered:
            if verifier.source_name in sources:
                continue
            if lookups >= max_lookups:
                unanswered.append("lookup budget spent")
                break
            lookups += 1
            try:
                record = verifier.lookup_isbn(isbn)
            except Exception as error:  # noqa: BLE001 - a verifier that fails has said nothing
                unanswered.append(f"{verifier.source_name} did not answer ({error})")
                continue
            if not record:
                unanswered.append(f"{verifier.source_name} has no record")
                continue
            outcome, reason = judge_lookup(record, title=title, author=author)
            if outcome == CONFIRMED:
                logger.info(
                    "ISBN %s from %s confirmed by %s for %r (GH #201)",
                    isbn,
                    sorted(sources),
                    verifier.source_name,
                    title,
                )
                return Decision(isbn, CONFIRMED, lookups, tuple(dropped))
            if outcome == REFUTED:
                logger.warning(
                    "ISBN %s from %s dropped (%s): %s files it under %r by %r, the book asked for is %r by %r (GH #201)",
                    isbn,
                    sorted(sources),
                    reason,
                    verifier.source_name,
                    record_title(record.get("title"), record.get("subtitle")),
                    contributor_names(record),
                    title,
                    author,
                )
                dropped.append(isbn)
                refuted = True
                break
            unanswered.append(f"{verifier.source_name}: {reason}")
        if not refuted:
            logger.info(
                "ISBN %s from %s kept unconfirmed for %r: %s (GH #201)",
                isbn,
                sorted(sources),
                title,
                "; ".join(unanswered) or "no other source looks ISBNs up",
            )
            return Decision(isbn, UNCONFIRMED, lookups, tuple(dropped))
    return Decision(None, NONE, lookups, tuple(dropped))
