"""The book rows under a reply carry the book's series and a title without them (GH #300, ADR-125),
the same for a live reply and a loaded one. DB-free; executed in test_series_display_db.py."""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest

from agentic_librarian.chat import transcript
from agentic_librarian.chat.transcript import TurnContext
from agentic_librarian.core.user_context import as_user

_USER = UUID("00000000-0000-4000-8000-000000000001")
WING, GUARDS, CIRCE = uuid4(), uuid4(), uuid4()


def _row(work_id: UUID, title: str) -> dict:
    return {
        "pitch_id": str(uuid4()), "work_id": str(work_id), "title": title, "authors": ["An Author"], "state": "none",
        "entry_id": None, "finished_on": None,
    }  # fmt: skip


@pytest.fixture
def session(monkeypatch):
    db = MagicMock()
    session = db.get_session.return_value.__enter__.return_value
    session.execute.return_value.all.return_value = [
        (GUARDS, uuid4(), "Discworld", "discworld", [], 41, Decimal("8.00"), None, False),
        (WING, uuid4(), "The Empyrean", "empyrean", [], 5, Decimal("1.00"), None, False),
        (GUARDS, uuid4(), "City Watch", "city watch", [], 8, Decimal("1.00"), None, False),
    ]
    monkeypatch.setattr(transcript, "db_manager", db)
    return session


@pytest.fixture
def stored(monkeypatch):
    """What `recommendations_for_turns` answers, by turn. Kept as it is: the eval reads it too."""
    by_turn: dict[UUID, list[dict]] = {}
    monkeypatch.setattr(transcript.pitches, "recommendations_for_turns", lambda _session, **_kwargs: by_turn)
    return by_turn


def _shown(items: list[dict]) -> list[tuple]:
    return [(i["title"], [(s["name"], s["number"]) for s in i["series"]]) for i in items]


def test_a_live_replys_rows_carry_their_series(session, stored):
    turn = uuid4()
    wing = _row(WING, "Fourth Wing (The Empyrean, #1)")
    stored[turn] = [wing, _row(GUARDS, "Guards! Guards!"), _row(CIRCE, "Circe")]

    with as_user(_USER):
        items = transcript.turn_recommendations(turn)

    assert _shown(items) == [
        ("Fourth Wing", [("The Empyrean", "1")]),
        ("Guards! Guards!", [("City Watch", "1"), ("Discworld", "8")]),
        ("Circe", []),
    ]
    # Nothing else of the row changes, and the row that was read keeps the stored title.
    assert items[0] == {**wing, "title": "Fourth Wing", "series": [{"name": "The Empyrean", "number": "1"}]}
    assert wing["title"] == "Fourth Wing (The Empyrean, #1)"


def test_an_old_chat_loads_with_the_same_rows_for_one_statement(session, stored):
    first, second = uuid4(), uuid4()
    stored[first] = [_row(WING, "Fourth Wing (The Empyrean, #1)")]
    stored[second] = [_row(GUARDS, "Guards! Guards!"), _row(WING, "Fourth Wing (The Empyrean, #1)")]
    history = [
        {"role": "assistant", "content": "a"},
        {"role": "user", "content": "b"},
        {"role": "assistant", "content": "c"},
    ]

    with as_user(_USER):
        messages = transcript.messages_with_recommendations(
            TurnContext(conversation_id=uuid4(), history=history, message_turn_ids=(first, None, second))
        )
        live = transcript.turn_recommendations(second)

    assert _shown(messages[0]["recommendations"]) == [("Fourth Wing", [("The Empyrean", "1")])]
    assert "recommendations" not in messages[1]
    assert messages[2]["recommendations"] == live
    assert session.execute.call_count == 2  # one for the page, one for the live reply


def test_a_chat_without_book_rows_asks_nothing_about_series(session, stored):
    with as_user(_USER):
        assert transcript.turn_recommendations(uuid4()) == []
        assert transcript.messages_with_recommendations(
            TurnContext(uuid4(), [{"role": "assistant", "content": "a"}], (uuid4(),))
        ) == [{"role": "assistant", "content": "a"}]
    assert session.execute.call_count == 0
