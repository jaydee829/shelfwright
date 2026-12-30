"""The per-conversation memory of format questions (GH #429, toread/format_asks.py)."""

from __future__ import annotations

import threading
from uuid import uuid4

import pytest

from agentic_librarian.toread import format_asks


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(format_asks, "_clock", lambda: now[0])
    format_asks.clear()
    yield now
    format_asks.clear()


def _ids():
    return {"user_id": uuid4(), "conversation_id": uuid4(), "work_id": uuid4()}


def test_an_ask_counts_in_a_later_turn_and_not_in_its_own():
    ids, asking = _ids(), uuid4()
    format_asks.note_asked(turn_id=asking, **ids)

    assert format_asks.asked_before(turn_id=asking, **ids) is False  # the reader has not answered yet
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is True


def test_another_reader_conversation_or_book_never_counts():
    ids, asking = _ids(), uuid4()
    format_asks.note_asked(turn_id=asking, **ids)
    later = uuid4()

    for key in ids:
        assert format_asks.asked_before(turn_id=later, **{**ids, key: uuid4()}) is False


def test_an_unknown_conversation_or_turn_is_never_remembered():
    ids = _ids()
    format_asks.note_asked(turn_id=None, **ids)
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is False
    format_asks.note_asked(turn_id=uuid4(), **{**ids, "conversation_id": None})
    assert format_asks.asked_before(turn_id=uuid4(), **{**ids, "conversation_id": None}) is False


def test_an_ask_expires_after_the_time_limit(_fresh):
    ids = _ids()
    format_asks.note_asked(turn_id=uuid4(), **ids)

    _fresh[0] += format_asks.TTL_SECONDS
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is True
    _fresh[0] += 1
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is False


def test_the_oldest_ask_is_dropped_past_the_size_cap(monkeypatch):
    monkeypatch.setattr(format_asks, "MAX_ENTRIES", 3)
    asked = [_ids() for _ in range(4)]
    for ids in asked:
        format_asks.note_asked(turn_id=uuid4(), **ids)

    assert [format_asks.asked_before(turn_id=uuid4(), **ids) for ids in asked] == [False, True, True, True]
    assert len(format_asks._asks) == 3


def test_asking_again_in_the_same_turn_refreshes_an_ask_so_it_is_not_the_oldest(monkeypatch):
    monkeypatch.setattr(format_asks, "MAX_ENTRIES", 2)
    first, second, third = _ids(), _ids(), _ids()
    asking = uuid4()
    format_asks.note_asked(turn_id=asking, **first)
    format_asks.note_asked(turn_id=uuid4(), **second)
    format_asks.note_asked(turn_id=asking, **first)
    format_asks.note_asked(turn_id=uuid4(), **third)

    assert format_asks.asked_before(turn_id=uuid4(), **first) is True
    assert format_asks.asked_before(turn_id=uuid4(), **second) is False


def test_an_ask_in_the_answering_turn_keeps_the_earlier_ask():
    """Codex P2: in the turn that answers, the model first calls with no format and is told to ask again. The
    earlier ask is kept, so the corrected call of that same turn is still an answer."""
    ids, asking, answering = _ids(), uuid4(), uuid4()
    format_asks.note_asked(turn_id=asking, **ids)

    format_asks.note_asked(turn_id=answering, **ids)

    assert format_asks.asked_before(turn_id=answering, **ids) is True


def test_an_expired_ask_is_replaced_by_a_new_one(_fresh):
    ids, asking, later = _ids(), uuid4(), uuid4()
    format_asks.note_asked(turn_id=asking, **ids)
    _fresh[0] += format_asks.TTL_SECONDS + 1

    format_asks.note_asked(turn_id=later, **ids)

    assert format_asks.asked_before(turn_id=later, **ids) is False  # the new ask is this turn's own
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is True


def test_forget_drops_the_ask():
    ids = _ids()
    format_asks.note_asked(turn_id=uuid4(), **ids)
    format_asks.forget(**ids)
    assert format_asks.asked_before(turn_id=uuid4(), **ids) is False


def test_turns_of_two_readers_at_once_each_see_only_their_own_asks():
    readers = [_ids() for _ in range(2)]
    seen: dict[int, list[bool]] = {0: [], 1: []}
    errors: list[BaseException] = []
    start = threading.Barrier(2)

    def turns(index: int) -> None:
        try:
            start.wait()
            ids = readers[index]
            for _ in range(500):
                asking = uuid4()
                format_asks.note_asked(turn_id=asking, **ids)
                seen[index].append(format_asks.asked_before(turn_id=asking, **ids))
                seen[index].append(format_asks.asked_before(turn_id=uuid4(), **ids))
                format_asks.forget(**ids)
                seen[index].append(format_asks.asked_before(turn_id=uuid4(), **ids))
        except BaseException as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [threading.Thread(target=turns, args=(i,)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    for index in (0, 1):
        assert seen[index] == [False, True, False] * 500
