"""Is the ISBN about to be stored this book's? A second source decides (GH #201, ADR-083).

By the time an ISBN reaches this check it has passed everything ADR-075 asks of it: it comes
from a record the record guard accepted as the book asked for, from an English edition in the
medium asked for, and it is in an English-language registration group. What none of that
catches is a source filing a wrong ISBN under the right book. So before `ScoutManager.enrich`
stores an ISBN, another source is asked what book that ISBN is, and its answer is judged with
the record guard's own rule (`record_guard.judge_record`):

- AGREED: two sources supplied the same ISBN in this enrichment. Trusted, no extra call.
- CONFIRMED: a source that did not supply it resolves it to this book. Stored.
- REFUTED: a source resolves it to another title or to a derivative (a study guide, a boxed
  set). Dropped, and the next source's ISBN, if any, is checked. "Another title" means one
  that matches neither the title asked for nor any title of the accepted record that
  supplied the ISBN (asked "... the Sorcerer's Stone", Hardcover's accepted record and every
  other source call the UK edition "... the Philosopher's Stone").
- UNCONFIRMED: no source asked has a record for it, the ones asked did not answer, the
  lookup budget ran out, or the answer is not evidence of another book: the same title with
  other listed names (a pen name, "Casual Farmer" for "Casualfarmer", a translator alone), a
  record with no title, or a weak subtitle match the guard refuses for want of evidence.
  Stored, as it was
  before this check: the cross-check adds evidence and must not turn "Open Library lacks this
  ISBN" into "this book has no ISBN". The log line names it as unconfirmed.

Only the ISBN is affected. The rest of the record that supplied a refuted ISBN (its page
count, dates) has already passed the record guard and stays: that is ADR-083's residual.

Cost: at most `MAX_LOOKUPS` lookups per enrichment. Asked in `isbn_lookup_order` (Open
Library first: free and keyless; Google Books second: its daily quota, and never about an
audiobook's ISBN, since it holds no audiobooks), never the source that supplied the ISBN.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agentic_librarian.scouts.record_guard import (
    AUDIO,
    contributor_names,
    judge_record,
    medium,
    record_title,
    search_title,
)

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


# Refusals that name another book. Any other refusal ("author:", "subtitle match:", a record
# with no title) is a lack of evidence, and a refusal here drops an ISBN.
_REFUTING = ("derivative:", "title: it is another book's")


def judge_lookup(record: dict, *, title: str, author: str, also: Iterable[str] = ()) -> tuple[str, str | None]:
    """Whether a record found by ISBN is the book asked for.

    Args:
        record: The record the lookup returned.
        title: The title asked for.
        author: The author asked for.
        also: Other titles this book is known by: those of the accepted record that supplied
            the ISBN (its title and alternative titles).

    Returns:
        (CONFIRMED, None); (REFUTED, why) when the guard refuses it for every title as another
        book's or as a derivative; otherwise (UNKNOWN, why). Each title is judged as given and
        as searched (`search_title`: without a Goodreads-style "(Series, #1)", since the guard
        cuts a subtitle only from a title without one), and the kindest verdict stands.
    """
    # One record, no search around it: there is no direct match elsewhere among results.
    candidate = {**record, "direct_candidate": False}
    names = [name for name in (title, *also) if isinstance(name, str) and name.strip()]
    verdicts = []
    for asked in dict.fromkeys(form for name in names for form in (name, search_title(name))):
        refusal = judge_record(candidate, title=asked, author=author)
        if refusal is None:
            return CONFIRMED, None
        verdicts.append((REFUTED if refusal.startswith(_REFUTING) else UNKNOWN, refusal))
    return next((v for v in verdicts if v[0] == UNKNOWN), verdicts[0])


def cross_check(
    candidates: list[tuple],
    verifiers: list[BaseScout],
    *,
    title: str,
    author: str,
    fmt: str | None = None,
    max_lookups: int = MAX_LOOKUPS,
) -> Decision:
    """Pick the ISBN to store from the candidates the accepted records supplied.

    Args:
        candidates: (ISBN, source name) or (ISBN, source name, the supplying record's
            titles) in source priority order, one per record that supplied an ISBN.
        verifiers: The sources that can look an ISBN up (`isbn_lookup_order` set).
        title: The title asked for.
        author: The author asked for.
        fmt: The format asked for. For an audiobook, sources that hold no audiobook editions
            (`isbn_lookup_skips_audio`) are not asked.
        max_lookups: The most lookups to send.

    Returns:
        The decision. A candidate is stored when it is agreed, confirmed, or the first one
        that is not refuted; checking stops at the first such candidate.
    """
    suppliers: dict[str, set[str]] = {}
    known_as: dict[str, list[str]] = {}
    for isbn, source, *titles in candidates:
        suppliers.setdefault(isbn, set()).add(source)
        known_as.setdefault(isbn, []).extend(titles[0] if titles else ())
    if not suppliers:
        return Decision(None, NONE, 0)
    for isbn, sources in suppliers.items():
        if len(sources) >= 2:
            logger.info("ISBN %s agreed by %s for %r (GH #201)", isbn, sorted(sources), title)
            return Decision(isbn, AGREED, 0)

    audio = medium(fmt) == AUDIO
    ordered = sorted(
        (scout for scout in verifiers if not (audio and getattr(scout, "isbn_lookup_skips_audio", False))),
        key=lambda scout: scout.isbn_lookup_order,
    )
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
            outcome, reason = judge_lookup(record, title=title, author=author, also=known_as[isbn])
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
