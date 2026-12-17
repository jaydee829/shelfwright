"""The tools each chat agent holds, as plain data a non-ADK backend can read (GH #189).

``agents/services.py`` still builds the ADK tools; stage 1 must not change it before the
comparison exists. So the same tools are listed here a second time, and
``test/unit/test_tool_registry.py`` compares this list with what ADK builds from the live code,
tool by tool, so the two cannot drift apart unnoticed. A later PR makes ADK read its tools from
this registry instead.

The order of each tuple matters: it is the order the model sees its tools in, and the order
``services.py`` lists them in.

This module imports no ADK, so the evaluation and a Claude backend can load it without it.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agentic_librarian.mcp.server import (
    add_book_to_history,
    check_reading_history,
    enrich_and_persist_work,
    get_recommendation_candidates,
    get_to_read_list,
    get_user_trope_preferences,
    get_work_details,
    present_recommendations,
    recall_pitches,
    save_to_read,
    search_internal_database,
    update_reading_status,
    update_suggestion_status,
)


@dataclass(frozen=True)
class FunctionToolSpec:
    """A plain function the agent may call; the model sees its signature and docstring."""

    fn: Callable[..., Any]

    @property
    def name(self) -> str:
        """The tool's name, which is the function's."""
        return self.fn.__name__


@dataclass(frozen=True)
class AgentToolSpec:
    """Another agent offered as a tool; the model sees its description and one text request."""

    name: str
    description: str


@dataclass(frozen=True)
class WebSearchSpec:
    """The model provider's built-in web search, which has no declaration of ours."""


ToolSpec = FunctionToolSpec | AgentToolSpec | WebSearchSpec


@dataclass(frozen=True)
class ParameterSpec:
    """One parameter of a tool: its name, whether it must be given, and its type annotation."""

    name: str
    required: bool
    annotation: Any


@dataclass(frozen=True)
class ToolDeclaration:
    """What the model is told about one tool."""

    name: str
    description: str
    parameters: tuple[ParameterSpec, ...]


# What ADK declares for every AgentTool (Task 1's snapshot): one required text parameter.
SPECIALIST_PARAMETERS: tuple[ParameterSpec, ...] = (ParameterSpec("request", True, str),)

AGENT_TOOLS: Mapping[str, tuple[ToolSpec, ...]] = {
    "Librarian": (
        AgentToolSpec("Analyst", "Specializes in extracting structured book attributes and analyzing user taste."),
        AgentToolSpec("Explorer", "Discovers new/recent books from the web using grounded search."),
        AgentToolSpec("Critic", "Ranks book candidates using vector similarity and ensures no duplicates in history."),
        FunctionToolSpec(get_recommendation_candidates),
        FunctionToolSpec(check_reading_history),
        FunctionToolSpec(add_book_to_history),
        FunctionToolSpec(enrich_and_persist_work),
        FunctionToolSpec(update_reading_status),
        FunctionToolSpec(update_suggestion_status),
        FunctionToolSpec(present_recommendations),
        FunctionToolSpec(recall_pitches),
        FunctionToolSpec(save_to_read),
        FunctionToolSpec(get_to_read_list),
    ),
    "Analyst": (FunctionToolSpec(get_user_trope_preferences),),
    "Critic": (
        FunctionToolSpec(search_internal_database),
        FunctionToolSpec(get_work_details),
        FunctionToolSpec(check_reading_history),
        FunctionToolSpec(get_recommendation_candidates),
    ),
    "Explorer": (WebSearchSpec(),),
}


def declaration(spec: FunctionToolSpec | AgentToolSpec) -> ToolDeclaration:
    """Describe a tool the way the model is told about it.

    Args:
        spec: A function tool or an agent offered as a tool.

    Returns:
        The tool's name, description and parameters. A function's description is its
        docstring cleaned the way ADK cleans it (``inspect.getdoc``: dedented, outer blank
        lines dropped); a parameter is required when it has no default.
    """
    if isinstance(spec, AgentToolSpec):
        return ToolDeclaration(spec.name, spec.description, SPECIALIST_PARAMETERS)
    signature = inspect.signature(spec.fn)
    parameters = tuple(
        ParameterSpec(
            p.name,
            p.default is inspect.Parameter.empty,
            None if p.annotation is inspect.Parameter.empty else p.annotation,
        )
        for p in signature.parameters.values()
    )
    return ToolDeclaration(spec.name, inspect.getdoc(spec.fn) or "", parameters)
