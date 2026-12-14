"""Backend-selectable grounded-LLM provider for the enrichment scouts. The single AGENT_BACKEND knob
(shared with the recommendation mesh) picks Gemini grounding (default) or Claude WebSearch, so an
`AGENT_BACKEND=claude` run enriches off the Max subscription instead of the Gemini grounding
allowance (REC-024). Embeddings stay on Gemini (separate, higher quota)."""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from google import genai

from agentic_librarian.core.api_keys import gemini_api_key
from agentic_librarian.core.search_log import log_grounded_search, response_model_version, warn_if_rerouted
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.core.usage import record_llm_call
from agentic_librarian.llm_retry import genai_http_options

logger = logging.getLogger(__name__)


@runtime_checkable
class GroundedLLM(Protocol):
    def generate(self, prompt: str, grounded: bool = True) -> str:
        """Return the model's text for `prompt`. When `grounded`, perform web-grounded generation."""
        ...


@dataclass(frozen=True)
class GroundedAnswer:
    """A grounded answer plus what the search tool actually did.

    Attributes:
        text: The model's text.
        search_queries: Web searches the model ran. Empty means the tool was offered and
            NOT used, so the text came from the model's memory. None means the provider
            does not report it.
        source_uris: Distinct web sources the answer was grounded on; None when unreported.
        grounding_record: What the provider's record looked like: ``RECORD_ABSENT`` (no
            grounding metadata at all), ``RECORD_EMPTY`` (metadata but no search queries) or
            ``RECORD_PRESENT``; None when the provider cannot report. Both of the first two
            leave ``search_queries`` empty, but only "empty" says the tool reported no
            search: a JSON answer can cite real pages and come back with the record absent
            (ADR-080; observed on calls Google was already answering with 3.5 Flash-Lite,
            ADR-089).
    """

    text: str
    search_queries: tuple[str, ...] | None = None
    source_uris: tuple[str, ...] | None = None
    grounding_record: str | None = None


RECORD_ABSENT = "absent"
RECORD_EMPTY = "empty"
RECORD_PRESENT = "present"


def _grounding_metadata(response):
    try:
        return response.candidates[0].grounding_metadata
    except (AttributeError, IndexError, TypeError):
        return None


def _grounding_record(response) -> str:
    """``RECORD_ABSENT``, ``RECORD_EMPTY`` or ``RECORD_PRESENT`` for a Gemini response."""
    meta = _grounding_metadata(response)
    if meta is None:
        return RECORD_ABSENT
    queries = [q for q in (getattr(meta, "web_search_queries", None) or []) if isinstance(q, str) and q]
    return RECORD_PRESENT if queries else RECORD_EMPTY


