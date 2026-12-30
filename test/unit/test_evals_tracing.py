"""MLflow tracing setup for eval runs, and the after-model callback that stamps model facts.

The settings fail silently when missing (a run then records traces with no ADK spans, or
no tool arguments), so each one is asserted here. The tracking store is a throwaway
sqlite file; no server is contacted.
"""

from __future__ import annotations

import copy
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import mlflow
import pytest
from mlflow.tracing.provider import _MLFLOW_TRACE_USER_DESTINATION
from mlflow.tracking._tracking_service import utils as tracking_utils
from mlflow.utils.autologging_utils import AUTOLOGGING_INTEGRATIONS, autologging_is_disabled
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NoOpTracer, ProxyTracer

from agentic_librarian.evals import tracing
from agentic_librarian.evals.records import ModelCall, calls_from_trace
from agentic_librarian.evals.tracing import (
    INTERACTION_ID_ATTRIBUTE,
    MODEL_VERSION_ATTRIBUTE,
    SEARCH_QUERIES_ATTRIBUTE,
    TracingConfigError,
    configure_tracing,
    record_model_facts,
)

REQUIRED_ENV = {
    "MLFLOW_USE_DEFAULT_TRACER_PROVIDER": "false",
    "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": "SPAN_ONLY",
    "MLFLOW_GENAI_EVAL_SKIP_TRACE_VALIDATION": "true",
}
ADK_TRACING_MODULE = "google.adk.telemetry.tracing"


@pytest.fixture(scope="module")
def tracking_uri(tmp_path_factory: pytest.TempPathFactory) -> str:
    # One store for the module: creating its tables takes seconds. Tests use distinct
    # experiment names instead.
    return f"sqlite:///{(tmp_path_factory.mktemp('mlflow') / 'mlflow.db').as_posix()}"


TOUCHED_ENV = (*REQUIRED_ENV, "MLFLOW_TRACKING_URI", "MLFLOW_EXPERIMENT_ID")


def _globals() -> dict[str, Any]:
    """Every process-wide value configure_tracing may change, as far as MLflow exposes it."""
    return {
        "env": {name: os.environ.get(name) for name in TOUCHED_ENV},
        "tracking_uri": tracking_utils._tracking_uri,
        "experiment": mlflow.tracking.fluent._active_experiment_id,
        "destination": _MLFLOW_TRACE_USER_DESTINATION.get(),
        "gemini_autolog": copy.deepcopy(AUTOLOGGING_INTEGRATIONS.get("gemini")),
        "configured": tracing._configured,
        "otel_provider": trace._TRACER_PROVIDER,
    }


@contextmanager
def _tracing_globals_restored() -> Iterator[None]:
    """Undo everything configure_tracing did, whether or not a value existed before."""
    saved_env = dict(os.environ)
    saved = _globals()
    tracing._configured = None
    try:
        yield
    finally:
        # Reset while the env var still says global-provider mode, so the reset clears the
        # global OpenTelemetry provider MLflow installed (and the trace destination).
        mlflow.tracing.reset()
        os.environ.clear()
        os.environ.update(saved_env)
        tracking_utils._tracking_uri = saved["tracking_uri"]
        mlflow.tracking.fluent._active_experiment_id = saved["experiment"]
        if saved["destination"] is not None:
            _MLFLOW_TRACE_USER_DESTINATION.set(saved["destination"])
        if saved["gemini_autolog"] is None:
            AUTOLOGGING_INTEGRATIONS.pop("gemini", None)
        else:
            AUTOLOGGING_INTEGRATIONS["gemini"] = saved["gemini_autolog"]
        tracing._configured = saved["configured"]
        trace._TRACER_PROVIDER = saved["otel_provider"]


@pytest.fixture()
def clean_tracing(tracking_uri: str) -> Iterator[str]:
    """The tracking URI, with every global the setup touches restored afterwards."""
    with _tracing_globals_restored():
        yield tracking_uri


def test_restoring_undoes_every_global_configure_tracing_sets(tracking_uri: str) -> None:
    # Ordering made explicit: configure inside the restore, then probe after it, in one test.
    before = _globals()
    for name in REQUIRED_ENV:
        assert os.environ.get(name) != REQUIRED_ENV[name], f"{name} already set before the probe"

    with _tracing_globals_restored():
        configure_tracing(tracking_uri, "eval-restore-probe")
        assert _globals() != before

    assert _globals() == before


