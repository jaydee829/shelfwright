"""The tools each chat agent holds, as plain data a non-ADK backend can read (GH #189).

``agents/services.py`` still builds the ADK tools; stage 1 must not change it before the
comparison exists. So the same tools are listed here a second time, and
``test/unit/test_tool_registry.py`` compares this list with what ADK builds from the live code,
tool by tool, so the two cannot drift apart unnoticed. A later PR makes ADK read its tools from
this registry instead.

The order of each tuple matters: it is the order the model sees its tools in, and the order
``services.py`` lists them in.

``AGENT_TOOLS`` is the mesh with every switch off, which is what production runs. A backend
asks ``agent_tools()``, which follows ``CHAT_READER_PROFILE`` as the mesh does (GH #258): on,
the Analyst holds ``get_reader_profile`` in place of ``get_user_trope_preferences``. With
``CHAT_GENRE_SEARCH`` on as well (GH #334) the search tools take genres and the profile rates
them: other functions under the same names. With ``CHAT_AGENT_BRIEF`` on (GH #182) the search
tools of the Librarian and the Critic are wrapped, whichever of those they are, and so is the
Librarian's look-up by title. With ``CHAT_SERIES_ORDER`` on (GH #300) the presenting tool also
refuses later volumes: another function under the same name.

With ``CHAT_IDEAS`` on (GH #347) the Librarian holds ``find_books`` in the place of the Analyst and
of the candidate search, and genre search is off. No agent holds the Analyst then: the mesh still
builds it, and nobody calls it. The other two switches work as before on the tools that are left.
With ``CHAT_CYCLE_CRITIC`` on as well (GH #360) the same goes for the Critic: it is a step of
``find_books`` then.

This module imports no ADK, so the evaluation and a Claude backend can load it without it.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from agentic_librarian.agents import switches
from agentic_librarian.chat import brief
from agentic_librarian.ideas.cycle import find_books
from agentic_librarian.mcp.server import (
    add_book_to_history,
    check_reading_history,
    enrich_and_persist_work,
    get_reader_profile,
    get_reader_profile_with_genres,
    get_recommendation_candidates,
    get_recommendation_candidates_with_genres,
    get_to_read_list,
    get_user_trope_preferences,
    get_work_details,
    present_recommendations,
    present_recommendations_in_order,
    recall_pitches,
    save_to_read,
    search_internal_database,
    search_internal_database_with_genres,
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

# The Analyst's tools with CHAT_READER_PROFILE on: one tool, in place of the one above.
READER_PROFILE_ANALYST_TOOLS: tuple[ToolSpec, ...] = (FunctionToolSpec(get_reader_profile),)


# With CHAT_GENRE_SEARCH on too: the function that takes each tool's place, under its name.
_WITH_GENRES: Mapping[Callable[..., Any], Callable[..., Any]] = {
    search_internal_database: search_internal_database_with_genres,
    get_recommendation_candidates: get_recommendation_candidates_with_genres,
    get_reader_profile: get_reader_profile_with_genres,
}


def _with_genres(spec: ToolSpec) -> ToolSpec:
    return FunctionToolSpec(_WITH_GENRES.get(spec.fn, spec.fn)) if isinstance(spec, FunctionToolSpec) else spec


# With CHAT_AGENT_BRIEF on: which tools are wrapped, by agent and tool name, and in what.
_WITH_BRIEF: Mapping[tuple[str, str], Callable[[Callable[..., Any]], Callable[..., Any]]] = {
    (brief.LIBRARIAN, "get_recommendation_candidates"): brief.librarians_search,
    (brief.LIBRARIAN, "enrich_and_persist_work"): brief.librarians_look_up,
    (brief.CRITIC, "get_recommendation_candidates"): brief.critics_search,
    (brief.CRITIC, "search_internal_database"): brief.critics_search,
}


def _with_brief(agent: str, spec: ToolSpec) -> ToolSpec:
    wrap = _WITH_BRIEF.get((agent, spec.name)) if isinstance(spec, FunctionToolSpec) else None
    return FunctionToolSpec(wrap(spec.fn)) if wrap else spec


def _in_order(spec: ToolSpec) -> ToolSpec:
    """With CHAT_SERIES_ORDER on: the presenting tool that refuses later volumes, in the other's place."""
    presenting = isinstance(spec, FunctionToolSpec) and spec.fn is present_recommendations
    return FunctionToolSpec(present_recommendations_in_order) if presenting else spec


def _with_ideas(specs: tuple[ToolSpec, ...], cycle_critic: bool) -> tuple[ToolSpec, ...]:
    """With CHAT_IDEAS on: the Librarian's tools with `find_books` first, and without those it stands for."""
    replaced = ("Analyst", "get_recommendation_candidates", *(["Critic"] if cycle_critic else []))
    return (FunctionToolSpec(find_books), *(spec for spec in specs if spec.name not in replaced))


def agent_tools(
    reader_profile: bool | None = None,
    genre_search: bool | None = None,
    agent_brief: bool | None = None,
    series_order: bool | None = None,
    ideas: bool | None = None,
    cycle_critic: bool | None = None,
) -> Mapping[str, tuple[ToolSpec, ...]]:
    """The tools each agent holds, as the mesh is built.

    Args:
        reader_profile: Whether the Analyst reads the reader profile. None reads
            ``CHAT_READER_PROFILE`` now, as ``services.AnalystAgent`` does when it is built.
        genre_search: Whether the searches take genres. None reads ``CHAT_GENRE_SEARCH`` now.
            Counts only with the reader profile, as in the mesh.
        agent_brief: Whether the tools fill the turn's brief and keep to it (GH #182). None
            reads ``CHAT_AGENT_BRIEF`` now.
        series_order: Whether the presenting tool refuses later volumes (GH #300). None reads
            ``CHAT_SERIES_ORDER`` now.
        ideas: Whether the Librarian finds books with ``find_books`` (GH #347). None reads ``CHAT_IDEAS``
            now. Genre search counts for nothing then.
        cycle_critic: Whether the Critic is a step of ``find_books`` and no tool (GH #360). None reads
            ``CHAT_CYCLE_CRITIC`` now. Counts only with ``ideas``, as in the mesh.

    Returns:
        ``AGENT_TOOLS`` itself when every switch is off; otherwise the same mapping with the
        switched tools replaced.
    """
    ideas = switches.ideas_on() if ideas is None else ideas
    tools = _variants(reader_profile, False if ideas else genre_search)
    if ideas:
        critic = switches.switched_on(switches.CYCLE_CRITIC_SETTING) if cycle_critic is None else cycle_critic
        tools = {**tools, brief.LIBRARIAN: _with_ideas(tools[brief.LIBRARIAN], critic)}
    if switches.series_order_on() if series_order is None else series_order:
        tools = {agent: tuple(_in_order(spec) for spec in specs) for agent, specs in tools.items()}
    if switches.agent_brief_on() if agent_brief is None else agent_brief:
        return {agent: tuple(_with_brief(agent, spec) for spec in specs) for agent, specs in tools.items()}
    return tools


def _variants(reader_profile: bool | None, genre_search: bool | None) -> Mapping[str, tuple[ToolSpec, ...]]:
    if not (switches.reader_profile_on() if reader_profile is None else reader_profile):
        return AGENT_TOOLS
    tools = {**AGENT_TOOLS, "Analyst": READER_PROFILE_ANALYST_TOOLS}
    if switches.genre_search_on() if genre_search is None else genre_search:
        return {agent: tuple(_with_genres(spec) for spec in specs) for agent, specs in tools.items()}
    return tools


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
