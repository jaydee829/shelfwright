"""Expose the existing MCP tool functions to the Claude Agent SDK as an in-process SDK MCP server,
so the Claude backend reuses the SAME tool logic (and set_db_manager test injection) as ADK."""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from agentic_librarian.core.formats import CANONICAL_FORMATS
from agentic_librarian.mcp import server as mcp_server

_SERVER_NAME = "librarian"

_STR = {"type": "string"}
_INT = {"type": "integer"}
# The four formats the catalog stores (GH #81); the tools refuse anything else.
_FORMAT = {"type": "string", "enum": list(CANONICAL_FORMATS)}
_STR_ARRAY = {"type": "array", "items": {"type": "string"}}


# A RecommendationPick field's annotation -> its JSON Schema. A field of a type not listed
# here fails at import (KeyError) rather than reaching Claude untyped.
_JSON_SCHEMAS: dict[Any, dict[str, Any]] = {
    str: _STR,
    bool: {"type": "boolean"},
    int: _INT,
    list[str]: _STR_ARRAY,
}


def _doc(fn) -> str:
    """A tool's description is its function's docstring (GH #128, #163): ADK builds its
    description from the same text, so the two backends cannot drift on a tool's contract."""
    return inspect.getdoc(fn) or ""


def _schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    """Full JSON Schema object so we control `required` ourselves — the SDK's dict[str, type]
    shorthand marks EVERY key required, which would force Claude to supply optional params."""
    return {"type": "object", "properties": properties, "required": required}