def _extract_grounding(response) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Search queries and distinct source URIs from a Gemini response's grounding metadata
    (google-genai ``Candidate.grounding_metadata``: ``web_search_queries`` and
    ``grounding_chunks[].web.uri``). Both are empty when the search tool did not fire."""
    meta = _grounding_metadata(response)
    if meta is None:
        return (), ()
    queries = tuple(q for q in (getattr(meta, "web_search_queries", None) or []) if isinstance(q, str) and q)
    uris: list[str] = []
    for chunk in getattr(meta, "grounding_chunks", None) or []:
        uri = getattr(getattr(chunk, "web", None), "uri", None)
        if isinstance(uri, str) and uri and uri not in uris:
            uris.append(uri)
    return queries, tuple(uris)


def _extract_text(response) -> str | None:
    """Return response text, falling back to concatenated candidate parts. Grounded/multi-part
    responses can leave ``response.text`` empty even though the answer is in the candidate parts."""
    if getattr(response, "text", None):
        return response.text
    try:
        parts = response.candidates[0].content.parts or []
    except (AttributeError, IndexError, TypeError):
        return None
    texts = [p.text for p in parts if getattr(p, "text", None)]
    return "".join(texts) if texts else None


def gemini_token_counts(usage_metadata) -> tuple[int, int]:
    """``(input, output)`` tokens of one Gemini response, the way they are billed.

    Output includes the thinking tokens: 2.5 and later models think by default, and thinking
    is billed at the output rate, but ``candidates_token_count`` leaves it out (the 2026-12
    style pilot counted 32k output tokens that way). Input includes the search results a
    grounded call reads back (``tool_use_prompt_token_count``).
    """

    def count(name: str) -> int:
        return int(getattr(usage_metadata, name, 0) or 0)

    return (
        count("prompt_token_count") + count("tool_use_prompt_token_count"),
        count("candidates_token_count") + count("thoughts_token_count"),
    )


def _record_gemini_usage(model_name: str, response, caller: str = "gemini") -> None:
    """Meter at the RESPONSE object (#100): the SDK's HTTP-level 429/5xx retry must not
    double-count; scout-level retries are genuinely separate billable calls and each
    records via its own response. record_llm_call never raises (warns + drops when no
    user is in context, e.g. pre-#100 queued tasks).

    The row keeps the REQUESTED ``model_name`` even when another model answered: the grounded
    budgets count rows by the configured names (core/budgets), so recording the answering
    model would let rerouted calls escape them. A reroute is reported by the
    ``gemini_model_rerouted`` log line instead (GH #193, ADR-089)."""
    warn_if_rerouted(model_name, response, caller)
    um = getattr(response, "usage_metadata", None)
    if um is None:
        return
    input_tokens, output_tokens = gemini_token_counts(um)
    record_llm_call("gemini", model_name, input_tokens, output_tokens)


def _log_grounded_search(model_name: str, response, caller: str) -> None:
    """The ``grounded_search`` line (core/search_log) for one grounded Gemini response. Never
    raises: the call is already paid for, and its answer matters more than the line."""
    try:
        queries, _uris = _extract_grounding(response)
        log_grounded_search(
            requested_model=model_name,
            model_version=response_model_version(response),
            search_queries=len(queries),
            grounding_record=_grounding_record(response),
            caller=caller,
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not log grounded_search for %s", caller, exc_info=True)


class GeminiGroundedLLM:
    """Grounded generation via Gemini's google_search tool — the prior scout behavior, relocated."""

    def __init__(self, api_key: str | None = None, model_name: str | None = None):
        self.api_key = api_key or gemini_api_key()
        self.model_name = model_name or grounding_model_name()
        self._client = genai.Client(api_key=self.api_key, http_options=genai_http_options())

    def generate(self, prompt: str, grounded: bool = True) -> str:
        use_grounding = grounded and os.environ.get("USE_SEARCH_GROUNDING", "1") == "1"
        response = self._client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config={"tools": [{"google_search": {}}] if use_grounding else []},
        )
        _record_gemini_usage(self.model_name, response, "grounded_llm.generate")
        if use_grounding:
            _log_grounded_search(self.model_name, response, "grounded_llm.generate")
        return _extract_text(response) or ""

    def generate_with_grounding(self, prompt: str) -> GroundedAnswer:
        """Grounded generation that also reports whether the search tool fired.

        Offering the tool does not make the model use it: a prompt it believes it can answer
        from memory gets no search at all (found in the 2026-12 style trial). Callers that
        NEED fresh web evidence must check ``search_queries``. Unlike ``generate``, this
        ignores USE_SEARCH_GROUNDING: a caller asking for grounding evidence gets the tool.
        """
        response = self._client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config={"tools": [{"google_search": {}}]},
        )
        _record_gemini_usage(self.model_name, response, "grounded_llm.generate_with_grounding")
        _log_grounded_search(self.model_name, response, "grounded_llm.generate_with_grounding")
        queries, uris = _extract_grounding(response)
        return GroundedAnswer(_extract_text(response) or "", queries, uris, _grounding_record(response))


class ClaudeGroundedLLM:
    """Grounded generation via the Claude Agent SDK (WebSearch tool), Max-subscription quota."""

    _SYSTEM = (
        "You are a book-metadata extraction assistant. Use web search to verify facts; never invent "
        "details. Return ONLY the raw JSON object the user's instructions specify — no prose, no code fences."
    )

    def __init__(self, model: str | None = None):
        self.model = model or os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-6")

    def generate(self, prompt: str, grounded: bool = True) -> str:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            # No running loop (the normal synchronous scout path) — drive the coroutine directly.
            return asyncio.run(self._agenerate(prompt, grounded))
        # Called from within a running event loop (async test runner / framework): asyncio.run can't
        # run inside one, so offload to a worker thread that gets its own loop.
        # Known limit, do not fix (#100): ThreadPoolExecutor does not propagate ContextVars, so
        # usage metering warns+drops on this fallback path — it only runs under async test
        # runners, never in the scout worker (which always drives the no-running-loop branch).
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(lambda: asyncio.run(self._agenerate(prompt, grounded))).result()

    async def _agenerate(self, prompt: str, grounded: bool) -> str:
        from claude_agent_sdk import ClaudeAgentOptions, query

        options = ClaudeAgentOptions(
            system_prompt=self._SYSTEM,
            model=self.model,
            allowed_tools=["WebSearch"] if grounded else [],
        )
        text = ""
        async for message in query(prompt=prompt, options=options):
            result_val = getattr(message, "result", None)
            if result_val and isinstance(result_val, str):
                text = result_val
            usage = getattr(message, "usage", None)
            # isinstance guard matches agents/backends/claude.py: a non-dict usage on a
            # non-Result message must not crash the scout path.
            if isinstance(usage, dict):
                record_llm_call(
                    "anthropic",
                    self.model,
                    int(usage.get("input_tokens", 0) or 0),
                    int(usage.get("output_tokens", 0) or 0),
                )
        return text


def get_grounded_llm(api_key: str | None = None, model_name: str | None = None) -> GroundedLLM:
    """Pick the grounding-LLM provider from AGENT_BACKEND (default/'adk' -> Gemini; 'claude' -> Claude).
    `model_name` applies only to the Gemini provider; the Claude provider uses CLAUDE_MODEL."""
    choice = os.environ.get("AGENT_BACKEND", "adk").strip().lower()
    if choice == "claude":
        return ClaudeGroundedLLM()
    if choice not in ("adk", ""):
        # Fail loudly on a typo rather than silently defaulting to Gemini (matches agents.get_backend).
        raise ValueError(f"Unknown AGENT_BACKEND={choice!r} (expected 'adk' or 'claude').")
    return GeminiGroundedLLM(api_key, model_name)


def generate_with_grounding(llm: GroundedLLM, prompt: str) -> GroundedAnswer:
    """Grounded answer with search evidence when the provider reports it.

    A provider without ``generate_with_grounding`` (the Claude backend today) still answers,
    but ``search_queries`` and ``source_uris`` are None: unknown, not "did not search".
    """
    method = getattr(llm, "generate_with_grounding", None)
    if callable(method):
        return method(prompt)
    return GroundedAnswer(llm.generate(prompt, grounded=True))
