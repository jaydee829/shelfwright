import pytest

pytest.importorskip("claude_agent_sdk")  # the `claude` optional extra; skip if not installed


def test_build_librarian_mcp_server_exposes_tools():
    from agentic_librarian.agents.backends.claude_tools import LIBRARIAN_TOOL_NAMES, build_librarian_mcp_server

    server = build_librarian_mcp_server()
    assert server is not None
    for short in (
        "search_internal_database",
        "get_work_details",
        "get_user_trope_preferences",
        "present_recommendations",
        "recall_pitches",
        "save_to_read",
        "get_to_read_list",
    ):
        assert f"mcp__librarian__{short}" in LIBRARIAN_TOOL_NAMES
    # GH #163: the chat Librarian no longer files picks; log_suggestion is one-shot only.
    assert "mcp__librarian__log_suggestion" not in LIBRARIAN_TOOL_NAMES
    assert "mcp__librarian__get_unacted_suggestions" not in LIBRARIAN_TOOL_NAMES


_DOCSTRING_TOOLS = (
    "present_recommendations",
    "recall_pitches",
    "save_to_read",
    "get_to_read_list",
    "update_reading_status",
    "update_suggestion_status",
)


@pytest.mark.parametrize("short", _DOCSTRING_TOOLS)
def test_claude_tool_descriptions_are_the_docstrings(short):
    """ADK builds each description from the function docstring; the Claude schema must use
    the same text, so the two backends cannot drift on a tool's contract."""
    import inspect

    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS
    from agentic_librarian.mcp import server

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == short]
    _name, description, _schema, fn = entry
    assert fn is getattr(server, short)
    assert description == inspect.getdoc(fn)
    assert len(description) > 80


@pytest.mark.parametrize("short", _DOCSTRING_TOOLS)
def test_claude_schema_properties_match_the_function_signature(short):
    """The handler drops keys the function does not accept, so a parameter missing from
    the schema is one Claude can never send (the old date_completed/year gap)."""
    import inspect

    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == short]
    _name, _description, schema, fn = entry
    params = inspect.signature(fn).parameters
    assert set(schema["properties"]) == set(params)
    assert set(schema["required"]) == {n for n, p in params.items() if p.default is inspect.Parameter.empty}


def test_claude_save_to_read_schema_requires_the_title():
    """ADR-073 parity with ADK: Claude must send the title with the id, may send the
    reasons, and is told the rule by the same docstring."""
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS
    from agentic_librarian.mcp import server as mcp_server

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == "save_to_read"]
    _name, description, schema, fn = entry
    assert fn is mcp_server.save_to_read
    assert schema["required"] == ["work_id", "title"]
    assert schema["properties"] == {
        "work_id": {"type": "string"},
        "title": {"type": "string"},
        "justification": {"type": "string"},
        "because_tropes": {"type": "array", "items": {"type": "string"}},
        "because_title": {"type": "string"},
    }
    assert "NOTHING is saved" in description


def test_claude_present_schema_requires_work_id_title_and_justification():
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == "present_recommendations"]
    picks = entry[2]["properties"]["picks"]
    assert picks["type"] == "array"
    item = picks["items"]
    assert item["type"] == "object"
    assert item["required"] == ["work_id", "title", "justification"]
    assert item["properties"]["work_id"]["type"] == "string"
    assert item["properties"]["title"]["type"] == "string"
    assert "names a different book" in item["properties"]["title"]["description"]
    assert item["properties"]["justification"]["type"] == "string"
    assert item["properties"]["reader_asked"]["type"] == "boolean"
    assert "500" in item["properties"]["justification"]["description"]


def test_claude_present_schema_has_optional_because_fields():
    """GH #68: the same two optional fields ADK declares, with the same descriptions."""
    from agentic_librarian.agents.backends.claude_tools import _TOOL_SCHEMAS
    from agentic_librarian.mcp.server import RecommendationPick

    (entry,) = [t for t in _TOOL_SCHEMAS if t[0] == "present_recommendations"]
    item = entry[2]["properties"]["picks"]["items"]
    fields = RecommendationPick.model_fields
    assert item["properties"]["because_tropes"] == {
        "type": "array",
        "items": {"type": "string"},
        "description": fields["because_tropes"].description,
    }
    assert item["properties"]["because_title"] == {
        "type": "string",
        "description": fields["because_title"].description,
    }
    assert set(item["properties"]) == set(fields)
    assert item["required"] == ["work_id", "title", "justification"]
    assert "because_tropes" in entry[1] and "because_title" in entry[1]  # the tool description


def test_feedback_tools_are_exposed():
    # The conversational Librarian (ADR-045) needs the feedback tools the ADK Librarian has.
    from agentic_librarian.agents.backends.claude_tools import LIBRARIAN_TOOL_NAMES

    assert "mcp__librarian__update_reading_status" in LIBRARIAN_TOOL_NAMES
    assert "mcp__librarian__update_suggestion_status" in LIBRARIAN_TOOL_NAMES


def test_enrich_tool_is_exposed():
    # Verification-by-enrichment (conversation tuning spec): the Librarian enriches explorer
    # discoveries; a null return is the existence check failing.
    from agentic_librarian.agents.backends.claude_tools import LIBRARIAN_TOOL_NAMES

    assert "mcp__librarian__enrich_and_persist_work" in LIBRARIAN_TOOL_NAMES


def test_add_book_tool_is_exposed():
    from agentic_librarian.agents.backends.claude_tools import LIBRARIAN_TOOL_NAMES

    assert "mcp__librarian__add_book_to_history" in LIBRARIAN_TOOL_NAMES
