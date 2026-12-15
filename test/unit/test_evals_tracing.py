"""MLflow tracing setup for eval runs, and the after-model callback that stamps model facts.

The settings fail silently when missing (a run then records traces with no ADK spans, or
no tool arguments), so each one is asserted here. The tracking store is a throwaway
sqlite file; no server is contacted.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import mlflow
import pytest
from mlflow.tracing.provider import _MLFLOW_TRACE_USER_DESTINATION
from mlflow.utils.autologging_utils import autologging_is_disabled
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NoOpTracer, ProxyTracer

from agentic_librarian.evals import tracing
from agentic_librarian.evals.records import ModelCall, calls_from_trace
from agentic_librarian.evals.tracing import (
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


@pytest.fixture()
def clean_tracing(monkeypatch: pytest.MonkeyPatch, tracking_uri: str) -> Iterator[str]:
    """The tracking URI, with every global the setup touches restored afterwards."""
    for name in (*REQUIRED_ENV, "MLFLOW_EXPERIMENT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(tracing, "_configured", None)
    previous_uri = mlflow.get_tracking_uri()
    yield tracking_uri
    # Reset while the env var still says global-provider mode, so the reset clears the
    # global OpenTelemetry provider MLflow installed rather than its isolated one.
    mlflow.tracing.reset()
    mlflow.set_tracking_uri(previous_uri)
    monkeypatch.setattr(mlflow.tracking.fluent, "_active_experiment_id", None)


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

    with pytest.raises(TracingConfigError, match="ADK"):
        configure_tracing(clean_tracing, "eval-stale")
    assert tracing._configured is None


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


def _response(version: str | None, queries: list[str] | None, *, partial: bool = False) -> SimpleNamespace:
    meta = None if queries is None else SimpleNamespace(web_search_queries=queries)
    return SimpleNamespace(model_version=version, grounding_metadata=meta, partial=partial)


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


def test_model_facts_never_raise() -> None:
    attributes = _record_on_one_span(_Exploding(), _response("gemini-x", ["q"]))

    # The failed read still takes its slot, so later calls stay aligned with their spans.
    assert attributes[MODEL_VERSION_ATTRIBUTE] == ("", "gemini-x")
    assert attributes[SEARCH_QUERIES_ATTRIBUTE] == (-1, 1)


def test_model_facts_without_a_recording_span_do_nothing() -> None:
    assert record_model_facts(None, _response("gemini-x", ["q"])) is None


def test_model_facts_reach_the_records_through_mlflow(clean_tracing: str) -> None:
    # The span shape ADK 2.14 emits, built with plain OpenTelemetry on the provider
    # configure_tracing installed; the trace is then read back from the store.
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
    assert models == [
        ModelCall("Explorer", "gemini", "gemini-a", 10, 1, 2),
        ModelCall("Explorer", "gemini", "gemini-b", 20, 1, None),
    ]
