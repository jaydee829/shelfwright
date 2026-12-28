"""GH #264: a conversation goes dormant after 12 hours idle and can be resumed until 7 days.

DB-free: the two limits are env settings and the state rule is a pure function of the last
activity and an injected `now`, so the boundaries are tested here at the exact instant and one
second either side. The database paths are in test/integration/test_transcript_store.py.
"""

from datetime import UTC, datetime, timedelta

import pytest

from agentic_librarian.chat.transcript import conversation_state, dormant_after, resumable_for

_NOW = datetime(2026, 6, 15, 12, 0, 0, tzinfo=UTC)
_SECOND = timedelta(seconds=1)
_HOURS_12 = timedelta(hours=12)
_DAYS_7 = timedelta(days=7)


@pytest.fixture(autouse=True)
def _default_limits(monkeypatch):
    monkeypatch.delenv("CHAT_DORMANT_AFTER_HOURS", raising=False)
    monkeypatch.delenv("CHAT_RESUMABLE_DAYS", raising=False)


def test_default_limits_are_12_hours_and_7_days():
    assert dormant_after() == _HOURS_12
    assert resumable_for() == _DAYS_7


def test_limits_are_read_from_the_environment_per_call(monkeypatch):
    monkeypatch.setenv("CHAT_DORMANT_AFTER_HOURS", "6")
    monkeypatch.setenv("CHAT_RESUMABLE_DAYS", "3")
    assert dormant_after() == timedelta(hours=6)
    assert resumable_for() == timedelta(days=3)
    assert conversation_state(_NOW - timedelta(hours=6), _NOW) == "dormant"
    assert conversation_state(_NOW - timedelta(days=3), _NOW) == "expired"


@pytest.mark.parametrize("raw", ["abc", "", "-5", "0", "3.5"])
def test_invalid_or_nonpositive_limits_fall_back_to_the_defaults(monkeypatch, raw):
    monkeypatch.setenv("CHAT_DORMANT_AFTER_HOURS", raw)
    monkeypatch.setenv("CHAT_RESUMABLE_DAYS", raw)
    assert dormant_after() == _HOURS_12
    assert resumable_for() == _DAYS_7


@pytest.mark.parametrize(
    "idle,expected",
    [
        (timedelta(0), "active"),
        (_HOURS_12 - _SECOND, "active"),
        (_HOURS_12, "dormant"),
        (_HOURS_12 + _SECOND, "dormant"),
        (_DAYS_7 - _SECOND, "dormant"),
        (_DAYS_7, "expired"),
        (_DAYS_7 + _SECOND, "expired"),
    ],
    ids=["just-now", "12h-minus-1s", "12h-exactly", "12h-plus-1s", "7d-minus-1s", "7d-exactly", "7d-plus-1s"],
)
def test_state_boundaries(idle, expected):
    assert conversation_state(_NOW - idle, _NOW) == expected


def test_activity_stamped_after_now_counts_as_active():
    """A message stamped a moment ahead of the reading clock (two hosts' clocks) is recent."""
    assert conversation_state(_NOW + timedelta(minutes=1), _NOW) == "active"
