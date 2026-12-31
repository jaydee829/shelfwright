"""record_llm_call is best-effort (Lift 1, ADR-048): a metering failure logs a warning
and NEVER raises — bookkeeping must not kill a conversation."""

import logging
from decimal import Decimal
from enum import IntEnum
from fractions import Fraction

import pytest

from agentic_librarian.core import usage
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user, current_user_id
from agentic_librarian.db.session import DatabaseManager


def test_record_llm_call_swallows_db_failure(caplog):
    original = usage.db_manager
    usage.set_db_manager(DatabaseManager("postgresql://x:x@nohost-never-resolves:1/x"))
    try:
        with caplog.at_level(logging.WARNING), as_user(DEFAULT_USER_ID):
            usage.record_llm_call(vendor="gemini", model="m", input_tokens=1, output_tokens=2)
    finally:
        usage.set_db_manager(original)
    assert "usage metering failed" in caplog.text


def test_record_llm_call_swallows_missing_context(caplog):
    # The suite-wide fixture sets an identity; shed it — the recorder must swallow
    # the resulting RuntimeError, not raise it into the conversation.
    token = current_user_id.set(None)
    try:
        with caplog.at_level(logging.WARNING):
            usage.record_llm_call(vendor="gemini", model="m", input_tokens=1, output_tokens=2)
    finally:
        current_user_id.reset(token)
    assert "usage metering failed" in caplog.text


class _Capture:
    """A stand-in for the db manager that keeps what record_llm_call adds, without a database."""

    def __init__(self) -> None:
        self.rows: list = []

    def get_session(self):
        capture = self

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def add(self, row):
                capture.rows.append(row)

            def flush(self):
                pass

        return _Session()


def _written(row) -> dict:
    """Every attribute the row was given, as SQLAlchemy holds it: what its INSERT will name."""
    from sqlalchemy import inspect

    return {key: value for key, value in inspect(row).dict.items() if not key.startswith("_")}


def test_a_gemini_call_with_no_counts_writes_exactly_the_row_it_always_wrote(monkeypatch) -> None:
    """The live path for every Gemini row: the fields it is given, and none of the three Claude counts."""
    from uuid import UUID

    capture = _Capture()
    user = UUID(int=7)
    conversation = UUID(int=9)
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: user)

    usage.record_llm_call(
        vendor="gemini",
        model="gemini-3.5-flash-lite",
        input_tokens=1200,
        output_tokens=30,
        conversation_id=conversation,
    )

    (row,) = capture.rows
    assert _written(row) == {
        "user_id": user,
        "key_source": "app",
        "vendor": "gemini",
        "model": "gemini-3.5-flash-lite",
        "input_tokens": 1200,
        "output_tokens": 30,
        "conversation_id": conversation,
    }


def test_a_count_that_is_no_number_is_logged_and_dropped_and_the_row_is_still_written(monkeypatch, caplog) -> None:
    """Never raises (the docstring): a bad count is left out of the row (NULL: not reported, which the eval prices
    high), the good counts and the tokens are kept, and the log names the count, not its value."""
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))

    with caplog.at_level(logging.WARNING):
        usage.record_llm_call(
            vendor="anthropic",
            model="claude-haiku-5-5",
            input_tokens=1150,
            output_tokens=10,
            cache_read_input_tokens="MARKER-not-a-number",  # type: ignore[arg-type]
            cache_creation_input_tokens=50,
            web_search_requests=2,
        )

    (row,) = capture.rows
    written = _written(row)
    assert "cache_read_input_tokens" not in written
    assert (written["cache_creation_input_tokens"], written["web_search_requests"]) == (50, 2)
    assert (written["input_tokens"], written["output_tokens"], written["vendor"]) == (1150, 10, "anthropic")
    assert "cache_read_input_tokens" in caplog.text
    assert "MARKER-not-a-number" not in caplog.text
    assert "usage metering failed" not in caplog.text


def test_numeric_strings_and_floats_are_counted_as_whole_numbers(monkeypatch) -> None:
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))

    usage.record_llm_call(
        vendor="anthropic",
        model="claude-haiku-5-5",
        input_tokens=100,
        output_tokens=1,
        cache_read_input_tokens="40",  # type: ignore[arg-type]
        cache_creation_input_tokens=10.0,  # type: ignore[arg-type]
        web_search_requests=0,
    )

    (row,) = capture.rows
    assert (row.cache_read_input_tokens, row.cache_creation_input_tokens, row.web_search_requests) == (40, 10, 0)


