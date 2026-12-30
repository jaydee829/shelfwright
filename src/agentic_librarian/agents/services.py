import asyncio
import functools
import inspect
import logging
import os
from collections.abc import Callable
from typing import Any, Literal

from google.adk.agents import BaseAgent, LlmAgent
from google.adk.models.base_llm import BaseLlm
from google.adk.models.google_llm import Gemini
from google.adk.tools import AgentTool, BaseTool, FunctionTool, ToolContext
from google.adk.tools.google_search_tool import GoogleSearchTool
from google.adk.utils import _schema_utils as _adk_schema_utils
from google.genai import types as genai_types
from pydantic import BaseModel, ValidationError

from agentic_librarian.agents import genre_list, prompts, style_tags, switches
from agentic_librarian.agents.schemas import CriticVerdict, Discoveries, Targets, TargetsWithGenres
from agentic_librarian.chat import brief
from agentic_librarian.chat.interactions import INTERACTIONS_API_SETTING, interactions_api_allowed
from agentic_librarian.core.search_log import log_grounded_search, response_model_version, warn_if_rerouted
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.ideas.cycle import find_books
from agentic_librarian.llm_retry import RETRY_OPTIONS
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

logger = logging.getLogger(__name__)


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


def _wrapped(tool: FunctionTool, wrap: Callable[[Callable[..., Any]], Callable[..., Any]]) -> FunctionTool:
    """The tool with ``wrap`` round its function. Applied after the switches have chosen the variant,
    so that a wrapper multiplies no variants and a new one cannot be left out of it."""
    return FunctionTool(make_async_tool(wrap(tool.func.__wrapped__)))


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


_warned_interactions_ignored = False


def librarian_uses_interactions_api() -> bool:
    """Whether the evaluation-only ``CHAT_INTERACTIONS_API`` switch is on (GH #193).

    On, the Librarian's model calls go through Gemini's Interactions API; the specialists stay
    on generate_content, since each AgentTool call runs them in a fresh nested session and there
    is nothing to chain. Read when the mesh is built, and by the eval's opener, which keeps the
    interaction ids between turns (``chat/interactions.py``).

    The variable counts only in a process that called ``allow_interactions_api`` (the eval):
    Google retains Interactions API conversations, and this mesh also serves the web chat. Set
    anywhere else it is ignored with one warning, never an error, so a stray variable cannot
    take the chat down.
    """
    global _warned_interactions_ignored
    if not switches.switched_on(INTERACTIONS_API_SETTING):
        return False
    if interactions_api_allowed():
        return True
    if not _warned_interactions_ignored:
        _warned_interactions_ignored = True
        logger.warning(
            "%s=on is ignored: the Interactions API is allowed only in the eval process", INTERACTIONS_API_SETTING
        )
    return False


def _gemini(model_name: str) -> Gemini:
    """Wrap a model id in an ADK Gemini model carrying the shared transient-error retry config, so
    every mesh agent rides through 429/5xx demand spikes instead of crashing the run (REC-020)."""
    return Gemini(model=model_name, retry_options=RETRY_OPTIONS)


ModelFactory = Callable[[str], BaseLlm]
"""Builds an agent's model from its role (``"librarian"``, ``"analyst"``, ``"critic"``): another provider's, which
chooses each role's model itself (GH #190). Without one the mesh is Gemini, on `model_for`'s ids."""


def _model(model_factory: ModelFactory | None, role: Literal["librarian", "analyst", "critic"]) -> BaseLlm:
    """The agent's model: from the given factory, else `_gemini(model_for(role))`, looked up when called so tests can
    patch it."""
    if model_factory is not None:
        return model_factory(role)
    return _gemini(model_for(role))


def _interactions_gemini(model_name: str) -> Gemini:
    """``_gemini`` on Gemini's Interactions API: the Librarian's model with CHAT_INTERACTIONS_API on.

    A separate function so the switch-off path still calls ``_gemini`` exactly as before.
    """
    return Gemini(model=model_name, retry_options=RETRY_OPTIONS, use_interactions_api=True)


# --- SPECIALIST AGENTS ---


