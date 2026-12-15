"""Backend-selectable grounded-LLM provider for the enrichment scouts. The single AGENT_BACKEND knob
(shared with the recommendation mesh) picks Gemini grounding (default) or Claude WebSearch, so an
`AGENT_BACKEND=claude` run enriches off the Max subscription instead of the Gemini grounding
allowance (REC-024). Embeddings stay on Gemini (separate, higher quota)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Generic, Protocol, TypeVar, runtime_checkable

from google import genai
from google.genai import _interactions as genai_ix_errors
from google.genai import errors as genai_errors
from pydantic import BaseModel, ValidationError

from agentic_librarian.core.api_keys import gemini_api_key
from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.core.provider_errors import mentions_account_problem
from agentic_librarian.core.search_log import log_grounded_search, response_model_version, warn_if_rerouted
from agentic_librarian.core.tiers import grounding_model_name
from agentic_librarian.core.usage import record_llm_call
from agentic_librarian.llm_retry import call_with_retries, genai_http_options, without_sdk_retries

logger = logging.getLogger(__name__)

T = TypeVar("T")


@runtime_checkable
class GroundedLLM(Protocol):
    def generate(self, prompt: str, grounded: bool = True) -> str:
        """Return the model's text for `prompt`. When `grounded`, perform web-grounded generation."""
        ...

    def generate_json(
        self,
        prompt: str,
        schema: type[BaseModel],
        grounded: bool = True,
        caller: str = "grounded_llm.generate_json",
    ) -> StructuredAnswer:
        """Return the answer validated against `schema`, plus what the search tool did."""
        ...


class SchemaUnsupportedError(RuntimeError):
    """The provider rejected the response schema (HTTP 400): a config problem, not a transient one."""


