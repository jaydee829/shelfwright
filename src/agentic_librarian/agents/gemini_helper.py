"""A helper's one call on Gemini (`agents/helpers.py`, ADR-122): generateContent with the answer's JSON
schema enforced, and no tools but Google's own search when the request asks for it.

Search and an enforced schema go together on Gemini 3 and later (structured output with built-in tools; the
scouts have used the pair since ADR-093). generateContent reports only the searches that the answer cites, so the
logged count is a lower bound, as it is for the chat's Explorer (`core/search_log.py`).

Not ADK's agent tool: that runs an agent in a session of its own, raises when the answer is outside the format
(GH #279), and ties the helper to one framework. Metering is therefore done here, on the response, and not by
the plugin of `agents/metering.py`, which sees only what ADK runs. The two cannot count one call twice.

The row carries the answering model's name, as the chat's other rows do (ADR-089). `gemini-3.5-flash-lite` is
also the grounding model, whose rows the daily grounded budgets count (`core/budgets.py`), so a helper on it
uses one of a reader's 300 a day although it searches nothing. The Librarian's own calls already do.

With `read_url` the only tool is Google's URL context (`types.UrlContext`), the address in the text, where it
looks for it. The answer is kept only when the candidate's `url_context_metadata` lists that address alone, every
entry `URL_RETRIEVAL_STATUS_SUCCESS` (rule 7 of `helpers`); the detail of an `unreadable` answer is the status in a
word (`unreadable:paywall`), `not_read` when there is no record, `other_url` when it read anything else. The page is
billed as input (`tool_use_prompt_token_count`, counted by `gemini_token_counts`). Google, not this server, fetches
it, and refuses private addresses itself (GH #56, ADR-137).

The SDK's retry is not used (google-genai 2.34.0, `_api_client.retry_args`): it sends a request that timed out
again, and each try has the whole limit anew, so a hung call took twice as long. Its limit is httpx's, one for each
read. The limit on the whole call is kept by `helpers.ask`.
"""

from __future__ import annotations

import logging
import threading
import time
from functools import lru_cache
from typing import Any

from google import genai
from google.genai import types

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, T, read_answer, same_address
from agentic_librarian.core import turn_context
from agentic_librarian.core.api_keys import GEMINI_KEY_ENV, gemini_api_key
from agentic_librarian.core.provider_errors import status_code_of
from agentic_librarian.core.search_log import response_model_version, warn_if_rerouted
from agentic_librarian.core.usage import record_llm_call
from agentic_librarian.llm_retry import is_retryable
from agentic_librarian.scouts.grounded_llm import _log_grounded_search, gemini_token_counts

logger = logging.getLogger(__name__)

# One more try, soon: a reader is waiting, and the caller has something to fall back on. (The scouts try five
# times over half a minute, `llm_retry`.)
_PAUSE_SECONDS = 0.5
# With less than this left after the pause no answer would come in time, and it is paid for all the same.
_WORTH_TRYING_SECONDS = 3.0

# The SDK also sends its limit to Google (`X-Server-Timeout`), which may refuse a request that gives it less than
# ten seconds. Its documentation does not say so, and nobody has tried it here: this is caution. A shorter limit is
# kept all the same, by `helpers.ask`, which stops waiting.
_SHORTEST_LIMIT_SENT = 10.0

_MAKING_THE_CLIENT = threading.Lock()


@lru_cache(maxsize=1)
def _shared_client() -> genai.Client:
    key = gemini_api_key()
    if not key:
        raise ValueError(f"{GEMINI_KEY_ENV} is not set")
    return genai.Client(api_key=key)


def _client() -> genai.Client:
    """One client a process, so that a turn does not open a new connection for each helper. `lru_cache` alone lets
    simultaneous first calls make one each."""
    with _MAKING_THE_CLIENT:
        return _shared_client()


def _config(request: HelperRequest[Any]) -> types.GenerateContentConfig:
    # No thinking level unless the request names one: the model's own default is what the trial of 2026-12-28 chose,
    # and only a comparison's setting asks for another (ADR-153). The key is then absent, not null, so the request is
    # the one sent before the setting existed. No temperature either.
    thinking: dict[str, types.ThinkingConfig] = {}
    if request.thinking_level is not None:
        level = types.ThinkingLevel[request.thinking_level.upper()]
        thinking["thinking_config"] = types.ThinkingConfig(thinking_level=level)
    return types.GenerateContentConfig(
        system_instruction=request.instructions,
        response_mime_type="application/json",
        response_json_schema=request.answer.model_json_schema(),
        max_output_tokens=request.max_output_tokens,
        tools=_tools(request),
        http_options=types.HttpOptions(timeout=int(max(request.timeout_seconds, _SHORTEST_LIMIT_SENT) * 1000)),
        **thinking,
    )


