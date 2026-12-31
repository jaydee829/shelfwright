"""Usage metering for ADK runs: one usage row per model call, wherever the call happens (GH #193).

Metering lives in an ADK plugin, not in the loop over a runner's events. The chat Librarian
holds the Analyst, Explorer and Critic as AgentTools; an AgentTool runs its agent in a nested
Runner whose events are consumed inside the tool and never reach the outer event stream
(google/adk/tools/agent_tool.py, ``AgentTool.run_async``), so an event loop only ever saw the
Librarian's own calls. A plugin's ``after_model_callback`` runs for every model response in
the runner that made the call, and AgentTool hands its parent's plugins to the nested Runner
(``include_plugins=True``, the default). One plugin on the root runner therefore sees every call
exactly once, on the chat mesh and the one-shot pipeline alike, and nothing else may meter ADK
calls: a second meter (an event loop, an agent callback) would count them twice.

The row's conversation id comes from `metering_conversation`, set by the code that drives the
root runner. A nested Runner opens its own throwaway session, so its session id is not the
conversation's. ADK starts the run's tasks inside the caller's context, and a task copies the
context it is created in, so the value (like the user id) reaches nested runs and the
``asyncio.to_thread`` that performs the insert.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from google.adk.agents import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.agents.llm_agent import LlmAgent
from google.adk.apps import App
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.runners import Runner
from google.adk.sessions import BaseSessionService

from agentic_librarian.core.search_log import response_model_version
from agentic_librarian.core.usage import record_llm_call
from agentic_librarian.scouts.grounded_llm import gemini_token_counts

logger = logging.getLogger(__name__)

_current_conversation_id: ContextVar[UUID | None] = ContextVar("metered_conversation_id", default=None)

_FALLBACK_MODEL = "gemini-3.1-flash-lite"


@contextmanager
def metering_conversation(conversation_id: UUID | None) -> Iterator[None]:
    """Attribute every model call made inside the block to ``conversation_id``.

    Enter it around the whole iteration of a root runner's ``run_async``: the run's tasks are
    created during that iteration and copy the context then.
    """
    token = _current_conversation_id.set(conversation_id)
    try:
        yield
    finally:
        _current_conversation_id.reset(token)


def _requested_model(callback_context: CallbackContext) -> str:
    """The calling agent's configured model, for a response that names none."""
    try:
        agent = callback_context._invocation_context.agent  # noqa: SLF001 - no public accessor
        model = agent.model if isinstance(agent, LlmAgent) else None
        name = model if isinstance(model, str) else getattr(model, "model", None)
        if isinstance(name, str) and name:
            return name
    except Exception:  # noqa: BLE001 - a fallback name must not cost the row
        pass
    return os.environ.get("GEMINI_MODEL") or _FALLBACK_MODEL


def current_conversation_id() -> UUID | None:
    """The conversation `metering_conversation` attributes calls to here, for a meter outside ADK (GH #190)."""
    return _current_conversation_id.get()


class UsageMeteringPlugin(BasePlugin):
    """Writes one usage row per model call made in the runner tree it is installed on.

    Every agent of a mesh runs on one provider for a turn, on one key (GH #190), so the vendor and the key source
    are the plugin's, given when the runner is built: Gemini on the app's key unless told otherwise.
    """

    def __init__(self, *, vendor: str = "gemini", key_source: str = "app") -> None:
        super().__init__(name="usage_metering")
        self._vendor = vendor
        self._key_source = key_source

    async def after_model_callback(
        self, *, callback_context: CallbackContext, llm_response: LlmResponse
    ) -> LlmResponse | None:
        """Meter one model response; always return None so the response is left unchanged.

        Partial responses are skipped: in streaming mode ADK calls this for every chunk, and
        only the final, non-partial response stands for the call. Never raises: ADK turns a
        plugin exception into a failed turn, and the call is already paid for.
        """
        try:
            if llm_response.partial:
                return None
            usage_metadata = llm_response.usage_metadata
            if usage_metadata is None:
                return None
            input_tokens, output_tokens = gemini_token_counts(usage_metadata)
            # The answering model, as the chat mesh has always recorded it (ADR-089 keeps the
            # mesh on model_version; the scouts record the requested name).
            model = response_model_version(llm_response) or _requested_model(callback_context)
            # INF-030: the INSERT is synchronous; to_thread keeps it off the event loop and
            # copies the context, so the user and conversation id still resolve.
            # Passed only when it is not the app's, so the Gemini path's call is what it was.
            extra: dict = {} if self._key_source == "app" else {"key_source": self._key_source}
            # Claude's cache reads and writes, as ADK keeps them on the usage (models/anthropic_llm.py); never for
            # Gemini, whose rows stay as they were.
            if self._vendor == "anthropic":
                extra["cache_read_input_tokens"] = usage_metadata.cached_content_token_count
                extra["cache_creation_input_tokens"] = getattr(usage_metadata, "cache_creation_input_tokens", None)
            await asyncio.to_thread(
                record_llm_call,
                vendor=self._vendor,
                model=model,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                conversation_id=_current_conversation_id.get(),
                **extra,
            )
        except Exception:  # noqa: BLE001
            logger.warning("usage metering failed (turn continues)", exc_info=True)
        return None


def metered_runner(
    agent: BaseAgent,
    app_name: str,
    session_service: BaseSessionService,
    *,
    vendor: str = "gemini",
    key_source: str = "app",
    context_cache: ContextCacheConfig | None = None,
    extra_plugins: tuple[BasePlugin, ...] = (),
) -> Runner:
    """A Runner for ``agent`` with usage metering installed (the only way runners should be
    built for app traffic). Plugins go through an App: Runner's ``plugins`` argument is
    deprecated in ADK 2.x. ``vendor`` and ``key_source`` go on every row (GH #190).
    ``context_cache`` is the app's cache config: None, as the Gemini path has always run; the Claude route's
    marks its requests' reusable prefix (GH #190). ``extra_plugins`` follow the metering plugin: none on the Gemini
    path; the Claude web route's refusal watch (GH #190 slice 7)."""
    app = App(
        name=app_name,
        root_agent=agent,
        plugins=[UsageMeteringPlugin(vendor=vendor, key_source=key_source), *extra_plugins],
        context_cache_config=context_cache,
    )
    return Runner(app=app, session_service=session_service)