def test_configure_tracing_sets_the_required_settings(clean_tracing: str) -> None:
    experiment_id = configure_tracing(clean_tracing, "eval-settings")

    for name, value in REQUIRED_ENV.items():
        assert os.environ[name] == value, name
    assert mlflow.get_tracking_uri() == clean_tracing
    assert mlflow.get_experiment_by_name("eval-settings").experiment_id == experiment_id
    destination = _MLFLOW_TRACE_USER_DESTINATION.get()
    assert destination.experiment_id == experiment_id
    assert autologging_is_disabled("gemini")
    # Global-provider mode: MLflow's processors sit on the process-wide provider, the one
    # ADK's tracer reads.
    assert isinstance(trace.get_tracer_provider(), TracerProvider)


def test_second_experiment_is_refused(clean_tracing: str) -> None:
    first = configure_tracing(clean_tracing, "eval-first")

    assert configure_tracing(clean_tracing, "eval-first") == first
    with pytest.raises(TracingConfigError, match="eval-first"):
        configure_tracing(clean_tracing, "eval-second")
    assert _MLFLOW_TRACE_USER_DESTINATION.get().experiment_id == first
    assert mlflow.get_experiment_by_name("eval-second") is None


def _adk_tracing_module(tracer: Any) -> ModuleType:
    module = ModuleType(ADK_TRACING_MODULE)
    module.tracer = tracer  # type: ignore[attr-defined]
    return module