def _tools(request: HelperRequest[Any]) -> list[types.Tool] | None:
    if request.read_url is not None:
        return [types.Tool(url_context=types.UrlContext())]
    if request.web_search:
        return [types.Tool(google_search=types.GoogleSearch())]
    return None


def run(request: HelperRequest[T]) -> HelperAnswer[T]:
    """Send one request to Gemini (a `helpers.Run`)."""
    try:
        response = _send(request)
    except Exception as error:  # noqa: BLE001 - rule 4 of `helpers`: a problem, not an exception
        # Never the message: Google's can quote the request, and an error about a key the key.
        status = status_code_of(error)
        return HelperAnswer(problem="failed", detail=" ".join(filter(None, (type(error).__name__, _text(status)))))
    _meter(request, response)
    if request.web_search:
        _log_grounded_search(request.model, response, f"helper.{request.helper.lower()}")
    if request.read_url is not None:
        status = page_status(request.read_url, response)
        if status != "success":
            return HelperAnswer(problem="unreadable", detail=f"unreadable:{status}")
    return _read(request, response)


_STATUS_PREFIX = "URL_RETRIEVAL_STATUS_"


def page_status(url: str, response: types.GenerateContentResponse) -> str:
    """What Google says of reading ``url``: ``success`` only when it read that address and nothing else."""
    candidate = (response.candidates or [None])[0]
    record = candidate.url_context_metadata if candidate is not None else None
    entries = (record.url_metadata if record is not None else None) or []
    if not entries:
        return "not_read"
    if not all(same_address(entry.retrieved_url, url) for entry in entries):
        return "other_url"
    for entry in entries:
        status = _text(entry.url_retrieval_status)
        if status != types.UrlRetrievalStatus.URL_RETRIEVAL_STATUS_SUCCESS.value:
            return status.removeprefix(_STATUS_PREFIX).lower() or "unspecified"
    return "success"


def _send(request: HelperRequest[Any]) -> types.GenerateContentResponse:
    """The response, after one more try if the first failed in a way that may pass and there is time left."""
    over = time.monotonic() + request.timeout_seconds
    client = _client()  # held in a name: a client nobody holds closes its connections, also under a running call
    try:
        return client.models.generate_content(model=request.model, contents=request.text, config=_config(request))
    except Exception as error:
        left = over - time.monotonic() - _PAUSE_SECONDS
        if not is_retryable(error) or left < _WORTH_TRYING_SECONDS or turn_context.is_turn_over():
            raise
    time.sleep(_PAUSE_SECONDS)
    return client.models.generate_content(model=request.model, contents=request.text, config=_config(request))


def _read(request: HelperRequest[T], response: types.GenerateContentResponse) -> HelperAnswer[T]:
    candidate = (response.candidates or [None])[0]
    if candidate is None:
        feedback = response.prompt_feedback
        blocked = _text(feedback.block_reason) if feedback else ""
        return HelperAnswer(problem="refused", detail=blocked or "no answer")
    reason = _text(candidate.finish_reason)
    if reason == types.FinishReason.MAX_TOKENS.value:
        return HelperAnswer(problem="cut_off", detail=reason)
    if reason not in ("", types.FinishReason.STOP.value):
        return HelperAnswer(problem="refused", detail=reason)
    parts = (candidate.content.parts if candidate.content else None) or []
    return read_answer("".join(part.text for part in parts if part.text and not part.thought), request)


def _meter(request: HelperRequest[Any], response: types.GenerateContentResponse) -> None:
    """One usage row for the call, whatever its answer is worth. Never raises: the answer is paid for."""
    try:
        warn_if_rerouted(request.model, response, f"helper.{request.helper.lower()}")
        if response.usage_metadata is None:
            return
        input_tokens, output_tokens = gemini_token_counts(response.usage_metadata)
        conversation_id, _turn_id = turn_context.get_turn()
        record_llm_call(
            vendor="gemini",
            model=response_model_version(response) or request.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            conversation_id=conversation_id,
        )
    except Exception as error:  # noqa: BLE001
        logger.warning("usage metering failed for a helper (%s); the turn continues", type(error).__name__)


def _text(value: object) -> str:
    """An enum's value, a status or nothing, as text."""
    return "" if value is None else str(getattr(value, "value", value))