# Per-tool JSON Schemas matching the real function signatures in mcp/server.py. `required` lists ONLY
# the params without defaults; optional params (target_styles, limit, reader_asked) are omitted from
# `required` so Claude may leave them out and the function's defaults apply. `fn(**args)` forwards them.
_TOOL_SCHEMAS: list[tuple[str, str, dict[str, Any], Any]] = [
    (
        "get_user_trope_preferences",
        "Aggregate the user's frequent tropes.",
        _schema({"limit": _INT}, required=[]),
        mcp_server.get_user_trope_preferences,
    ),
    (
        "search_internal_database",
        "Vector search the catalog by tropes/styles; exclude_* are negative targets (session constraints). "
        "Styles may be exact approved style tags (e.g. Fast-Paced, Dry) or free text; exact tags match best.",
        _schema(
            {
                "target_tropes": _STR_ARRAY,
                "target_styles": _STR_ARRAY,
                "limit": _INT,
                "exclude_tropes": _STR_ARRAY,
                "exclude_styles": _STR_ARRAY,
            },
            required=["target_tropes"],
        ),
        mcp_server.search_internal_database,
    ),
    (
        "get_to_read_list",
        _doc(mcp_server.get_to_read_list),
        _schema({"target_tropes": _STR_ARRAY, "target_styles": _STR_ARRAY, "limit": _INT}, required=["target_tropes"]),
        mcp_server.get_to_read_list,
    ),
    (
        "get_recommendation_candidates",
        _doc(mcp_server.get_recommendation_candidates),
        _schema(
            {
                "target_tropes": _STR_ARRAY,
                "target_styles": _STR_ARRAY,
                "limit": _INT,
                "exclude_tropes": _STR_ARRAY,
                "exclude_styles": _STR_ARRAY,
            },
            required=["target_tropes"],
        ),
        mcp_server.get_recommendation_candidates,
    ),
    (
        "get_work_details",
        "Deep metadata + tropes + styles for a work id. styles is per style field: a list of approved "
        "tags for a style-tagged book (the book's own; an empty list = unknown, nothing is taken from "
        "the author), or one free-text description for a book not tagged yet.",
        _schema({"work_id": _STR}, required=["work_id"]),
        mcp_server.get_work_details,
    ),
    (
        "check_reading_history",
        "Read status + re-read eligibility for a title.",
        _schema({"title": _STR, "author": _STR}, required=["title", "author"]),
        mcp_server.check_reading_history,
    ),
    (
        "present_recommendations",
        _doc(mcp_server.present_recommendations),
        _schema(
            {
                "picks": {
                    "type": "array",
                    "items": _schema(
                        {
                            name: {**_JSON_SCHEMAS[field.annotation], "description": field.description}
                            for name, field in mcp_server.RecommendationPick.model_fields.items()
                        },
                        required=[
                            name
                            for name, field in mcp_server.RecommendationPick.model_fields.items()
                            if field.is_required()
                        ],
                    ),
                }
            },
            required=["picks"],
        ),
        mcp_server.present_recommendations,
    ),
    (
        "recall_pitches",
        _doc(mcp_server.recall_pitches),
        _schema({"description": _STR, "limit": _INT}, required=["description"]),
        mcp_server.recall_pitches,
    ),
    (
        "save_to_read",
        _doc(mcp_server.save_to_read),
        _schema(
            {
                "work_id": _STR,
                "title": _STR,
                "justification": _STR,
                "because_tropes": _STR_ARRAY,
                "because_title": _STR,
            },
            required=["work_id", "title"],
        ),
        mcp_server.save_to_read,
    ),
    (
        "update_reading_status",
        _doc(mcp_server.update_reading_status),
        _schema(
            {
                "title": _STR,
                "author": _STR,
                "status": {**_STR, "enum": list(mcp_server._READING_STATUSES)},
                "notes": _STR,
                "date_completed": _STR,
                "year": _INT,
                "format": _FORMAT,
            },
            required=["title", "author", "status"],
        ),
        mcp_server.update_reading_status,
    ),
    (
        "update_suggestion_status",
        _doc(mcp_server.update_suggestion_status),
        _schema(
            {"work_id": _STR, "status": {**_STR, "enum": list(mcp_server._SUGGESTION_STATUSES)}, "title": _STR},
            required=["work_id", "status", "title"],
        ),
        mcp_server.update_suggestion_status,
    ),
    (
        "enrich_and_persist_work",
        "Verify + enrich a discovered book via the scouts and persist it to the catalog; returns the work id, or null if the title does not resolve. format is ebook, audiobook, paperback or hardcover (default ebook).",
        _schema({"title": _STR, "author": _STR, "format": _FORMAT}, required=["title", "author"]),
        mcp_server.enrich_and_persist_work,
    ),
    (
        "add_book_to_history",
        "Add ONE book to the reading history (enrich first if needed); a re-read with a new date adds a new read event. format is ebook, audiobook, paperback or hardcover (default ebook).",
        _schema(
            {
                "title": _STR,
                "author": _STR,
                "date_completed": _STR,
                "rating": _INT,
                "format": _FORMAT,
                "notes": _STR,
            },
            required=["title", "author"],
        ),
        mcp_server.add_book_to_history,
    ),
]

LIBRARIAN_TOOL_NAMES = [f"mcp__{_SERVER_NAME}__{short}" for short, _, _, _ in _TOOL_SCHEMAS]


def _wrap(short: str, description: str, schema: dict[str, Any], fn: Any):
    sig = inspect.signature(fn)
    has_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())

    @tool(short, description, schema)
    async def _handler(args: dict[str, Any] | None = None) -> dict[str, Any]:
        # Defensive: the model may call with no args or hallucinate extra keys. Default to {} and,
        # unless the function takes **kwargs, drop keys it doesn't accept — so fn(**actual) can't TypeError.
        actual = args or {}
        if not has_kwargs:
            actual = {k: v for k, v in actual.items() if k in sig.parameters}
        result = await asyncio.to_thread(fn, **actual)  # off-thread: blocking DB call
        return {"content": [{"type": "text", "text": json.dumps(result, default=str)}]}

    return _handler


def build_librarian_mcp_server():
    """Build the in-process SDK MCP server exposing the librarian DB tools."""
    return create_sdk_mcp_server(
        name=_SERVER_NAME,
        version="1.0.0",
        tools=[_wrap(short, desc, schema, fn) for short, desc, schema, fn in _TOOL_SCHEMAS],
    )