def test_adk_tracer_bound_to_another_provider_is_refused(clean_tracing: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # What the validation pre-run of mlflow.genai.evaluate leaves behind: ADK's module-level
    # proxy tracer resolved against a no-op provider, for the life of the process.
    stale = ProxyTracer("google.adk")
    stale._real_tracer = NoOpTracer()
    monkeypatch.setitem(sys.modules, ADK_TRACING_MODULE, _adk_tracing_module(stale))
    before = _globals()

    with pytest.raises(TracingConfigError, match="ADK"):
        configure_tracing(clean_tracing, "eval-stale")

    # Refused before anything was set: no settings, no destination, no experiment.
    assert _globals() == before
    assert mlflow.MlflowClient(clean_tracing).get_experiment_by_name("eval-stale") is None


def test_adk_tracer_bound_to_any_provider_before_setup_is_refused(
    clean_tracing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Even a real SDK provider installed earlier: mlflow.set_tracking_uri resets the global
    # provider and set_destination installs a new one, so a tracer bound to the old one
    # would never reach MLflow.
    existing = TracerProvider()
    trace._TRACER_PROVIDER = existing
    bound = ProxyTracer("google.adk")
    assert bound._tracer.span_processor is existing._active_span_processor
    monkeypatch.setitem(sys.modules, ADK_TRACING_MODULE, _adk_tracing_module(bound))
    before = _globals()

    with pytest.raises(TracingConfigError, match="ADK"):
        configure_tracing(clean_tracing, "eval-existing-provider")

    assert _globals() == before


def test_adk_module_without_a_tracer_is_accepted(clean_tracing: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, ADK_TRACING_MODULE, ModuleType(ADK_TRACING_MODULE))

    assert configure_tracing(clean_tracing, "eval-no-tracer")


def test_adk_tracer_not_yet_bound_or_bound_to_mlflow_is_accepted(
    clean_tracing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    unbound = ProxyTracer("google.adk")
    monkeypatch.setitem(sys.modules, ADK_TRACING_MODULE, _adk_tracing_module(unbound))

    experiment_id = configure_tracing(clean_tracing, "eval-fresh")

    # Bound after setup, as ADK's first span would bind it: a repeat call stays a no-op.
    assert unbound._tracer.span_processor is trace.get_tracer_provider()._active_span_processor
    assert configure_tracing(clean_tracing, "eval-fresh") == experiment_id


# --- record_model_facts ---------------------------------------------------------------------


def _response(
    version: str | None, queries: list[str] | None, *, partial: bool = False, interaction_id: str | None = None
) -> SimpleNamespace:
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries)
    return SimpleNamespace(
        model_version=version, grounding_metadata=meta, partial=partial, interaction_id=interaction_id
    )


class _Exploding:
    partial = False

    @property
    def model_version(self) -> str:
        raise RuntimeError("no version for you")

    @property
    def grounding_metadata(self) -> Any:
        raise RuntimeError("no metadata either")


def _record_on_one_span(*responses: Any) -> dict[str, Any]:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("test").start_as_current_span("invoke_agent Explorer"):
        for response in responses:
            assert record_model_facts(None, response) is None
    (span,) = exporter.get_finished_spans()
    return dict(span.attributes or {})


def test_model_facts_append_one_entry_per_model_call_on_the_agent_span() -> None:
    # ADK 2.14 (schema v2) runs after_model_callback with the agent's invoke_agent span
    # current, not the generate_content span: one entry per call keeps calls apart.
    attributes = _record_on_one_span(
        _response("gemini-3.5-flash-lite-001", ["slow burn mystery 2026", "new cozy mysteries"]),
        _response("gemini-3.5-flash-lite-001", ["x"], partial=True),
        _response(None, None),
        _response("gemini-3.5-flash-lite-002", []),
    )

    assert attributes[MODEL_VERSION_ATTRIBUTE] == ("gemini-3.5-flash-lite-001", "", "gemini-3.5-flash-lite-002")
    # -1: the response carried no grounding record at all (not searched, or not reported).
    assert attributes[SEARCH_QUERIES_ATTRIBUTE] == (2, -1, 0)


def test_record_model_facts_appends_interaction_id() -> None:
    attributes = _record_on_one_span(
        _response("gemini-x", ["q"], interaction_id="ix-9"),
        _response("gemini-x", None),
        _response("gemini-x", None, partial=True, interaction_id="ix-partial"),
        # A response object with no such field at all (not an Interactions response).
        SimpleNamespace(model_version="gemini-x", grounding_metadata=None, partial=False),
    )

    # "" for "none": sequence attributes hold no None. One entry per call, aligned with the others.
    assert attributes[INTERACTION_ID_ATTRIBUTE] == ("ix-9", "", "")
    assert len(attributes[INTERACTION_ID_ATTRIBUTE]) == len(attributes[MODEL_VERSION_ATTRIBUTE]) == 3
    assert len(attributes[SEARCH_QUERIES_ATTRIBUTE]) == 3


def test_model_facts_never_raise() -> None:
    attributes = _record_on_one_span(_Exploding(), _response("gemini-x", ["q"]))

    # The failed read still takes its slot, so later calls stay aligned with their spans.
    assert attributes[MODEL_VERSION_ATTRIBUTE] == ("", "gemini-x")
    assert attributes[SEARCH_QUERIES_ATTRIBUTE] == (-1, 1)


def test_model_facts_without_a_recording_span_do_nothing() -> None:
    assert record_model_facts(None, _response("gemini-x", ["q"])) is None


def test_model_facts_reach_the_records_through_mlflow(clean_tracing: str, tmp_path: Path) -> None:
    # The span shape ADK 2.14 emits, built with plain OpenTelemetry on the provider
    # configure_tracing installed; the trace is then read back from the store. The
    # experiment exists first so its trace artifacts land in tmp_path, not ./mlruns.
    mlflow.MlflowClient(clean_tracing).create_experiment("eval-round-trip", artifact_location=tmp_path.as_uri())
    configure_tracing(clean_tracing, "eval-round-trip")
    tracer = trace.get_tracer("test.adk")
    # Real model calls start seconds apart; back-to-back spans here could share a start time
    # on a coarse clock (Windows), so each gets its own.
    started = time.time_ns() - 10_000_000_000
    calls = (("gemini-a", ["q1", "q2"], 10), ("gemini-b", None, 20))
    with mlflow.start_span(name="turn") as turn, tracer.start_as_current_span("invoke_agent Explorer") as agent:
        agent.set_attribute("gen_ai.agent.name", "Explorer")
        for index, (version, queries, tokens) in enumerate(calls):
            start = started + index * 1_000_000_000
            with tracer.start_as_current_span("generate_content gemini", start_time=start) as model:
                model.set_attributes(
                    {
                        "gen_ai.operation.name": "generate_content",
                        "gen_ai.agent.name": "Explorer",
                        "gen_ai.request.model": "gemini",
                        "gen_ai.usage.input_tokens": tokens,
                        "gen_ai.usage.output_tokens": 1,
                    }
                )
            # ADK calls the callback after the model span, with the agent span current.
            record_model_facts(None, _response(version, queries))
    mlflow.flush_trace_async_logging()

    ((tools, models),) = calls_from_trace(mlflow.get_trace(turn.trace_id))

    assert tools == []
    untimed = [replace(m, started_ns=None, ended_ns=None, after_model_work_ns=None) for m in models]
    assert untimed == [
        ModelCall("Explorer", "gemini", "gemini-a", 10, 1, 2),
        ModelCall("Explorer", "gemini", "gemini-b", 20, 1, None),
    ]
    # GH #347: span times reach the records; without the eval's plugin the after-model work is unknown.
    assert all(m.started_ns < m.ended_ns for m in models)
    assert {m.after_model_work_ns for m in models} == {None}


def test_a_second_experiment_is_refused_without_printing_the_tracking_uris_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tracing, "_configured", ("https://user:hunter2@mlflow.example.invalid/path?token=t0k", "a", "1")
    )
    with pytest.raises(tracing.TracingConfigError) as raised:
        tracing.configure_tracing("sqlite:///other.db", "b")
    message = str(raised.value)
    assert "https://mlflow.example.invalid" in message
    assert "hunter2" not in message and "user" not in message and "t0k" not in message and "/path" not in message


# --- the request's previous interaction id and the response's total (Task 11 fix round 1) -------


def _usage_response(interaction_id: str | None, total: int | None) -> SimpleNamespace:
    response = _response("gemini-x", None, interaction_id=interaction_id)
    response.usage_metadata = SimpleNamespace(total_token_count=total)
    return response


def test_each_calls_request_previous_id_and_total_are_appended_beside_its_response_facts() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("test").start_as_current_span("invoke_agent Librarian"):
        assert tracing.record_request_facts(None, SimpleNamespace(previous_interaction_id="ix-0")) is None
        record_model_facts(None, _usage_response("ix-1", 130))
        # A call whose model raised: its request was noted, no response came back.
        tracing.record_request_facts(None, SimpleNamespace(previous_interaction_id="ix-lost"))
        tracing.record_request_facts(None, SimpleNamespace(previous_interaction_id=None))
        record_model_facts(None, _usage_response("ix-2", None))
        # No request callback ran before this one (as when it is not attached).
        record_model_facts(None, _usage_response("", 7))
    (span,) = exporter.get_finished_spans()
    attributes = dict(span.attributes or {})

    assert attributes[tracing.PREVIOUS_INTERACTION_ID_ATTRIBUTE] == ("ix-0", "", "")
    assert attributes[tracing.TOTAL_TOKENS_ATTRIBUTE] == (130, -1, 7)
    assert attributes[INTERACTION_ID_ATTRIBUTE] == ("ix-1", "ix-2", "")
    assert len(attributes[MODEL_VERSION_ATTRIBUTE]) == 3


def test_request_facts_never_raise_and_need_a_recording_span() -> None:
    class _Exploding:
        @property
        def previous_interaction_id(self) -> str:
            raise RuntimeError("no")

    assert tracing.record_request_facts(None, SimpleNamespace(previous_interaction_id="ix")) is None
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("test").start_as_current_span("invoke_agent Librarian"):
        assert tracing.record_request_facts(None, _Exploding()) is None
        record_model_facts(None, _usage_response("ix-1", 1))
    (span,) = exporter.get_finished_spans()
    assert dict(span.attributes or {})[tracing.PREVIOUS_INTERACTION_ID_ATTRIBUTE] == ("",)


def test_adk_sets_the_requests_previous_id_before_the_before_model_callbacks_run() -> None:
    """The hook choice rests on ADK 2.14.1's order: every request processor (the Interactions
    one included) in _preprocess_async, then call_llm_async, which runs the before-model
    callbacks. Read from the installed source, so an ADK upgrade that reorders it fails here."""
    import inspect

    from google.adk.flows.llm_flows import base_llm_flow
    from google.adk.flows.llm_flows.core import _model_call
    from google.adk.models.llm_request import LlmRequest

    step = inspect.getsource(base_llm_flow.BaseLlmFlow._run_one_step_async)
    assert step.index("self._preprocess_async(") < step.index("self._call_llm_async(")
    call = inspect.getsource(_model_call.call_llm_async)
    assert call.index("_handle_before_model_callback(") < call.index("generate_content_async(")
    assert "previous_interaction_id" in LlmRequest.model_fields


def test_each_model_call_notes_how_long_the_apps_after_model_plugins_held_it(monkeypatch: pytest.MonkeyPatch) -> None:
    # GH #347: the eval's plugin, placed first, notes when the plugins' after-model work began; the eval's own
    # agent callback, which ADK runs after every plugin, appends the time since. A call the plugin did not see
    # gets -1, and the lists stay one entry per call either way.
    import asyncio

    clock = iter([1_000, 1_250, 5_000, 9_000, 9_400])
    monkeypatch.setattr(tracing.time, "time_ns", lambda: next(clock))
    plugin = tracing.after_model_clock()
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with provider.get_tracer("test").start_as_current_span("call_llm"):
        assert (
            asyncio.run(plugin.after_model_callback(callback_context=None, llm_response=_response("g", None))) is None
        )
        record_model_facts(None, _response("g", None))
        # No plugin stamp before this one (a nested run without the plugin): unknown, not zero.
        record_model_facts(None, _response("g", None))
        asyncio.run(plugin.after_model_callback(callback_context=None, llm_response=_response("g", None)))
        record_model_facts(None, _response("g", None, partial=True))
        record_model_facts(None, _response("g", None))
    (span,) = exporter.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert attributes[tracing.AFTER_MODEL_WORK_ATTRIBUTE] == (250, -1, 400)
    assert len(attributes[MODEL_VERSION_ATTRIBUTE]) == 3