class AnalystAgent(LlmAgent):
    """The Strategist. Decomposes vibes into structured tropes/styles and manages User Profile.

    With ``CHAT_READER_PROFILE`` on (GH #258, ADR-103) its one tool is ``get_reader_profile``
    and its instruction is ``analyst_profile``; off, which is what production runs, both are
    as before. Read here, when the agent is built, so the eval can set it per configuration.

    With ``CHAT_GENRE_SEARCH`` on as well (GH #334, ADR-112) the profile rates its genres, and
    the Analyst also names the genres to look for, from the catalog's list.

    ``model_factory`` builds its model from its role; None is Gemini (`_gemini`).
    """

    def __init__(self, model_factory: ModelFactory | None = None):
        reader_profile = switches.reader_profile_on()
        genre_search = switches.genre_search_on()
        if genre_search:
            taste_tool = FunctionTool(make_async_tool(get_reader_profile_with_genres))
        elif reader_profile:
            taste_tool = FunctionTool(make_async_tool(get_reader_profile))
        else:
            taste_tool = FunctionTool(make_async_tool(get_user_trope_preferences))
        super().__init__(
            model=_model(model_factory, "analyst"),
            name="Analyst",
            description="Specializes in extracting structured book attributes and analyzing user taste.",
            instruction=style_tags.analyst_instruction(
                reader_profile=reader_profile, genre_tags=genre_list.current() if genre_search else None
            ),
            tools=[taste_tool],
            output_schema=TargetsWithGenres if genre_search else Targets,
            output_key="targets",
        )


class ExplorerAgent(LlmAgent):
    """The Scout. External web discovery via grounded search (ADR-035)."""

    def __init__(self):
        extra: dict[str, Any] = {}
        if switches.switched_on("CHAT_EXPLORER_LIST"):
            # Evaluation only. The schema goes in the request config, not output_schema, which ADK
            # enforces through function calling and so cannot share a request with the built-in
            # search. ADK refuses response_schema here but not response_json_schema. The eval's paid
            # smoke (run 5493a2b6586f45ba836df2cae6c770c4, 2026-12-16) showed ADK 2.14.1 and the
            # Gemini API both accept it with search kept: both Explorer answers were Discoveries JSON.
            extra["generate_content_config"] = genai_types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=Discoveries.model_json_schema(),
            )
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
            **extra,
        )


class CriticAgent(LlmAgent):
    """The Matchmaker. Nuanced ranking and history validation.

    output_key: when set (the recommendation pipeline passes "critic_verdict"), the Critic's final
    response is written to session state under that key so the pipeline can read it. The
    conversational mesh constructs it without an output_key (it reads the AgentTool return value).

    output_schema: the one-shot pipeline passes CriticVerdict so each pick arrives with its own
    work id and rationale (GH #128). Function tools and output_schema combine (ADR-040, as on the
    Analyst). The conversational mesh leaves it unset: there the Librarian reads prose.

    With ``CHAT_GENRE_SEARCH`` on (GH #334) both of its search tools take genres. With
    ``CHAT_AGENT_BRIEF`` on (GH #182) both also leave out what the Librarian's searches of the turn
    left out. ``model_factory`` builds its model from its role; None is Gemini (`_gemini`)."""

    def __init__(
        self,
        output_key: str | None = None,
        output_schema: type[BaseModel] | None = None,
        *,
        model_factory: ModelFactory | None = None,
    ):
        if switches.genre_search_on():
            instruction = prompts.CRITIC_GENRES_INSTRUCTION
            search_tool = FunctionTool(make_async_tool(search_internal_database_with_genres))
            candidates_tool = FunctionTool(make_async_tool(get_recommendation_candidates_with_genres))
        else:
            instruction = prompts.CRITIC_INSTRUCTION
            search_tool = FunctionTool(make_async_tool(search_internal_database))
            candidates_tool = FunctionTool(make_async_tool(get_recommendation_candidates))
        if switches.agent_brief_on():
            search_tool = _wrapped(search_tool, brief.critics_search)
            candidates_tool = _wrapped(candidates_tool, brief.critics_search)
        if output_schema is not None:
            instruction += prompts.CRITIC_VERDICT_INSTRUCTION
        super().__init__(
            model=_model(model_factory, "critic"),
            name="Critic",
            description="Ranks book candidates using vector similarity and ensures no duplicates in history.",
            instruction=instruction,
            output_key=output_key,
            output_schema=output_schema,
            tools=[
                search_tool,
                FunctionTool(make_async_tool(get_work_details)),
                FunctionTool(make_async_tool(check_reading_history)),
                candidates_tool,
            ],
        )


