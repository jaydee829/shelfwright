"""The `get_reader_profile` tool, without a database (GH #258).

The arithmetic is proven in `test_reader_profile_ranking.py` and the SQL text in
`test_reader_profile_reads.py`; the statements run for real in CI (`test_reader_profile_db.py`).
Here: what the tool promises around them. It fails closed with no reader, it returns a short
error result when the read fails, it calls no model and no embedder, and what it tells the
model about itself names every field.
"""

from __future__ import annotations

import inspect
import json
import logging
import re
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from agentic_librarian.core.user_context import as_user, current_user_id
from agentic_librarian.mcp import server
from agentic_librarian.reader_profile import reads
from test.reader_profile_fakes import DANA_PROFILE, dana, inputs

READER = UUID("00000000-0000-4000-8000-0000000000a1")
SERVER_LOGGER = "agentic_librarian.mcp.server"


@pytest.fixture
def database(monkeypatch):
    """A stand-in database manager whose one session is the returned mock."""
    manager = MagicMock()
    session = manager.get_session.return_value.__enter__.return_value
    monkeypatch.setattr(server, "db_manager", manager)
    return manager, session


@pytest.fixture
def no_model_or_embedder(monkeypatch):
    """Every way the tools module reaches a model or an embedding raises."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the reader profile must not embed or call a model")

    for name in ("get_cached_embedding", "_warm_embeddings", "_embed_style", "_warm_tag_embeddings", "TropeManager"):
        monkeypatch.setattr(server, name, refuse)


def test_the_tool_returns_the_profile_built_from_what_the_queries_read(database, no_model_or_embedder, monkeypatch):
    manager, session = database
    asked: list[tuple] = []

    def load_inputs(given_session, user_id):
        asked.append((given_session, user_id))
        return inputs(dana())

    monkeypatch.setattr(reads, "load_inputs", load_inputs)

    with as_user(READER):
        profile = server.get_reader_profile()

    assert profile == DANA_PROFILE
    assert asked == [(session, READER)]
    manager.get_session.assert_called_once_with()
    # Read-only: the tool adds, deletes and commits nothing.
    session.add.assert_not_called()
    session.delete.assert_not_called()
    session.commit.assert_not_called()


def test_the_tool_refuses_to_run_with_no_reader_in_context(database, monkeypatch):
    manager, _session = database
    monkeypatch.setattr(reads, "load_inputs", lambda *a: pytest.fail("read without a reader"))
    token = current_user_id.set(None)
    try:
        with pytest.raises(RuntimeError, match="No user identity"):
            server.get_reader_profile()
    finally:
        current_user_id.reset(token)
    manager.get_session.assert_not_called()


@pytest.mark.parametrize("where", ["opening_the_session", "reading"])
def test_a_failed_read_becomes_a_short_error_result_logged_without_its_message(database, monkeypatch, caplog, where):
    manager, _session = database
    # A driver error quotes the statement and its parameters: none of it may be logged.
    boom = RuntimeError(f"could not run SELECT ... WHERE user_id = '{READER}' -- A Private Title")
    if where == "opening_the_session":
        manager.get_session.side_effect = boom
    else:

        def explode(*args: object) -> None:
            raise boom

        monkeypatch.setattr(reads, "load_inputs", explode)
    caplog.set_level(logging.DEBUG)

    with as_user(READER):
        result = server.get_reader_profile()

    assert result == {"error": "The reader's profile could not be read. Work from the reader's request alone."}
    (record,) = [r for r in caplog.records if r.name == SERVER_LOGGER]
    assert record.levelno == logging.WARNING
    # The class, and where it was raised (module and line of the innermost frame), so a failure
    # that repeats for one reader can be found. Never the message, never an argument.
    found = re.fullmatch(
        r"get_reader_profile could not read the profile \(RuntimeError at ([\w.]+):(\d+)\); returning an error result",
        record.getMessage(),
    )
    assert found, record.getMessage()
    if where == "reading":
        assert found.group(1) == __name__
        assert int(found.group(2)) == explode.__code__.co_firstlineno + 1
    else:
        assert found.group(1) == "unittest.mock"
    assert record.exc_info is None
    logged = "\n".join(r.getMessage() + str(r.exc_info or "") for r in caplog.records)
    assert "A Private Title" not in logged and str(READER) not in logged


def test_the_tool_takes_no_arguments_so_the_model_cannot_name_a_reader_or_lift_a_cap():
    assert list(inspect.signature(server.get_reader_profile).parameters) == []


def test_the_description_the_model_reads_names_every_field():
    description = inspect.getdoc(server.get_reader_profile)
    for name in (
        *DANA_PROFILE,
        *DANA_PROFILE["style"],
        "liked",
        "rated_low",
        "disliked",
        "ratings",
        "reads_only",
        "thin",
    ):
        assert name in description, name
    # The design budgets about 500 characters; a description that doubles is a prompt change.
    assert 300 <= len(description) <= 1000
    # No example reader, title or author in the text the model reads on every Analyst run.
    assert "Dana" not in description


def test_the_profile_is_plain_json_the_model_backend_can_send():
    assert json.loads(json.dumps(DANA_PROFILE)) == DANA_PROFILE
