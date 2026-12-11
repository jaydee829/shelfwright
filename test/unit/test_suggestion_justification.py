"""GH #128: a suggestion's justification is a short rationale about ONE book. The contract is
stated where the model reads it (tool description on both backends) and enforced by the tool:
text too long to be a one-book rationale is never stored."""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from agentic_librarian.db.models import Suggestions
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.mcp.server import MAX_JUSTIFICATION_CHARS, check_justification, log_suggestion

ONE_BOOK = "A lone engineer rebuilds a failing colony ship, with the dry humour you liked in your last read."
# Shaped like the reported rows: the whole chat reply, pitching three titles at once.
WHOLE_REPLY = " ".join(
    f"[New] {title} — I recommend it because it features {trope}. Specifically, {evidence}"
    for title, trope, evidence in [
        ("The Glass Orchard", "found family", "the crew adopt a stowaway and rebuild the ship around her. " * 2),
        ("Saltwater Hymnal", "slow-burn first contact", "the linguist spends a decade learning one verb. " * 2),
        ("Brass Meridian", "competence porn", "every problem is solved with a slide rule and spite. " * 2),
    ]
)


@pytest.mark.parametrize(
    ("raw", "stored"),
    [
        (ONE_BOOK, ONE_BOOK),
        (f"  {ONE_BOOK}\n", ONE_BOOK),
        ("x" * MAX_JUSTIFICATION_CHARS, "x" * MAX_JUSTIFICATION_CHARS),
        ("", None),
        ("   ", None),
        (None, None),
    ],
)
def test_check_justification_accepts_a_short_rationale(raw, stored):
    assert check_justification(raw) == (stored, None)


@pytest.mark.parametrize("raw", ["x" * (MAX_JUSTIFICATION_CHARS + 1), WHOLE_REPLY])
def test_check_justification_refuses_text_too_long_for_one_book(raw):
    stored, problem = check_justification(raw)
    assert stored is None  # never a truncated prefix: that would still be the wrong text
    assert str(len(raw.strip())) in problem and str(MAX_JUSTIFICATION_CHARS) in problem


@pytest.fixture
def session():
    with patch("agentic_librarian.mcp.server.db_manager") as mock:
        session = MagicMock()
        mock.get_session.return_value.__enter__.return_value = session
        yield session


def _log(session, justification, *, existing=None):
    """Run log_suggestion against a mocked session; returns (reply, get_or_create defaults)."""
    work_id = uuid4()
    row = existing if existing is not None else Suggestions(work_id=work_id, justification=None)
    with patch("agentic_librarian.mcp.server.get_or_create", return_value=(row, existing is None)) as goc:
        reply = log_suggestion(work_id=str(work_id), context="recommendation", justification=justification)
    assert goc.call_count == 1
    assert goc.call_args.kwargs["work_id"] == work_id
    assert goc.call_args.kwargs["status"] == "Suggested"
    return reply, goc.call_args.kwargs["defaults"]


def test_log_suggestion_stores_a_one_book_rationale(session):
    reply, defaults = _log(session, f" {ONE_BOOK} ")
    assert defaults["justification"] == ONE_BOOK
    assert defaults["context"] == "recommendation"
    assert reply.startswith("Logged suggestion")
    assert "justification" not in reply.lower()


def test_log_suggestion_keeps_the_pick_but_not_a_whole_reply(session):
    reply, defaults = _log(session, WHOLE_REPLY)
    assert defaults["justification"] is None
    assert defaults["context"] == "recommendation"
    # The pick is still logged, and the model is told what to send instead.
    assert reply.startswith("Logged suggestion")
    assert "NOT stored" in reply and "one or two sentences" in reply


def test_log_suggestion_fills_a_missing_rationale_on_the_active_pick(session):
    existing = Suggestions(work_id=uuid4(), justification=None, context="first")
    reply, _ = _log(session, ONE_BOOK, existing=existing)
    assert existing.justification == ONE_BOOK
    assert existing.context == "first"  # only the empty rationale is filled
    assert "Already an active suggestion" in reply and "justification added" in reply


@pytest.mark.parametrize("new", [ONE_BOOK, WHOLE_REPLY, ""])
def test_log_suggestion_never_overwrites_an_existing_rationale(session, new):
    existing = Suggestions(work_id=uuid4(), justification="The first reason.", context="first")
    reply, _ = _log(session, new, existing=existing)
    assert existing.justification == "The first reason."
    # No retry request either: the pick already has its rationale.
    assert reply.startswith("Already an active suggestion") and reply.endswith("not duplicated.")


@pytest.mark.parametrize("new", [WHOLE_REPLY, "", None])
def test_log_suggestion_leaves_a_missing_rationale_empty_without_a_valid_one(session, new):
    existing = Suggestions(work_id=uuid4(), justification=None)
    reply, _ = _log(session, new, existing=existing)
    assert existing.justification is None
    assert "Already an active suggestion" in reply


def test_documented_limit_matches_the_enforced_one():
    assert f"at most {MAX_JUSTIFICATION_CHARS} characters" in inspect.getdoc(log_suggestion)


CONTRACT_PHRASES = ["once per recommended book", "one or two sentences", "this book only", "never paste"]


def _normalize(text: str) -> str:
    return " ".join(text.split()).lower()


@pytest.mark.parametrize("phrase", CONTRACT_PHRASES)
def test_adk_tool_description_states_the_contract(phrase):
    from google.adk.tools import FunctionTool

    from agentic_librarian.agents.services import make_async_tool

    declaration = FunctionTool(make_async_tool(log_suggestion))._get_declaration()
    assert phrase in _normalize(declaration.description)


# GH #163: in chat the contract now reaches the model through present_recommendations, on
# the pick's `justification` field, on both backends.
PICK_CONTRACT_PHRASES = ["one or two sentences", "this book only", "never your reply", "500 characters"]


@pytest.mark.parametrize("phrase", PICK_CONTRACT_PHRASES)
def test_adk_pick_field_states_the_contract(phrase):
    from google.adk.tools import FunctionTool

    from agentic_librarian.agents.services import make_async_tool

    tool = FunctionTool(make_async_tool(mcp_server.present_recommendations))
    schema = tool._get_declaration().parameters_json_schema
    field = schema["$defs"]["RecommendationPick"]["properties"]["justification"]
    assert phrase in _normalize(field["description"])


@pytest.mark.parametrize("phrase", PICK_CONTRACT_PHRASES)
def test_claude_pick_field_states_the_contract(phrase):
    pytest.importorskip("claude_agent_sdk")
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == "present_recommendations"]
    _name, _description, schema, fn = entry
    assert fn is mcp_server.present_recommendations
    field = schema["properties"]["picks"]["items"]["properties"]["justification"]
    assert phrase in _normalize(field["description"])