@dataclass(frozen=True)
class StructuredAnswer(Generic[T]):
    """A schema-validated grounded answer plus what the search tool actually did.

    Attributes:
        data: The validated model, or None when the model returned nothing valid after the retry.
        searched: True when the record shows at least one web search. False only when the
            record proves none ran: the Interactions transport (it lists every search), or no
            search tool offered. None when the record cannot tell: the generateContent
            transport (Gemini 3+ leaves uncited searches out of ``groundingMetadata``, so an
            empty record does not mean no search, GH #193) and the Claude provider. Callers
            decide whether a memory-only answer is usable, and must treat None as unknown.
        search_queries: The searches run; None when unreported.
        source_uris: Distinct web sources the answer was grounded on; None when unreported.
        grounding_record: ``RECORD_ABSENT``, ``RECORD_EMPTY`` or ``RECORD_PRESENT``; None when
            unreported.
        raw_text: The model's last text, kept so a failed validation can be diagnosed.
    """

    data: T | None
    searched: bool | None
    search_queries: tuple[str, ...] | None
    source_uris: tuple[str, ...] | None
    grounding_record: str | None
    raw_text: str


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
        record_complete: True when the record lists every search the call ran (the
            Interactions transport), so an empty one proves no search ran. False for
            generateContent, whose record leaves uncited searches out on Gemini 3+. Ask
            ``record_proves_no_search`` rather than reading this directly.
    """

    text: str
    search_queries: tuple[str, ...] | None = None
    source_uris: tuple[str, ...] | None = None
    grounding_record: str | None = None
    record_complete: bool = False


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


TRANSPORT_INTERACTIONS = "interactions"
TRANSPORT_GENERATE_CONTENT = "generate_content"
_TRANSPORTS = (TRANSPORT_INTERACTIONS, TRANSPORT_GENERATE_CONTENT)


def record_proves_no_search(answer: GroundedAnswer) -> bool:
    """Whether ``answer``'s record proves that no web search ran.

    Only a complete record (the Interactions transport) can: generateContent's leaves uncited
    searches out on Gemini 3+, and the Claude provider reports nothing, so for them an empty
    record means "cannot tell". A positive tool count with no parsed query still counts as a
    search (the record is then ``RECORD_PRESENT``).
    """
    return answer.record_complete and not answer.search_queries and answer.grounding_record != RECORD_PRESENT


def grounded_transport() -> str:
    """The Gemini API the scouts' provider calls, from ``GROUNDED_TRANSPORT``.

    ``interactions`` (default) reports every search the model runs; ``generate_content`` is the
    rollback path for the rollout, because its ``groundingMetadata`` leaves uncited searches out
    on Gemini 3+ (GH #193). Read per call, so an operator can flip it on a running process.

    Raises:
        ValueError: The setting names neither transport; a typo must not silently pick one.
    """
    value = os.environ.get("GROUNDED_TRANSPORT", TRANSPORT_INTERACTIONS).strip().lower() or TRANSPORT_INTERACTIONS
    if value not in _TRANSPORTS:
        raise ValueError(f"Unknown GROUNDED_TRANSPORT={value!r} (expected one of {_TRANSPORTS}).")
    return value


@dataclass(frozen=True)
class _InteractionResult:
    """What the scouts need from one interaction, independent of the SDK's response types."""

    text: str
    searched: bool
    search_queries: tuple[str, ...]
    search_count: int
    source_uris: tuple[str, ...]
    model: str | None
    tokens: tuple[int, int] | None

    @property
    def grounding_record(self) -> str:
        # The steps and the usage count are the record itself, so "absent" (no record at all)
        # cannot happen here.
        return RECORD_PRESENT if self.searched else RECORD_EMPTY


_FINISHED = "completed"


def _read_interaction(interaction) -> _InteractionResult:
    """Normalise a google-genai ``Interaction`` (``client.interactions.create``).

    Searches come from the ``google_search_call`` steps (``arguments.queries``), which list every
    search, cited or not. The billed count is ``usage.grounding_tool_count`` for
    ``google_search``, falling back to the listed queries (at least one per search step) when
    the API leaves it out. ``searched`` is true when either a search step or a positive count
    says so: a step the SDK cannot parse becomes an ``UnknownStep``, and the count still
    stands. Sources are the ``url_citation`` annotations on the output text; under a response
    schema there are none. An interaction that did not finish (``requires_continuation`` with
    continuation off, ``incomplete``, ``failed``) has cut-off text, so it carries none: callers
    treat it as an empty answer. Its searches and tokens were still billed and are reported.
    """
    steps = getattr(interaction, "steps", None) or []
    queries: list[str] = []
    search_steps = 0
    texts: list[str] = []
    uris: list[str] = []
    for step in steps:
        step_type = getattr(step, "type", None)
        if step_type == "google_search_call":
            search_steps += 1
            args = getattr(step, "arguments", None)
            queries.extend(q for q in (getattr(args, "queries", None) or []) if isinstance(q, str) and q)
        elif step_type == "model_output":
            for content in getattr(step, "content", None) or []:
                if getattr(content, "type", None) != "text":
                    continue
                if isinstance(getattr(content, "text", None), str):
                    texts.append(content.text)
                for note in getattr(content, "annotations", None) or []:
                    url = getattr(note, "url", None)
                    if (
                        getattr(note, "type", None) == "url_citation"
                        and isinstance(url, str)
                        and url
                        and url not in uris
                    ):
                        uris.append(url)
    output_text = getattr(interaction, "output_text", None)
    text = output_text if isinstance(output_text, str) and output_text else "".join(texts)
    status = getattr(interaction, "status", None)
    if status is not None and status != _FINISHED:
        logger.warning("interaction ended with status %s; its text is not used", status)
        text = ""

    usage = getattr(interaction, "usage", None)
    search_count = max(len(queries), search_steps)
    tokens = None
    if usage is not None:
        for entry in getattr(usage, "grounding_tool_count", None) or []:
            if getattr(entry, "type", None) == "google_search" and getattr(entry, "count", None) is not None:
                search_count = int(entry.count)

        def count(name: str) -> int:
            return int(getattr(usage, name, 0) or 0)

        # Billed the way gemini_token_counts bills generateContent: search results read back are
        # input, thinking is output.
        tokens = (
            count("total_input_tokens") + count("total_tool_use_tokens"),
            count("total_output_tokens") + count("total_thought_tokens"),
        )
    model = getattr(interaction, "model", None)
    return _InteractionResult(
        text=text,
        searched=search_steps > 0 or search_count > 0,
        search_queries=tuple(queries),
        search_count=search_count,
        source_uris=tuple(uris),
        model=model if isinstance(model, str) and model else None,
        tokens=tokens,
    )


def _validated(schema: type[BaseModel], text: str, caller: str) -> BaseModel | None:
    """``text`` validated into ``schema``; None when it is empty or does not validate."""
    if not text:
        return None
    try:
        return schema.model_validate_json(json_payload(text))
    except ValidationError:
        logger.warning("%s: response did not validate against %s", caller, schema.__name__)
        return None


class GeminiGroundedLLM:
    """Grounded generation via Gemini's google_search tool, over the Interactions API by default
    (``GROUNDED_TRANSPORT``)."""

    def __init__(self, api_key: str | None = None, model_name: str | None = None):
        # Fail at construction on a typo, where it is loud, not inside every call (ScoutManager
        # swallows a scout's exceptions). The setting is still read per call.
        grounded_transport()
        self.api_key = api_key or gemini_api_key()
        self.model_name = model_name or grounding_model_name()
        # Both transports take their timeout (per try) from genai_http_options(). The retry
        # differs: generateContent uses the SDK's; Interactions uses call_with_retries with the
        # same RETRY_OPTIONS, the SDK's own being off (llm_retry explains why).
        self._client = genai.Client(api_key=self.api_key, http_options=genai_http_options())

    def _interactions(self):
        """``client.interactions``, sending each request once (``call_with_retries`` retries)."""
        return without_sdk_retries(self._client.interactions)

    def _interact(
        self, prompt: str, grounded: bool, caller: str, schema: type[BaseModel] | None = None
    ) -> _InteractionResult:
        """One metered (and, when grounded, logged) Interactions call."""
        # Continuation is off: scout answers are short, and an automatically continued answer is
        # billed per hop with no hop limit, yet merged into one usage row; a cut-off answer is
        # treated as empty instead (_read_interaction).
        kwargs: dict = {"model": self.model_name, "input": prompt, "store": False, "automatic_continuation": False}
        if grounded:
            kwargs["tools"] = [{"type": "google_search"}]
        if schema is not None:
            kwargs["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema.model_json_schema(),
            }
        interactions = self._interactions()
        result = _read_interaction(call_with_retries(lambda: interactions.create(**kwargs)))
        warn_if_rerouted(self.model_name, SimpleNamespace(model_version=result.model), caller)
        if result.tokens is not None:
            record_llm_call("gemini", self.model_name, *result.tokens)
        if grounded:
            try:
                log_grounded_search(
                    requested_model=self.model_name,
                    model_version=result.model,
                    search_queries=result.search_count,
                    grounding_record=result.grounding_record,
                    caller=caller,
                )
            except Exception:  # noqa: BLE001 - the call is paid for; its answer matters more
                logger.warning("could not log grounded_search for %s", caller, exc_info=True)
        return result

    def generate(self, prompt: str, grounded: bool = True) -> str:
        use_grounding = grounded and os.environ.get("USE_SEARCH_GROUNDING", "1") == "1"
        if grounded_transport() == TRANSPORT_INTERACTIONS:
            return self._interact(prompt, use_grounding, "grounded_llm.generate").text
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
        if grounded_transport() == TRANSPORT_INTERACTIONS:
            result = self._interact(prompt, True, "grounded_llm.generate_with_grounding")
            return GroundedAnswer(
                result.text, result.search_queries, result.source_uris, result.grounding_record, record_complete=True
            )
        response = self._client.models.generate_content(
            model=self.model_name,
            contents=prompt,
            config={"tools": [{"google_search": {}}]},
        )
        _record_gemini_usage(self.model_name, response, "grounded_llm.generate_with_grounding")
        _log_grounded_search(self.model_name, response, "grounded_llm.generate_with_grounding")
        queries, uris = _extract_grounding(response)
        return GroundedAnswer(_extract_text(response) or "", queries, uris, _grounding_record(response))

    def generate_json(
        self,
        prompt: str,
        schema: type[BaseModel],
        grounded: bool = True,
        caller: str = "grounded_llm.generate_json",
    ) -> StructuredAnswer:
        """Grounded generation with an enforced JSON schema, validated into `schema`.

        Unlike ``generate``, this ignores USE_SEARCH_GROUNDING: the caller asked for the tool.
        Retries once when the text is empty or fails validation (each call is metered).

        Raises:
            SchemaUnsupportedError: The API answered 400, i.e. rejected the schema or the
                schema-plus-search combination for this model. A 400 about the key, billing
                or quota is raised as the SDK's own error instead, so it reads as an outage
                (``style_vocab.outage``).
        """
        if grounded_transport() == TRANSPORT_INTERACTIONS:
            return self._interact_json(prompt, schema, grounded, caller)
        return self._generate_content_json(prompt, schema, grounded, caller)

    def _interact_json(self, prompt: str, schema: type[BaseModel], grounded: bool, caller: str) -> StructuredAnswer:
        def attempt() -> tuple[_InteractionResult, BaseModel | None]:
            try:
                result = self._interact(prompt, grounded, caller, schema=schema)
            except genai_ix_errors.BadRequestError as exc:
                if mentions_account_problem(exc):
                    raise
                raise SchemaUnsupportedError(
                    f"{self.model_name} rejected the response schema (grounded={grounded}): {exc}"
                ) from exc
            return result, _validated(schema, result.text, caller)

        result, data = attempt()
        if data is None:
            result, data = attempt()
        return StructuredAnswer(
            data, result.searched, result.search_queries, result.source_uris, result.grounding_record, result.text
        )

    def _generate_content_json(
        self, prompt: str, schema: type[BaseModel], grounded: bool, caller: str
    ) -> StructuredAnswer:
        config = {
            "response_mime_type": "application/json",
            "response_json_schema": schema.model_json_schema(),
            "tools": [{"google_search": {}}] if grounded else [],
        }
        data = None
        text = ""
        queries: tuple[str, ...] = ()
        uris: tuple[str, ...] = ()
        record = RECORD_ABSENT
        for _attempt in range(2):
            try:
                response = self._client.models.generate_content(model=self.model_name, contents=prompt, config=config)
            except genai_errors.ClientError as exc:
                if exc.code == 400 and not mentions_account_problem(exc):
                    raise SchemaUnsupportedError(
                        f"{self.model_name} rejected the response schema (grounded={grounded}): {exc}"
                    ) from exc
                raise
            _record_gemini_usage(self.model_name, response, caller)
            if grounded:
                _log_grounded_search(self.model_name, response, caller)
            queries, uris = _extract_grounding(response)
            record = _grounding_record(response)
            text = _extract_text(response) or ""
            if not text:
                continue
            try:
                data = schema.model_validate_json(json_payload(text))
            except ValidationError:
                logger.warning("%s: response did not validate against %s", caller, schema.__name__)
                continue
            break
        # This record can prove a search, never its absence (see StructuredAnswer.searched).
        searched = True if queries else (None if grounded else False)
        return StructuredAnswer(data, searched, queries, uris, record, text)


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

    def generate_json(
        self,
        prompt: str,
        schema: type[BaseModel],
        grounded: bool = True,
        caller: str = "grounded_llm.generate_json",
    ) -> StructuredAnswer:
        """Prompt-requested JSON validated into `schema`. The Agent SDK has no schema
        enforcement or search record, so ``searched`` is None; `caller` is unused (no
        grounded_search line exists for this backend)."""
        shape = json.dumps(schema.model_json_schema())
        text = self.generate(f"{prompt}\n\nReturn ONLY a JSON object matching this JSON Schema: {shape}", grounded)
        try:
            data = schema.model_validate_json(json_payload(text))
        except ValidationError:
            logger.warning("%s: response did not validate against %s", caller, schema.__name__)
            data = None
        return StructuredAnswer(data, None, None, None, None, text)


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
