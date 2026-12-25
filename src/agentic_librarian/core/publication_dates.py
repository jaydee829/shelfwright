"""Which publication dates and years from a metadata source are stored (GH #241).

Prod held three impossible edition dates on 2026-12-23: 2034-10-10 (the date of a publisher's
placeholder record), 0006-01-01 and 0180-01-01 (editions dated before printing; 180 is the
first year of the work the second belongs to). A source's date is data from outside: it is
checked where scout results are merged, where the source is known (`ScoutManager.enrich`), and
again where the row is written (`etl/persist.py`), which also covers rows that never passed the
scouts. A refused value is stored as no value and logged with its source and the book's
title; nothing is raised.

An edition's date must be a real ISO date, not before `EARLIEST_EDITION_YEAR` and not more than
`MAX_DAYS_AHEAD` days ahead. A work's first-publication year has the same upper limit and NO
lower one: Meditations is from 180. No other text is read as a date: "06.05.2025" is 6 May or
5 June, and a date invented from a bare year is how a wrong one looks right.
"""

from __future__ import annotations

import logging
import numbers
import re
from datetime import date, datetime, timedelta

logger = logging.getLogger(__name__)

# Publishers announce a book up to about a year before it is out, so a pre-order's date is real
# and is kept. Further ahead it is a placeholder: prod's 2034-10-10 came from a record titled
# "Untitled". 366 so that the same day next year passes in a leap year too.
MAX_DAYS_AHEAD = 366

# Printing with movable type in Europe begins about 1450 (Gutenberg). An edition row is a copy a
# reader holds or plays, in one of four modern formats, so none is older. Not a limit on a
# WORK's first-publication year.
EARLIEST_EDITION_YEAR = 1450

_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_YEAR = re.compile(r"-?\d{1,4}")


def _today() -> date:
    """The clock this module reads; tests replace it."""
    return date.today()


def _is_missing(value: object) -> bool:
    """None, blank text, or a pandas/float missing value (NaN and NaT are unequal to themselves)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return True
    try:
        return bool(value != value)  # noqa: PLR0124 - the NaN/NaT test
    except (TypeError, ValueError):
        return False


def _named(source: object) -> str:
    """A source for the log line: a scout's name, or the names a row's `source_priority` lists."""
    if isinstance(source, str) and source.strip():
        return source.strip()
    if isinstance(source, list | tuple):
        names = [name for name in source if isinstance(name, str) and name]
        if names:
            return ", ".join(names)
    return "an unnamed source"


def _book(title: object) -> str:
    """The book for the log line. A title is catalog data; nothing about a reader is logged."""
    return repr(title.strip()) if isinstance(title, str) and title.strip() else "an unnamed book"


def _as_date(value: object) -> date | None:
    """`value` as a date when it is one, or a full ISO date in text. Nothing else is read."""
    if isinstance(value, datetime):  # a pandas Timestamp is one
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and _ISO_DATE.fullmatch(value.strip()):
        try:
            return date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def _edition_date(value: object, today: date | None) -> tuple[date | None, str | None]:
    """(the date to store, why it is refused). Both None for a missing value."""
    if _is_missing(value):
        return None, None
    found = _as_date(value)
    if found is None:
        return None, "it is not an ISO date"
    if found.year < EARLIEST_EDITION_YEAR:
        return None, f"it is before {EARLIEST_EDITION_YEAR}, older than any printed edition"
    today = today or _today()
    if found > today + timedelta(days=MAX_DAYS_AHEAD):
        return None, f"it is more than {MAX_DAYS_AHEAD} days after {today.isoformat()}"
    return found, None


def plausible_edition_date(
    value: object, *, source: object, title: object = None, today: date | None = None
) -> date | None:
    """The date to store as an edition's publication date, or None.

    Args:
        value: What the source gave: a date, a datetime, or ISO "YYYY-MM-DD" text.
        source: Who gave it (a scout's name, or a list of names), for the warning.
        title: The book's title, for the warning.
        today: The day to judge "too far ahead" from; the real date when omitted.

    Returns:
        None for a missing value, and, with a warning that names the book, the source and
        the value, for one that is not an ISO date, is before `EARLIEST_EDITION_YEAR` or is
        more than `MAX_DAYS_AHEAD` days ahead.
    """
    found, refusal = _edition_date(value, today)
    if refusal:
        logger.warning(
            "edition publication date %r of %s from %s not stored: %s (GH #241)",
            value,
            _book(title),
            _named(source),
            refusal,
        )
    return found


def is_plausible_edition_date(value: object, *, today: date | None = None) -> bool:
    """Whether `plausible_edition_date` would store `value`. Logs nothing."""
    return _edition_date(value, today)[0] is not None


def _as_year(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, numbers.Integral):
        return int(value)
    if isinstance(value, numbers.Real):
        return int(value) if float(value).is_integer() else None
    if isinstance(value, str) and _YEAR.fullmatch(value.strip()):
        return int(value.strip())
    return None


def plausible_publication_year(
    value: object, *, source: object, title: object = None, today: date | None = None
) -> int | None:
    """The year to store as a work's first-publication year, or None.

    Any past year is kept, however old: the work may be ancient. Only the future is limited,
    to the year `MAX_DAYS_AHEAD` days from today falls in.

    Args:
        value: What the source gave: a whole number, or its text.
        source: Who gave it (a scout's name, or a list of names), for the warning.
        title: The book's title, for the warning.
        today: The day to judge from; the real date when omitted.

    Returns:
        None for a missing value, and, with a warning that names the book, the source and
        the value, for one that is not a whole year or lies past the limit.
    """
    if _is_missing(value):
        return None
    year = _as_year(value)
    today = today or _today()
    latest = (today + timedelta(days=MAX_DAYS_AHEAD)).year
    if year is None:
        refusal = "it is not a whole year"
    elif year > latest:
        refusal = f"it is after {latest}"
    else:
        return year
    logger.warning(
        "first-publication year %r of %s from %s not stored: %s (GH #241)", value, _book(title), _named(source), refusal
    )
    return None
