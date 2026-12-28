"""The reader's own date, from the name of the time zone their browser is in.

The server runs in UTC, where it is already tomorrow for a New York reader in the evening and still
yesterday for a Sydney reader in the morning. The browser names its zone with each chat message
(`api/main.py`), and the turn then runs on the reader's date (`core.turn_context.get_today`).

Only the date leaves this module. The name says roughly where the reader is, so it is not kept,
stored or logged, an unknown one included.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def today_in(time_zone: str | None, *, now: datetime | None = None) -> date | None:
    """The date it is now in a time zone.

    Args:
        time_zone: The zone's name in the IANA database ("Europe/London"), as a client sent it.
        now: The moment, with its zone; the current one by default.

    Returns:
        The date, or None when no zone was sent or the name is not one of the database's.
    """
    if not time_zone:
        return None
    try:
        zone = ZoneInfo(time_zone)
    except (KeyError, ValueError, OSError):  # not in the database; no possible name; one of its folders
        return None
    return (now or datetime.now(UTC)).astimezone(zone).date()
