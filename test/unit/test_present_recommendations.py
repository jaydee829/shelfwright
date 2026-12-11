"""present_recommendations and its siblings, without a database (GH #163): the argument
shapes both backends send, the declaration Gemini is given, and validation that must
happen before any query. What the tools write is pinned in
test/integration/test_pitch_tools_db.py (db_integration)."""

from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

import pytest
from google.adk.tools import FunctionTool

from agentic_librarian.agents.services import make_async_tool
from agentic_librarian.mcp import server
from agentic_librarian.mcp.server import RecommendationPick


@pytest.mark.parametrize(
    "raw,expected",
    [
        (RecommendationPick(work_id="w", justification="why"), ("w", "why", False, [], "")),
        (RecommendationPick(work_id="w", justification="why", reader_asked=True), ("w", "why", True, [], "")),
        (
            RecommendationPick(work_id="w", justification="why", because_tropes=["Heist"], because_title="Piranesi"),
            ("w", "why", False, ["Heist"], "Piranesi"),
        ),
        ({"work_id": "w", "justification": "why", "reader_asked": True}, ("w", "why", True, None, None)),
        ({"work_id": "w"}, ("w", "", False, None, None)),
        ({"work_id": None, "justification": None}, ("", "", False, None, None)),
        # reader_asked overrides a refusal, so only a real boolean true counts
        ({"work_id": "w", "justification": "why", "reader_asked": "true"}, ("w", "why", False, None, None)),
        ({"work_id": "w", "justification": "why", "reader_asked": 1}, ("w", "why", False, None, None)),
        ({"work_id": "w", "justification": ["not", "text"]}, ("w", "", False, None, None)),
        # the because-values travel as sent, whatever their type: validate_because judges them
        (
            {"work_id": "w", "justification": "why", "because_tropes": "Heist", "because_title": 7},
            ("w", "why", False, "Heist", 7),
        ),
        ("a bare string", ("", "", False, None, None)),
        (None, ("", "", False, None, None)),
    ],
)
def test_coerce_pick_accepts_models_and_dicts(raw, expected):
    assert server._coerce_pick(raw) == expected


def _resolve(schema: dict, node: dict) -> dict:
    ref = node.get("$ref")
    if ref is None:
        return node
    assert ref.startswith("#/$defs/")
    return schema["$defs"][ref.removeprefix("#/$defs/")]


def test_adk_declaration_names_pick_fields():
    """`pyproject.toml` only pins google-adk >= 2.1.0: this pins that the declaration the
    installed version builds through make_async_tool gives Gemini the three named fields,
    not an untyped object."""
    declaration = FunctionTool(make_async_tool(server.present_recommendations))._get_declaration()
    assert declaration.name == "present_recommendations"
    assert "in the same turn as your reply" in " ".join(declaration.description.split())
    schema = declaration.parameters_json_schema
    assert schema["required"] == ["picks"]
    picks = schema["properties"]["picks"]
    assert picks["type"] == "array"
    item = _resolve(schema, picks["items"])
    assert set(item["properties"]) == {
        "work_id",
        "justification",
        "reader_asked",
        "because_tropes",
        "because_title",
    }
    assert item["required"] == ["work_id", "justification"]
    assert item["properties"]["work_id"]["type"] == "string"
    assert item["properties"]["justification"]["type"] == "string"
    assert item["properties"]["reader_asked"]["type"] == "boolean"
    assert all(item["properties"][name].get("description") for name in item["properties"])


def test_adk_declaration_names_because_fields():
    """GH #68: Gemini is given the two optional "why" fields as a plain string array and a
    plain string. No anyOf and no null type: the fields default to empty instead of None so
    the declaration stays in the plainest JSON Schema subset."""
    schema = FunctionTool(make_async_tool(server.present_recommendations))._get_declaration().parameters_json_schema
    item = _resolve(schema, schema["properties"]["picks"]["items"])
    tropes, title = item["properties"]["because_tropes"], item["properties"]["because_title"]
    assert (tropes["type"], tropes["items"]) == ("array", {"type": "string"})
    assert title["type"] == "string"
    assert "anyOf" not in tropes and "anyOf" not in title
    assert "because_tropes" not in item["required"] and "because_title" not in item["required"]
    assert "exactly as a tool returned them" in tropes["description"]
    assert "reader's history" in title["description"]