def _raised_by_schema_check(error: ValidationError, schema: object) -> bool:
    """Whether ``error`` came from ADK's own check of a final answer against ``schema``.

    Read off the traceback: the frame of ADK's ``validate_schema`` holding this very schema.
    A pydantic error raised anywhere else inside the specialist (one of its tools, say) has no
    such frame. If ADK renames that function, this returns False and the error propagates as
    it did before GH #279, which is the safe way to fail.
    """
    tb = error.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        if frame.f_code.co_name == "validate_schema" and frame.f_globals.get("__name__") == _adk_schema_utils.__name__:
            return frame.f_locals.get("schema") is schema
        tb = tb.tb_next
    return False


def _specialist_schema_failure(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, error: Exception
) -> dict[str, str] | None:
    """The Librarian's ``on_tool_error_callback`` (GH #279).

    ADK checks a specialist's ``output_schema`` only after the model has answered, so a
    specialist that replies in prose raises a ValidationError out of its AgentTool and would
    end the reader's turn. That one failure becomes a short error result the Librarian can
    carry on from; the prose is not passed on. Any other error returns None, which makes ADK
    re-raise it unchanged (the call ceiling and cancellation included).
    """
    if not isinstance(tool, AgentTool) or not isinstance(error, ValidationError):
        return None
    schema = getattr(tool.agent, "output_schema", None)
    if schema is None or not _raised_by_schema_check(error, schema):
        return None
    # Only the error kinds: the request carries the reader's words and the error holds the prose.
    kinds = ", ".join(sorted({e["type"] for e in error.errors(include_url=False, include_input=False)}))
    logger.warning(
        "specialist %s answered outside its output schema %s (%s); the Librarian is told it returned no result",
        tool.name,
        getattr(schema, "__name__", type(schema).__name__),
        kinds,
    )
    return {
        "error": f"The {tool.name} returned no result: its answer was not in its required format. Carry on without it."
    }


