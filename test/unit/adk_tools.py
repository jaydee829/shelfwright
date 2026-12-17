"""Read ADK's own declaration of a tool, for comparison with the tool registry (GH #189)."""

from __future__ import annotations

from typing import Any

from agentic_librarian.agents.tool_registry import ParameterSpec, ToolDeclaration


def adk_declaration(tool: Any) -> ToolDeclaration:
    """What ADK tells Gemini about a function tool or an agent tool.

    Args:
        tool: An ADK ``FunctionTool`` or ``AgentTool``.

    Returns:
        Its name, description and parameter names with their required flags. Annotations are
        left ``None``: only names, required fields and the description are compared.
    """
    declared = tool._get_declaration()  # noqa: SLF001 - the declaration ADK sends to the model
    schema = declared.parameters_json_schema
    if schema is None and declared.parameters is not None:
        schema = declared.parameters.model_dump(mode="json", exclude_none=True)
    schema = schema or {}
    required = set(schema.get("required") or [])
    properties = schema.get("properties") or {}
    parameters = tuple(ParameterSpec(name, name in required, None) for name in properties)
    return ToolDeclaration(declared.name, declared.description or "", parameters)