@pytest.mark.parametrize(
    "pick",
    [
        {"work_id": "w", "justification": "why", "because_tropes": "Heist"},
        {"work_id": "w", "justification": "why", "because_tropes": {"a": 1}},
        {"work_id": "w", "justification": "why", "because_title": None},
        {"work_id": "w", "justification": "why", "because_title": ["a", "b"]},
    ],
)
def test_a_malformed_because_value_still_reaches_the_tool_as_a_pick(pick):
    """Review Focus 5: whether ADK builds the model from these or hands the raw dict
    through, the pick must survive coercion with its id and justification intact."""
    tool = FunctionTool(make_async_tool(server.present_recommendations))
    (raw,) = tool._preprocess_args({"picks": [pick]})["picks"]
    assert server._coerce_pick(raw)[:3] == ("w", "why", False)


def test_adk_converts_pick_dicts_to_models_and_passes_bad_ones_through():
    """What the tool body receives from ADK: models for well-formed picks, and the raw
    dict for one the model got wrong (which the body must then cope with)."""
    tool = FunctionTool(make_async_tool(server.present_recommendations))
    good = tool._preprocess_args({"picks": [{"work_id": "w", "justification": "why"}]})
    assert good["picks"] == [RecommendationPick(work_id="w", justification="why")]
    bad = tool._preprocess_args({"picks": [{"work_id": "w"}]})
    assert server._coerce_pick(bad["picks"][0]) == ("w", "", False, None, None)


@pytest.mark.parametrize(
    "fn",
    ["update_reading_status", "update_suggestion_status", "save_to_read", "recall_pitches", "get_to_read_list"],
)
def test_changed_tools_keep_a_buildable_adk_declaration(fn):
    declaration = FunctionTool(make_async_tool(getattr(server, fn)))._get_declaration()
    assert declaration.name == fn
    assert declaration.description


def test_update_reading_status_declares_format():
    declaration = FunctionTool(make_async_tool(server.update_reading_status))._get_declaration()
    assert "format" in declaration.parameters_json_schema["properties"]


def test_check_justification_names_the_tool_to_call_again():
    long = "x" * (server.MAX_JUSTIFICATION_CHARS + 1)
    assert "Call log_suggestion again" in server.check_justification(long)[1]
    stored, problem = server.check_justification(long, tool="present_recommendations")
    assert stored is None
    assert "Call present_recommendations again" in problem and "log_suggestion" not in problem


@pytest.mark.parametrize("work_id", ["", "not-a-uuid", "Piranesi", None])
def test_save_to_read_rejects_a_bad_id_before_any_query(work_id):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.save_to_read(work_id)
    assert reply == f"Error: work_id must be a valid UUID, got {work_id!r}."
    db.get_session.assert_not_called()


@pytest.mark.parametrize("fmt", ["kindle", "Unknown", "audio"])
@pytest.mark.parametrize("status", ["read", "reading"])
def test_update_reading_status_rejects_an_unknown_format_before_any_query(fmt, status):
    with patch("agentic_librarian.mcp.server.db_manager") as db:
        reply = server.update_reading_status("A Book", "An Author", status, format=fmt)
    assert reply == f"Error: format must be one of ebook, audiobook, paperback, hardcover; got {fmt!r}."
    db.get_session.assert_not_called()


def test_reading_statuses_and_suggestion_statuses():
    assert server._READING_STATUSES == ("read", "reading")
    assert server._SUGGESTION_STATUSES == ("Dismissed", "Removed")


@pytest.mark.parametrize(
    "fn,args",
    [
        ("present_recommendations", ([{"work_id": str(uuid4()), "justification": "j"}],)),
        ("save_to_read", (str(uuid4()),)),
        ("recall_pitches", ("a heist",)),
        ("get_to_read_list", ([],)),
    ],
)
def test_new_tools_fail_closed_without_a_user(fn, args):
    """ADR-048: no identity in context is an error, never a fall-through."""
    from agentic_librarian.core.user_context import as_user

    with as_user(None), patch("agentic_librarian.mcp.server.db_manager") as db, pytest.raises(RuntimeError):
        getattr(server, fn)(*args)
    db.get_session.assert_not_called()
