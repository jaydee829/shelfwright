import asyncio
import functools
import inspect
import logging
import os
from typing import Literal

from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.adk.tools import AgentTool, FunctionTool
from google.adk.tools.google_search_tool import GoogleSearchTool
from pydantic import BaseModel

from agentic_librarian.agents import prompts, style_tags
from agentic_librarian.agents.schemas import Targets
from agentic_librarian.core.search_log import log_grounded_search, response_model_version, warn_if_rerouted
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.llm_retry import RETRY_OPTIONS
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


def make_async_tool(fn):
    """Wrap a sync MCP tool as a coroutine running via asyncio.to_thread (GH #93):
    ADK's FunctionTool calls sync functions INLINE on the event loop, so one user's
    slow tool (DB + embedding + scout calls) stalls every concurrent request and SSE
    stream on the instance. to_thread copies the calling context, so the
    get_required_user_id() ContextVar still resolves (the agents/metering usage plugin
    precedent). __signature__/__name__/__doc__ are preserved because ADK builds the
    tool schema from them."""

    @functools.wraps(fn)
    async def _async_tool(*args, **kwargs):
        return await asyncio.to_thread(fn, *args, **kwargs)

    _async_tool.__signature__ = inspect.signature(fn)
    return _async_tool


_AGENT_MODEL_SETTINGS = {
    "librarian": "LIBRARIAN_MODEL",
    "analyst": "ANALYST_MODEL",
    "critic": "CRITIC_MODEL",
}


def model_for(agent: Literal["librarian", "analyst", "critic"]) -> str:
    """Generative model for one of the NON-grounding mesh agents.

    Reads the agent's own setting (LIBRARIAN_MODEL, ANALYST_MODEL or CRITIC_MODEL), then the
    shared GEMINI_MODEL, then gemini-3.1-flash-lite: stable, high free-tier throughput, no
    grounding needed here, and it keeps these agents off the grounding model's capacity
    (REC-020). A blank setting counts as unset. Read when the agent is built, so the
    evaluation suite can vary the model per agent without touching the shared setting.

    Args:
        agent: Which agent the model is for.

    Returns:
        The model id.
    """
    return os.environ.get(_AGENT_MODEL_SETTINGS[agent]) or os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite"


def _grounding_model() -> str:
    """Generative model for grounded web discovery (the Explorer): the same model as the grounded
    scouts (core/tiers.grounding_model_name; GROUNDING_MODEL, then EXPLORER_MODEL for back-compat)."""
    return grounding_model_name()


def _log_explorer_search(callback_context, llm_response) -> None:
    """ADK ``after_model_callback``: the Explorer's searches are billed like the scouts', so
    each of its model responses logs the same ``grounded_search`` line. Returns None, which
    leaves the response unchanged; never raises, since an exception here would fail the turn."""
    try:
        requested = _grounding_model()
        warn_if_rerouted(requested, llm_response, "adk.explorer")
        meta = getattr(llm_response, "grounding_metadata", None)
        queries = [q for q in (getattr(meta, "web_search_queries", None) or []) if isinstance(q, str) and q]
        log_grounded_search(
            requested_model=requested,
            model_version=response_model_version(llm_response),
            search_queries=len(queries),
            grounding_record="absent" if meta is None else ("present" if queries else "empty"),
            caller="adk.explorer",
        )
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("could not log grounded_search for the Explorer", exc_info=True)
    return None


def _gemini(model_name: str) -> Gemini:
    """Wrap a model id in an ADK Gemini model carrying the shared transient-error retry config, so
    every mesh agent rides through 429/5xx demand spikes instead of crashing the run (REC-020)."""
    return Gemini(model=model_name, retry_options=RETRY_OPTIONS)


# --- SPECIALIST AGENTS ---


class AnalystAgent(LlmAgent):
    """The Strategist. Decomposes vibes into structured tropes/styles and manages User Profile."""

    def __init__(self):
        super().__init__(
            model=_gemini(model_for("analyst")),
            name="Analyst",
            description="Specializes in extracting structured book attributes and analyzing user taste.",
            instruction=style_tags.analyst_instruction(),
            tools=[FunctionTool(make_async_tool(get_user_trope_preferences))],
            output_schema=Targets,
            output_key="targets",
        )