def _tell_the_helper(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> None:
    """The Librarian's ``before_tool_callback``: the turn's facts go on the request before a
    specialist gets it (GH #182), with ``CHAT_AGENT_BRIEF`` off only today's date for the Explorer.
    ``args`` is ADK's own copy of the call, so the Librarian's history keeps the text it wrote.
    Returns None, so that the tool runs."""
    if isinstance(tool, AgentTool) and "request" in args:
        args["request"] = brief.with_facts(tool.name, args["request"])


def _note_the_answer(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext, tool_response: Any) -> None:
    """The Librarian's ``after_tool_callback`` with ``CHAT_AGENT_BRIEF`` on: the Analyst's targets go
    into the turn's brief. Returns None, so that the Librarian gets the answer unchanged."""
    if isinstance(tool, AgentTool):
        brief.note_answer(tool.name, tool_response)


# --- THE ORCHESTRATOR ---

# The web chat's Librarian instruction: librarian.md rendered in AgentTool terms (ADR-096). A
# module constant so tests can read it without constructing an LlmAgent (which needs a model).
ADK_LIBRARIAN_INSTRUCTION = prompts.ADK_LIBRARIAN_INSTRUCTION


class LibrarianAgent(LlmAgent):
    """The Orchestrator. Manages delegation and conversational feedback.

    With ``CHAT_GENRE_SEARCH`` on (GH #334) its candidate search takes genres. With
    ``CHAT_AGENT_BRIEF`` on (GH #182) that search and the look-up by title are noted in the turn's
    brief, and what the specialists are asked carries the brief's facts for them. With
    ``CHAT_SERIES_ORDER`` on (GH #300) its presenting tool refuses volumes past the reader's next.
    With ``CHAT_IDEAS`` on (GH #347) it finds books with ``find_books``, and holds neither the Analyst
    nor the candidate search; with ``CHAT_CYCLE_CRITIC`` on as well (GH #360) nor the Critic, which is then a
    step of that tool. Whatever the switches, what the Explorer is asked carries today's date.

    ``explorer`` is the Explorer agent, held as an AgentTool, or on a provider whose models cannot run ADK's Explorer
    a ready tool named ``Explorer`` with the agent's one argument (``agents/claude_explorer.py``, GH #190).
    ``model_factory`` builds the Librarian's model from its role; None is Gemini (`_gemini`),
    or Gemini's Interactions API with that switch on."""

    def __init__(self, analyst, explorer, critic, *, model_factory: ModelFactory | None = None):
        if switches.cycle_critic_on():
            instruction = prompts.ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION
            candidates_tool = None
        elif switches.ideas_on():
            instruction = prompts.ADK_LIBRARIAN_IDEAS_INSTRUCTION
            candidates_tool = None
        elif switches.genre_search_on():
            instruction = prompts.ADK_LIBRARIAN_GENRES_INSTRUCTION
            candidates_tool = FunctionTool(make_async_tool(get_recommendation_candidates_with_genres))
        else:
            instruction = ADK_LIBRARIAN_INSTRUCTION
            candidates_tool = FunctionTool(make_async_tool(get_recommendation_candidates))
        look_up_tool = FunctionTool(make_async_tool(enrich_and_persist_work))
        if switches.series_order_on():
            presenting_tool = FunctionTool(make_async_tool(present_recommendations_in_order))
        else:
            presenting_tool = FunctionTool(make_async_tool(present_recommendations))
        around_tools: dict[str, Any] = {"before_tool_callback": _tell_the_helper}
        if switches.agent_brief_on():
            if candidates_tool is not None:
                candidates_tool = _wrapped(candidates_tool, brief.librarians_search)
            look_up_tool = _wrapped(look_up_tool, brief.librarians_look_up)
            around_tools["after_tool_callback"] = _note_the_answer
        if candidates_tool is None:
            helpers = [explorer] if switches.cycle_critic_on() else [explorer, critic]
            finding_tools = [FunctionTool(make_async_tool(find_books)), *map(_helper_tool, helpers)]
        else:
            finding_tools = [AgentTool(analyst), _helper_tool(explorer), AgentTool(critic), candidates_tool]
        if model_factory is not None:
            model = model_factory("librarian")
        elif librarian_uses_interactions_api():
            model = _interactions_gemini(model_for("librarian"))
        else:
            model = _gemini(model_for("librarian"))
        super().__init__(
            model=model,
            name="Librarian",
            description="The entry point for users. Orchestrates the recommendation process.",
            instruction=instruction,
            on_tool_error_callback=_specialist_schema_failure,
            tools=[
                *finding_tools,
                FunctionTool(make_async_tool(check_reading_history)),
                FunctionTool(make_async_tool(add_book_to_history)),
                look_up_tool,
                FunctionTool(make_async_tool(update_reading_status)),
                FunctionTool(make_async_tool(update_suggestion_status)),
                presenting_tool,
                FunctionTool(make_async_tool(recall_pitches)),
                FunctionTool(make_async_tool(save_to_read)),
                FunctionTool(make_async_tool(get_to_read_list)),
            ],
            **around_tools,
        )


def _helper_tool(helper: BaseAgent | BaseTool) -> BaseTool:
    """A specialist as the Librarian's tool: an agent as an AgentTool; a tool given ready (the Claude Explorer's) as it
    is. The tool is built by its provider's code, so every tool this module builds stays readable by name here."""
    if isinstance(helper, BaseAgent):
        return AgentTool(helper)
    return helper


# --- THE MESH FACTORY ---


def create_agent_mesh(model_factory: ModelFactory | None = None, explorer: BaseTool | None = None) -> dict[str, Any]:
    """Initializes and connects the agents using the AgentTool delegation pattern.

    Args:
        model_factory: Builds every agent's model from its role. None, which is what the web chat runs, is
            Gemini, exactly as before; another provider's (GH #190) runs the whole mesh on it.
        explorer: The Explorer as a ready tool named ``Explorer``, in place of ADK's Explorer agent, whose built-in
            Google search only Gemini can run (`agents/claude_explorer.py`). None builds the agent.

    Returns:
        The agents by role; ``explorer`` is the agent or the tool given.
    """
    analyst = AnalystAgent(model_factory=model_factory)
    explorer_helper = explorer if explorer is not None else ExplorerAgent()
    # CHAT_CRITIC_VERDICT=on (evaluation only): the Librarian then receives the verdict JSON.
    critic = CriticAgent(
        output_schema=CriticVerdict if switches.switched_on("CHAT_CRITIC_VERDICT") else None,
        model_factory=model_factory,
    )

    # The Librarian is initialized with its staff of specialists
    librarian = LibrarianAgent(analyst=analyst, explorer=explorer_helper, critic=critic, model_factory=model_factory)

    return {"librarian": librarian, "analyst": analyst, "explorer": explorer_helper, "critic": critic}
