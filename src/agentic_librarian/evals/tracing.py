"""MLflow tracing for eval runs, and the after-model callback that stamps model facts.

``configure_tracing`` must run before ``google.adk`` is imported, so this module imports
neither ADK nor MLflow at import time. The settings it applies were found by the tracing
spike (design spec, "Spike results"); every one of them fails silently when missing.

``record_model_facts`` runs inside every model call. Under ADK 2.14's default telemetry
schema (v2) there is no ``call_llm`` span: an ``after_model_callback`` runs with the
calling agent's ``invoke_agent`` span current, and the ``generate_content`` span of the
call has already ended. So the facts are APPENDED, one entry per model call, to sequence
attributes on that agent span; ``records.calls_from_trace`` pairs the i-th entry with the
agent's i-th model span.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import Any
from urllib.parse import urlparse

# opentelemetry is not a direct dependency: it comes locked through MLflow and ADK (uv.lock),
# and this module needs its global tracer provider, the one both of them use.
from opentelemetry import trace

from agentic_librarian.core.search_log import response_model_version

logger = logging.getLogger(__name__)

TRACING_ENV = {
    # MLflow attaches to the global OpenTelemetry provider, the one ADK's tracer reads.
    "MLFLOW_USE_DEFAULT_TRACER_PROVIDER": "false",
    # Without it ADK records no tool arguments, results or messages.
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "SPAN_ONLY",
    # evaluate()'s validation pre-run traces with a no-op provider; ADK's tracer would bind
    # to it for the life of the process (and the pre-run is a paid turn).
    "MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION": "true",
}

MODEL_VERSION_ATTRIBUTE = "shelfwright.model_version"
SEARCH_QUERIES_ATTRIBUTE = "shelfwright.search_queries"
INTERACTION_ID_ATTRIBUTE = "shelfwright.interaction_id"
# The interaction the request continued (Interactions API), as ADK's request processors left
# it; and the response's own total token count, to set against input plus output.
PREVIOUS_INTERACTION_ID_ATTRIBUTE = "shelfwright.previous_interaction_id"
TOTAL_TOKENS_ATTRIBUTE = "shelfwright.total_tokens"
# Input tokens a Claude call wrote to the prompt cache (GH #190): ADK keeps them on the usage, not on its span, and they
# bill above the input rate. 0 for a call that wrote none, Gemini's included.
CACHE_WRITE_ATTRIBUTE = "shelfwright.cache_write_input_tokens"
# How long the plugins' after-model work (the app's usage metering among them) held each call, in
# nanoseconds; -1 when the eval's plugin did not see the call (GH #347). ADK 2.17 runs every plugin's
# after-model callback, in order, before the agent's: ``after_model_clock``, placed first, notes the start
# here, and record_model_facts, the agent's first callback, appends the time since. The model span is no
# reference: ADK ends it only after the response has been handled, tools included.
AFTER_MODEL_WORK_ATTRIBUTE = "shelfwright.after_model_work_ns"
PENDING_AFTER_MODEL_ATTRIBUTE = "shelfwright.pending_after_model_ns"
AFTER_MODEL_CLOCK_PLUGIN = "shelfwright_eval_after_model_clock"
NO_AFTER_MODEL_WORK = -1
# Set by record_request_facts before a call, taken by record_model_facts after it: one call at
# a time per agent span, so a scalar suffices, and a call that fails in between is overwritten
# by the next request instead of shifting the appended lists.
PENDING_PREVIOUS_ATTRIBUTE = "shelfwright.pending_previous_interaction_id"
# OpenTelemetry sequences hold no None: these entries mean "the response did not say".
UNKNOWN_MODEL_VERSION = ""
NO_INTERACTION_ID = ""
NO_GROUNDING_RECORD = -1
NO_TOTAL_TOKENS = -1

_ADK_TRACING_MODULE = "google.adk.telemetry.tracing"

# (tracking_uri, experiment, experiment_id) once configured: one experiment per process.
_configured: tuple[str, str, str] | None = None


class TracingConfigError(RuntimeError):
    """Tracing cannot be set up as asked in this process."""


def configure_tracing(tracking_uri: str, experiment: str) -> str:
    """Point this process's traces at one MLflow experiment, with the settings ADK needs.

    Sets the three environment variables in ``TRACING_ENV``, the tracking URI and the
    experiment, sends traces there with ``mlflow.tracing.set_destination``, and turns
    MLflow's Gemini autolog off (``evaluate`` would otherwise turn it on and add duplicate
    model spans). Call it once, before ``google.adk`` is imported.

    What is detected: a second call naming another experiment or tracking URI; and ADK's
    module-level tracer (``google.adk.telemetry.tracing.tracer``) already bound to a
    provider, which happens when ADK emitted a span while some provider (such as evaluate's
    no-op pre-run) was installed. Any such binding is refused, because setting the tracking
    URI resets the global provider and MLflow installs a new one, which the bound tracer
    would never see. (When the URI is already the current one there is no reset, so this is
    conservative: a tracer bound to a provider MLflow would have joined is refused too.)
    What is NOT
    detected: ADK spans emitted before any provider existed (the tracer stays unbound and
    binds to MLflow's provider at its next span, so nothing is lost after this call); a
    ``google.adk.telemetry.tracing`` module with no ``tracer`` attribute (as after an ADK
    upgrade that renames it: the check then passes); the environment variables having been
    read by ADK or MLflow before this call with other values; and anything another library
    does to the global provider afterwards.

    The ADK check runs first, so a call it refuses changes nothing. It runs again once
    MLflow is set up (a tracer bound by then must be bound to MLflow's provider); a call
    refused there has already set the environment variables, the tracking URI, the active
    experiment (created if absent), the trace destination and the Gemini autolog flag.

    Args:
        tracking_uri: The MLflow tracking URI.
        experiment: The experiment name; created when absent.

    Returns:
        The experiment id.

    Raises:
        TracingConfigError: Already configured for another experiment or URI, or ADK's
            tracer is bound to another provider (its spans would never reach MLflow).
    """
    global _configured
    if _configured is not None:
        if _configured[:2] == (tracking_uri, experiment):
            return _configured[2]
        raise TracingConfigError(
            f"tracing is already set to experiment {_configured[1]!r} at {_where(_configured[0])}; one experiment"
            " per process"
        )
    _refuse_stale_adk_tracer(before_setup=True)
    os.environ.update(TRACING_ENV)

    import mlflow
    from mlflow.entities.trace_location import MlflowExperimentLocation

    mlflow.set_tracking_uri(tracking_uri)
    experiment_id = mlflow.set_experiment(experiment).experiment_id
    mlflow.tracing.set_destination(MlflowExperimentLocation(experiment_id))
    mlflow.gemini.autolog(disable=True)
    _refuse_stale_adk_tracer(before_setup=False)
    _configured = (tracking_uri, experiment, experiment_id)
    return experiment_id


def _where(tracking_uri: str) -> str:
    """A tracking URI as it may be printed: scheme and host only (the rest can carry credentials)."""
    parsed = urlparse(tracking_uri)
    return f"{parsed.scheme}://{parsed.hostname}" if parsed.hostname else f"a {parsed.scheme or 'local'} store"


def _refuse_stale_adk_tracer(*, before_setup: bool) -> None:
    """Raise when ADK's tracer is bound to a provider MLflow's traces will not come from.

    Before setup any bound tracer is stale (setup replaces the global provider); after it,
    only one bound to the current global provider is fine.
    """
    module = sys.modules.get(_ADK_TRACING_MODULE)
    if module is None:
        return
    tracer = getattr(module, "tracer", None)
    bound = tracer._real_tracer if isinstance(tracer, trace.ProxyTracer) else tracer
    if bound is None:
        return
    ours = None if before_setup else getattr(trace.get_tracer_provider(), "_active_span_processor", None)
    if ours is None or getattr(bound, "span_processor", None) is not ours:
        raise TracingConfigError(
            "ADK's tracer is already bound to another tracer provider, so its spans would never"
            " reach MLflow: call configure_tracing before ADK emits its first span"
        )


def _model_version(llm_response: Any) -> str:
    try:
        return response_model_version(llm_response) or UNKNOWN_MODEL_VERSION
    except Exception:  # noqa: BLE001 - a fact we cannot read is unknown, not a failed turn
        logger.debug("could not read the model version", exc_info=True)
        return UNKNOWN_MODEL_VERSION


def _search_queries(llm_response: Any) -> int:
    try:
        meta = getattr(llm_response, "grounding_metadata", None)
        if meta is None:
            return NO_GROUNDING_RECORD
        return len([q for q in (getattr(meta, "web_search_queries", None) or []) if isinstance(q, str) and q])
    except Exception:  # noqa: BLE001 - as above
        logger.debug("could not read the search queries", exc_info=True)
        return NO_GROUNDING_RECORD


def _interaction_id(llm_response: Any) -> str:
    try:
        value = getattr(llm_response, "interaction_id", None)
        return value if isinstance(value, str) and value else NO_INTERACTION_ID
    except Exception:  # noqa: BLE001 - as above
        logger.debug("could not read the interaction id", exc_info=True)
        return NO_INTERACTION_ID


def _cache_write_tokens(llm_response: Any) -> int:
    """The input tokens a call wrote to the prompt cache (ADK sets them on a Claude response's usage); 0 otherwise."""
    usage = getattr(llm_response, "usage_metadata", None)
    written = getattr(usage, "cache_creation_input_tokens", None)
    return written if isinstance(written, int) and written >= 0 else 0


def _total_tokens(llm_response: Any) -> int:
    try:
        value = getattr(getattr(llm_response, "usage_metadata", None), "total_token_count", None)
        return value if isinstance(value, int) and value >= 0 else NO_TOTAL_TOKENS
    except Exception:  # noqa: BLE001 - as above
        logger.debug("could not read the total token count", exc_info=True)
        return NO_TOTAL_TOKENS


def record_request_facts(callback_context: Any, llm_request: Any) -> None:
    """ADK ``before_model_callback``: note the interaction the request continues, if any.

    ADK 2.14.1 runs every request processor, the Interactions one that sets
    ``LlmRequest.previous_interaction_id`` included, before the before-model callbacks, and
    runs those on the same span as the after-model callbacks (``flows/llm_flows/base_llm_flow.py``
    ``_run_one_step_async``; ``core/_model_call.py`` ``call_llm_async``). So the value read here
    is the one the request is sent with. It is left on the span for ``record_model_facts``,
    which appends it beside the response's facts.

    Never raises and never returns a response, so the model is always called.

    Args:
        callback_context: ADK's callback context (unused).
        llm_request: The request about to be sent.
    """
    try:
        span = trace.get_current_span()
        if not span.is_recording():
            return None
        value = getattr(llm_request, "previous_interaction_id", None)
        span.set_attribute(PENDING_PREVIOUS_ATTRIBUTE, value if isinstance(value, str) and value else NO_INTERACTION_ID)
    except Exception:  # noqa: BLE001 - never fail the turn over a trace annotation
        logger.debug("could not record request facts", exc_info=True)
    return None


def record_model_facts(callback_context: Any, llm_response: Any) -> None:
    """ADK ``after_model_callback``: note which model answered, how many searches it ran, and
    the Interactions API interaction it belongs to.

    Appends one entry per model response to ``shelfwright.model_version`` (``""`` when the
    response names no version), ``shelfwright.search_queries`` (``-1`` when it carries
    no grounding record), ``shelfwright.interaction_id`` (``""`` when it has none),
    ``shelfwright.previous_interaction_id`` (what ``record_request_facts`` saw on the request;
    ``""`` when none, or when that callback is not attached) and ``shelfwright.total_tokens``
    (the response's ``usage_metadata.total_token_count``; ``-1`` when absent) and
    ``shelfwright.after_model_work_ns`` (how long the app's after-model plugins held the call, from
    ``after_model_clock``'s note to this callback's start; ``-1`` without that note) on the current
    span, which under ADK's default schema is the
    calling agent's ``invoke_agent`` span (see the module docstring). Partial (streamed)
    responses are skipped, so there is one entry per model call.

    The search count is the queries the grounding record shows. Gemini 3 and later leave
    searches that nothing in the answer cites out of that record, so it can undercount.

    Never raises: it runs inside every model call. A failure is logged at debug and the
    response is left unchanged.

    Args:
        callback_context: ADK's callback context (unused).
        llm_response: The model's response.
    """
    try:
        if getattr(llm_response, "partial", False) is True:
            return None
        began = time.time_ns()
        span = trace.get_current_span()
        if not span.is_recording():
            return None
        existing = getattr(span, "attributes", None) or {}
        versions = (*existing.get(MODEL_VERSION_ATTRIBUTE, ()), _model_version(llm_response))
        queries = (*existing.get(SEARCH_QUERIES_ATTRIBUTE, ()), _search_queries(llm_response))
        interaction_ids = (*existing.get(INTERACTION_ID_ATTRIBUTE, ()), _interaction_id(llm_response))
        pending = existing.get(PENDING_PREVIOUS_ATTRIBUTE)
        previous = (
            *existing.get(PREVIOUS_INTERACTION_ID_ATTRIBUTE, ()),
            pending if isinstance(pending, str) else NO_INTERACTION_ID,
        )
        totals = (*existing.get(TOTAL_TOKENS_ATTRIBUTE, ()), _total_tokens(llm_response))
        written = (*existing.get(CACHE_WRITE_ATTRIBUTE, ()), _cache_write_tokens(llm_response))
        clock = existing.get(PENDING_AFTER_MODEL_ATTRIBUTE)
        held = began - clock if isinstance(clock, int) and 0 < clock <= began else NO_AFTER_MODEL_WORK
        after_model = (*existing.get(AFTER_MODEL_WORK_ATTRIBUTE, ()), held)
        # All are set together at the end, so a failure above leaves the lists the same length.
        span.set_attribute(MODEL_VERSION_ATTRIBUTE, versions)
        span.set_attribute(SEARCH_QUERIES_ATTRIBUTE, queries)
        span.set_attribute(INTERACTION_ID_ATTRIBUTE, interaction_ids)
        span.set_attribute(PREVIOUS_INTERACTION_ID_ATTRIBUTE, previous)
        span.set_attribute(TOTAL_TOKENS_ATTRIBUTE, totals)
        span.set_attribute(CACHE_WRITE_ATTRIBUTE, written)
        span.set_attribute(AFTER_MODEL_WORK_ATTRIBUTE, after_model)
        span.set_attribute(PENDING_PREVIOUS_ATTRIBUTE, NO_INTERACTION_ID)
        span.set_attribute(PENDING_AFTER_MODEL_ATTRIBUTE, 0)
    except Exception:  # noqa: BLE001 - never fail the turn over a trace annotation
        logger.debug("could not record model facts", exc_info=True)
    return None


def after_model_clock() -> Any:
    """An ADK plugin that notes when the plugins' after-model work begins, for ``record_model_facts`` (GH #347).

    Put it FIRST in the runner's plugin list (``runner.attach_after_model_clock``): ADK runs plugins in
    order, then the agent's callbacks, all with one span current, so the time between this note and
    ``record_model_facts`` is the other plugins' work, the app's usage write among them. AgentTool's
    nested runs share the caller's plugin list, so they are timed too. Built on demand: this module
    must not import ADK at import time. Never returns a response and never raises.

    Returns:
        The plugin.
    """
    from google.adk.plugins.base_plugin import BasePlugin

    class AfterModelClock(BasePlugin):
        async def after_model_callback(self, *, callback_context: Any, llm_response: Any) -> None:
            try:
                span = trace.get_current_span()
                if span.is_recording():
                    span.set_attribute(PENDING_AFTER_MODEL_ATTRIBUTE, time.time_ns())
            except Exception:  # noqa: BLE001 - never fail the turn over a trace annotation
                logger.debug("could not note the after-model start", exc_info=True)
            return None

    return AfterModelClock(name=AFTER_MODEL_CLOCK_PLUGIN)