class ExplorerAgent(LlmAgent):
    """The Scout. External web discovery via grounded search (ADR-035)."""

    def __init__(self):
        super().__init__(
            model=_gemini(_grounding_model()),
            name="Explorer",
            description="Discovers new/recent books from the web using grounded search.",
            instruction=prompts.EXPLORER_INSTRUCTION,
            # NOTE: no output_schema here. google_search is a built-in tool, and Gemini rejects
            # combining a built-in tool with function-calling (which is how output_schema is
            # enforced) in one request. The Explorer therefore emits JSON-as-text; the pipeline's
            # Enrichment step parses it (coerce_schema_value -> json.loads). See ADR-040.
            tools=[GoogleSearchTool(bypass_multi_tools_limit=True)],
            output_key="discoveries",
            after_model_callback=_log_explorer_search,
        )


class CriticAgent(LlmAgent):
    """The Matchmaker. Nuanced ranking and history validation.

    output_key: when set (the recommendation pipeline passes "critic_verdict"), the Critic's final
    response is written to session state under that key so the pipeline can read it. The
    conversational mesh constructs it without an output_key (it reads the AgentTool return value).

    output_schema: the one-shot pipeline passes CriticVerdict so each pick arrives with its own
    work id and rationale (GH #128). Function tools and output_schema combine (ADR-040, as on the
    Analyst). The conversational mesh leaves it unset: there the Librarian reads prose."""

    def __init__(self, output_key: str | None = None, output_schema: type[BaseModel] | None = None):
        instruction = prompts.CRITIC_INSTRUCTION
        if output_schema is not None:
            instruction += prompts.CRITIC_VERDICT_INSTRUCTION
        super().__init__(
            model=_gemini(model_for("critic")),
            name="Critic",
            description="Ranks book candidates using vector similarity and ensures no duplicates in history.",
            instruction=instruction,
            output_key=output_key,
            output_schema=output_schema,
            tools=[
                FunctionTool(make_async_tool(search_internal_database)),
                FunctionTool(make_async_tool(get_work_details)),
                FunctionTool(make_async_tool(check_reading_history)),
                FunctionTool(make_async_tool(get_recommendation_candidates)),
            ],
        )


# --- THE ORCHESTRATOR ---

# The web chat's Librarian instruction: librarian.md rendered in AgentTool terms (ADR-096). A
# module constant so tests can read it without constructing an LlmAgent (which needs a model).
ADK_LIBRARIAN_INSTRUCTION = prompts.ADK_LIBRARIAN_INSTRUCTION


class LibrarianAgent(LlmAgent):
    """The Orchestrator. Manages delegation and conversational feedback."""

    def __init__(self, analyst, explorer, critic):
        super().__init__(
            model=_gemini(model_for("librarian")),
            name="Librarian",
            description="The entry point for users. Orchestrates the recommendation process.",
            instruction=ADK_LIBRARIAN_INSTRUCTION,
            tools=[
                AgentTool(analyst),
                AgentTool(explorer),
                AgentTool(critic),
                FunctionTool(make_async_tool(get_recommendation_candidates)),
                FunctionTool(make_async_tool(check_reading_history)),
                FunctionTool(make_async_tool(add_book_to_history)),
                FunctionTool(make_async_tool(enrich_and_persist_work)),
                FunctionTool(make_async_tool(update_reading_status)),
                FunctionTool(make_async_tool(update_suggestion_status)),
                FunctionTool(make_async_tool(present_recommendations)),
                FunctionTool(make_async_tool(recall_pitches)),
                FunctionTool(make_async_tool(save_to_read)),
                FunctionTool(make_async_tool(get_to_read_list)),
            ],
        )


# --- THE MESH FACTORY ---


def create_agent_mesh():
    """Initializes and connects the agents using the AgentTool delegation pattern."""
    analyst = AnalystAgent()
    explorer = ExplorerAgent()
    critic = CriticAgent()

    # The Librarian is initialized with its staff of specialists
    librarian = LibrarianAgent(analyst=analyst, explorer=explorer, critic=critic)

    return {"librarian": librarian, "analyst": analyst, "explorer": explorer, "critic": critic}