@pytest.mark.parametrize(
    "bad",
    [
        float("inf"),
        float("-inf"),
        float("nan"),
        Decimal("Infinity"),
        Decimal("NaN"),
        2.9,  # a fraction is not a count
        "5.0",  # a string is a count only when it is written as a whole number
        "two",
        "+5",
        "1_000",
        b"7",  # float() takes bytes; a count does not
        bytearray(b"7"),
        Fraction(10**20 + 1, 10**20),  # a fraction too small for float to see
        Decimal("5.0000000000000000001"),
        Decimal("sNaN"),  # comparing it raises
        True,  # a bool is not a count, though Python calls it an int
        -1,
        2**31,  # past the INTEGER column: Postgres would refuse the whole row at flush
        2**40,
        object(),
    ],
    ids=repr,
)
def test_a_count_that_does_not_fit_the_column_is_logged_and_left_out_and_the_row_is_written(
    monkeypatch, caplog, bad
) -> None:
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))

    with caplog.at_level(logging.WARNING):
        usage.record_llm_call(
            vendor="anthropic",
            model="claude-haiku-5-5",
            input_tokens=1150,
            output_tokens=10,
            cache_read_input_tokens=bad,
            cache_creation_input_tokens=50,
            web_search_requests=1,
        )

    (row,) = capture.rows
    written = _written(row)
    assert "cache_read_input_tokens" not in written
    assert (written["cache_creation_input_tokens"], written["web_search_requests"]) == (50, 1)
    assert (written["input_tokens"], written["output_tokens"]) == (1150, 10)
    assert "cache_read_input_tokens" in caplog.text and "usage metering failed" not in caplog.text
    # Named, and its value never logged: the one warning is the fixed sentence.
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        "usage metering: cache_read_input_tokens is not a whole number from 0 to 2**31 - 1; the row is written"
        " without it"
    ]


class _Colour(IntEnum):
    RED = 3


class _BadCompare(int):
    """An int whose own comparisons raise: it is made a plain int before any is called."""

    def __ge__(self, other: object) -> bool:
        raise RuntimeError("no comparing")

    __le__ = __lt__ = __gt__ = __eq__ = __ne__ = __ge__  # type: ignore[assignment]
    __hash__ = int.__hash__


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (0, 0),
        (2**31 - 1, 2**31 - 1),
        (7.0, 7),
        (Decimal("12"), 12),
        (Decimal("5.000"), 5),
        (Fraction(10, 2), 5),
        ("40", 40),
        (" 12 ", 12),
        (_Colour.RED, 3),
        (_BadCompare(5), 5),
    ],
    ids=repr,
)
def test_a_whole_number_that_fits_the_column_is_written(monkeypatch, given, kept) -> None:
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))

    usage.record_llm_call(
        vendor="anthropic", model="claude-haiku-5-5", input_tokens=1, output_tokens=1, web_search_requests=given
    )

    (row,) = capture.rows
    assert _written(row)["web_search_requests"] == kept
    assert type(_written(row)["web_search_requests"]) is int  # a plain int, never the subclass


class _Unreadable(int):
    """An int subclass that cannot even be read as an int."""

    def __index__(self) -> int:
        raise RuntimeError("unreadable")

    __int__ = __index__


def test_an_int_subclass_whose_own_readings_raise_is_written_as_its_plain_value(monkeypatch) -> None:
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))
    unreadable = _Unreadable(5)

    usage.record_llm_call(
        vendor="anthropic", model="claude-haiku-5-5", input_tokens=1, output_tokens=1, web_search_requests=unreadable
    )

    (row,) = capture.rows
    written = _written(row)
    # Read as the plain int it holds (operator.index copies an int subclass's value without calling its own methods).
    assert written["web_search_requests"] == 5 and type(written["web_search_requests"]) is int


def test_numpys_bool_is_no_count(monkeypatch) -> None:
    np = pytest.importorskip("numpy")
    from uuid import UUID

    capture = _Capture()
    monkeypatch.setattr(usage, "db_manager", capture)
    monkeypatch.setattr(usage, "get_required_user_id", lambda: UUID(int=7))

    usage.record_llm_call(
        vendor="anthropic", model="claude-haiku-5-5", input_tokens=1, output_tokens=1, web_search_requests=np.True_
    )

    (row,) = capture.rows
    assert "web_search_requests" not in _written(row)
