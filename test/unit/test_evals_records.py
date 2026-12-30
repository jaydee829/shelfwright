"""Turn records built from a real trace.

The fixture is the spike's "mystery" case (test/data/evals/trace_mystery.json): one
Librarian turn through the real ADK mesh and models, with stand-in database tools, so it
holds no reader data. Its long system-instruction and tool-definition texts are cut to
200 characters; everything else the records read is as recorded.
"""

from __future__ import annotations

import json
import logging
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import pytest
from mlflow.entities import Trace

from agentic_librarian.evals.records import (
    AgentRun,
    CaseRecord,
    HoldoutTruth,
    ModelCall,
    Pick,
    ReaderState,
    Refusal,
    StepRecord,
    ToolCall,
    agent_runs_from_trace,
    called_before,
    calls_from_trace,
    refusals_from_calls,
)
from agentic_librarian.evals.tracing import (
    AFTER_MODEL_WORK_ATTRIBUTE,
    INTERACTION_ID_ATTRIBUTE,
    MODEL_VERSION_ATTRIBUTE,
    SEARCH_QUERIES_ATTRIBUTE,
)

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "evals" / "trace_mystery.json"
MODEL = "gemini-3.1-flash-lite"


@pytest.fixture(scope="module")
def trace_json() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def mystery() -> Trace:
    return Trace.from_json(FIXTURE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def turn(mystery: Trace) -> tuple[list[ToolCall], list[ModelCall]]:
    (only,) = calls_from_trace(mystery)
    return only


def _usage_by_agent(trace_json: dict[str, Any]) -> dict[str, tuple[int, int, int]]:
    """Per agent: (calls, input tokens, output tokens), read straight off the raw span JSON."""
    totals: dict[str, tuple[int, int, int]] = {}
    for span in trace_json["data"]["spans"]:
        attrs = {k: json.loads(v) for k, v in span["attributes"].items()}
        if attrs.get("gen_ai.operation.name") == "generate_content":
            calls, tokens_in, tokens_out = totals.get(attrs["gen_ai.agent.name"], (0, 0, 0))
            totals[attrs["gen_ai.agent.name"]] = (
                calls + 1,
                tokens_in + int(attrs["gen_ai.usage.input_tokens"]),
                tokens_out + int(attrs["gen_ai.usage.output_tokens"]),
            )
    return totals


def test_tool_calls_carry_caller_arguments_and_result(turn: tuple[list[ToolCall], list[ModelCall]]) -> None:
    tools, _models = turn

    assert [(c.agent, c.name, c.tool_type) for c in tools] == [
        ("Librarian", "Analyst", "AgentTool"),
        ("Analyst", "get_user_trope_preferences", "FunctionTool"),
        ("Librarian", "get_recommendation_candidates", "FunctionTool"),
        ("Librarian", "Critic", "AgentTool"),
        ("Critic", "get_recommendation_candidates", "FunctionTool"),
        ("Critic", "get_work_details", "FunctionTool"),
        ("Critic", "get_work_details", "FunctionTool"),
        ("Critic", "get_work_details", "FunctionTool"),
        ("Librarian", "present_recommendations", "FunctionTool"),
    ]
    librarian_search = tools[2]
    # Arguments as the model sent them: defaults it left out are absent, not filled in.
    assert librarian_search.args == {
        "target_tropes": ["Amateur Sleuth", "Cozy Mystery", "Dry Wit"],
        "target_styles": ["Slow-Burn", "Dry", "Atmospheric"],
        "exclude_tropes": ["Graphic Violence"],
    }
    assert [c["title"] for c in librarian_search.result["candidates"]][:2] == [
        "The Thursday Murder Club",
        "A Morbid Taste for Bones",
    ]
    critic_search = tools[4]
    assert critic_search.args["exclude_styles"] == ["Gory", "Violent"]
    assert tools[1].result == {"result": ["Amateur Sleuth", "Dry Wit", "Slow Burn", "Found Family"]}
    assert tools[0].args == {
        "request": (
            "I'm in the mood for a slow-burn mystery with a dry sense of humour, nothing gory. Three suggestions please."
        )
    }
    assert tools[0].result["session_constraints"] == ["Graphic Violence"]
    presented = tools[-1].result["presented"]
    assert [p["title"] for p in presented] == ["The Thursday Murder Club", "Gaudy Night", "The Big Over Easy"]


def test_model_calls_are_summed_from_spans(trace_json: dict[str, Any]) -> None:
    # In this run MLflow's trace-level total happens to match the spans (57,367 in), so it
    # is changed here: the records must not move with it.
    edited = json.loads(json.dumps(trace_json))
    edited["info"]["trace_metadata"]["mlflow.trace.tokenUsage"] = json.dumps(
        {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    )
    trace = Trace.from_json(json.dumps(edited))
    assert trace.info.token_usage["input_tokens"] == 1
    ((_tools, models),) = calls_from_trace(trace)

    assert len(models) == 12
    assert [m.agent for m in models] == ["Librarian", "Analyst", "Analyst", "Librarian", "Librarian"] + [
        "Critic"
    ] * 5 + ["Librarian", "Librarian"]
    assert {m.model for m in models} == {MODEL}
    by_agent: dict[str, tuple[int, int, int]] = {}
    for m in models:
        calls, tokens_in, tokens_out = by_agent.get(m.agent, (0, 0, 0))
        by_agent[m.agent] = (calls + 1, tokens_in + m.input_tokens, tokens_out + m.output_tokens)
    assert by_agent == _usage_by_agent(trace_json)
    assert by_agent["Librarian"] == (5, 41534, 681)
    # The spike run had no after-model callback: nothing is known, and nothing is guessed.
    assert {(m.model_version, m.search_queries) for m in models} == {(None, None)}


def test_cached_input_tokens_are_read_per_call(trace_json: dict[str, Any], mystery: Trace) -> None:
    ((_tools, models),) = calls_from_trace(mystery)
    raw = 0
    for span in trace_json["data"]["spans"]:
        attrs = {k: json.loads(v) for k, v in span["attributes"].items()}
        if attrs.get("gen_ai.operation.name") == "generate_content":
            raw += int(attrs.get("gen_ai.usage.cache_read.input_tokens") or 0)
    assert raw == 26285
    assert sum(m.cached_input_tokens for m in models) == raw
    # Cached tokens are part of the input count, never more than it.
    assert all(0 <= m.cached_input_tokens <= m.input_tokens for m in models)


def test_adks_merged_tools_span_is_not_a_tool_call(trace_json: dict[str, Any]) -> None:
    # Parallel calls: ADK adds an "execute_tool (merged)" span over the real ones.
    edited = json.loads(json.dumps(trace_json))
    spans = edited["data"]["spans"]
    real = next(s for s in spans if json.loads(s["attributes"].get("gen_ai.operation.name", "null")) == "execute_tool")
    merged = json.loads(json.dumps(real))
    merged["span_id"] = "bWVyZ2VkLXNwYW4="
    merged["name"] = "execute_tool (merged)"
    merged["attributes"]["gen_ai.tool.name"] = json.dumps("(merged tools)")
    merged["attributes"]["gen_ai.tool.description"] = json.dumps("(merged tools)")
    merged["attributes"].pop("gen_ai.tool.type", None)
    spans.append(merged)
    ((before, _models),) = calls_from_trace(Trace.from_json(json.dumps(trace_json)))

    ((tools, _models),) = calls_from_trace(Trace.from_json(json.dumps(edited)))

    assert "(merged tools)" not in {c.name for c in tools}
    assert [c.name for c in tools] == [c.name for c in before]


def test_set_model_response_is_not_reported_as_a_tool_call(
    turn: tuple[list[ToolCall], list[ModelCall]], mystery: Trace
) -> None:
    tools, _models = turn

    recorded = [s.attributes.get("gen_ai.tool.name") for s in mystery.data.spans]
    assert "set_model_response" in recorded
    assert "set_model_response" not in {c.name for c in tools}
    assert "SetModelResponseTool" not in {c.tool_type for c in tools}


def test_model_facts_are_read_per_call_from_the_agent_span(
    trace_json: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="agentic_librarian.evals.records")
    stamped = json.loads(json.dumps(trace_json))
    stamps = {
        "invoke_agent Analyst": (["gemini-3.1-flash-lite-001", ""], [-1, 2]),
        # One entry short of the Critic's five calls: the entries cannot be matched to calls.
        "invoke_agent Critic": (["v"] * 4, [0] * 4),
    }
    for span in stamped["data"]["spans"]:
        if span["name"] in stamps:
            versions, queries = stamps[span["name"]]
            span["attributes"][MODEL_VERSION_ATTRIBUTE] = json.dumps(versions)
            span["attributes"][SEARCH_QUERIES_ATTRIBUTE] = json.dumps(queries)

    trace = Trace.from_json(json.dumps(stamped))
    ((_tools, models),) = calls_from_trace(trace)

    assert [(m.model_version, m.search_queries) for m in models if m.agent == "Analyst"] == [
        ("gemini-3.1-flash-lite-001", None),
        (None, 2),
    ]
    assert {(m.model_version, m.search_queries) for m in models if m.agent == "Critic"} == {(None, None)}
    # The dropped facts are reported, with the span to look at and no content.
    critic_span = next(s.span_id for s in trace.data.spans if s.name == "invoke_agent Critic")
    (warning,) = [r for r in caplog.records if r.name == "agentic_librarian.evals.records"]
    assert warning.levelno == logging.WARNING
    assert warning.getMessage() == (
        f"model facts dropped for agent Critic (span {critic_span}): 4 versions, 4 search counts and 0 interaction ids"
        " for 5 model calls"
    )


def test_tool_calls_carry_span_timing(trace_json: dict[str, Any], mystery: Trace) -> None:
    ((tools, _models),) = calls_from_trace(mystery)
    spans = [
        s
        for s in mystery.data.spans
        if s.attributes.get("gen_ai.operation.name") == "execute_tool"
        and s.attributes.get("gen_ai.tool.type") != "SetModelResponseTool"
        and s.attributes.get("gen_ai.tool.name") != "(merged tools)"
    ]
    spans.sort(key=lambda s: s.start_time_ns)

    assert len(tools) == len(spans) == 9
    assert [(c.started_ns, c.ended_ns) for c in tools] == [(s.start_time_ns, s.end_time_ns) for s in spans]
    assert all(c.started_ns is not None and c.ended_ns is not None and c.started_ns <= c.ended_ns for c in tools)


def _timed(started: int | None, ended: int | None) -> ToolCall:
    return ToolCall(
        agent="A", name="t", tool_type="FunctionTool", args={}, result=None, started_ns=started, ended_ns=ended
    )


def test_called_before() -> None:
    first, second, overlapping = _timed(10, 20), _timed(20, 30), _timed(15, 25)

    assert called_before(first, second) is True
    assert called_before(second, first) is False
    # Parallel calls have no order, either way round.
    assert called_before(first, overlapping) is None
    assert called_before(overlapping, first) is None
    # A call with no timing (a record stored before it existed) has none either.
    assert called_before(first, _timed(None, None)) is None
    assert called_before(_timed(10, None), second) is None
    assert called_before(first, _timed(25, None)) is None


def test_old_records_load_with_defaults() -> None:
    state = _state(history_titles=frozenset({"Emma"}))
    call = ToolCall(agent="A", name="t", tool_type="FunctionTool", args={}, result=None)
    model = ModelCall("A", "m", None, 1, 2, None)
    pick = Pick("p", "w", "T", 0, "none", None, (), None, None, None, ())
    step = StepRecord(0, "message", None, "hi", "yo", (call,), (model,), (pick,), (), state, state, 1.0, None, True)
    stored = CaseRecord(case_id="c", reader="cosy", steps=(step,)).to_dict()
    raw = stored["steps"][0]
    for key in ("started_ns", "ended_ns"):
        del raw["tool_calls"][0][key]
    del raw["model_calls"][0]["interaction_id"]
    for key in ("authors", "formats"):
        del raw["picks"][0][key]
    for key in ("state_before", "state_after"):
        del raw[key]["history_authors"]

    loaded = CaseRecord.from_dict(json.loads(json.dumps(stored)))

    assert loaded == CaseRecord(case_id="c", reader="cosy", steps=(step,))
    (loaded_step,) = loaded.steps
    assert (loaded_step.tool_calls[0].started_ns, loaded_step.tool_calls[0].ended_ns) == (None, None)
    assert loaded_step.model_calls[0].interaction_id is None
    assert (loaded_step.picks[0].authors, loaded_step.picks[0].formats) == ((), None)
    assert loaded_step.state_before.history_authors == frozenset()
    assert loaded_step.state_before.history_titles == frozenset({"Emma"})


def test_new_fields_round_trip_through_json() -> None:
    state = _state(history_titles=frozenset({"Emma"}), history_authors=frozenset({"Jane Austen", "Ida Quill"}))
    pick = Pick(
        "p", "w", "T", 0, "none", None, (), None, None, None, (), authors=("Ida Quill", "Jo Co"), formats=("ebook",)
    )
    call = ToolCall("A", "t", "FunctionTool", {}, None, started_ns=5, ended_ns=9)
    model = ModelCall("A", "m", None, 1, 2, None, interaction_id="ix-1")
    step = StepRecord(0, "message", None, "hi", "yo", (call,), (model,), (pick,), (), state, state, 1.0, None, True)
    record = CaseRecord(case_id="c", reader="cosy", steps=(step,))

    loaded = CaseRecord.from_dict(json.loads(json.dumps(record.to_dict())))

    assert loaded == record
    assert isinstance(loaded.steps[0].picks[0].authors, tuple)
    assert isinstance(loaded.steps[0].state_before.history_authors, frozenset)


def test_hold_out_truth_round_trips_with_its_declared_types() -> None:
    state = _state()
    step = StepRecord(0, "message", None, "hi", "yo", (), (), (), (), state, state, 1.0, None, True)
    truth = HoldoutTruth(work_ids=("w2", "w1"), tropes={"w2": ("Found Family", "Heist"), "w1": ()})
    record = CaseRecord(case_id="c", reader="cosy", steps=(step,), holdout=truth)

    loaded = CaseRecord.from_dict(json.loads(json.dumps(record.to_dict())))

    assert loaded == record
    assert isinstance(loaded.holdout, HoldoutTruth)
    assert isinstance(loaded.holdout.work_ids, tuple) and loaded.holdout.work_ids == ("w2", "w1")
    assert all(isinstance(names, tuple) for names in loaded.holdout.tropes.values())


def test_a_record_stored_before_hold_out_existed_still_loads() -> None:
    state = _state()
    step = StepRecord(0, "message", None, "hi", "yo", (), (), (), (), state, state, 1.0, None, True)
    stored = CaseRecord(case_id="c", reader="cosy", steps=(step,)).to_dict()
    del stored["holdout"]

    loaded = CaseRecord.from_dict(json.loads(json.dumps(stored)))

    assert loaded.holdout is None
    assert loaded == CaseRecord(case_id="c", reader="cosy", steps=(step,))


def _stamp_analyst(trace_json: dict[str, Any], **attributes: Any) -> Trace:
    stamped = json.loads(json.dumps(trace_json))
    for span in stamped["data"]["spans"]:
        if span["name"] == "invoke_agent Analyst":
            for key, value in attributes.items():
                span["attributes"][key] = json.dumps(value)
    return Trace.from_json(json.dumps(stamped))


def test_interaction_id_is_paired_per_model_call(trace_json: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="agentic_librarian.evals.records")
    # "" is how record_model_facts says "the response had none" (sequences hold no None).
    paired = _stamp_analyst(
        trace_json,
        **{
            MODEL_VERSION_ATTRIBUTE: ["v-1", "v-2"],
            SEARCH_QUERIES_ATTRIBUTE: [-1, 2],
            INTERACTION_ID_ATTRIBUTE: ["ix-1", ""],
        },
    )

    ((_tools, models),) = calls_from_trace(paired)

    analyst = [m for m in models if m.agent == "Analyst"]
    assert [(m.model_version, m.search_queries, m.interaction_id) for m in analyst] == [
        ("v-1", None, "ix-1"),
        ("v-2", 2, None),
    ]
    assert {m.interaction_id for m in models if m.agent != "Analyst"} == {None}
    assert not caplog.records

    # One interaction id for two calls: none of the three facts can be trusted.
    short = _stamp_analyst(
        trace_json,
        **{
            MODEL_VERSION_ATTRIBUTE: ["v-1", "v-2"],
            SEARCH_QUERIES_ATTRIBUTE: [-1, 2],
            INTERACTION_ID_ATTRIBUTE: ["ix-1"],
        },
    )
    ((_tools, models),) = calls_from_trace(short)
    assert {(m.model_version, m.search_queries, m.interaction_id) for m in models if m.agent == "Analyst"} == {
        (None, None, None)
    }
    (warning,) = [r for r in caplog.records if r.name == "agentic_librarian.evals.records"]
    assert warning.levelno == logging.WARNING
    assert "model facts dropped for agent Analyst" in warning.getMessage()


def test_a_span_stored_before_interaction_ids_still_pairs_version_and_searches(trace_json: dict[str, Any]) -> None:
    # The baseline's traces have the two older attributes and no interaction ids.
    old = _stamp_analyst(trace_json, **{MODEL_VERSION_ATTRIBUTE: ["v-1", "v-2"], SEARCH_QUERIES_ATTRIBUTE: [-1, 2]})

    ((_tools, models),) = calls_from_trace(old)

    assert [(m.model_version, m.search_queries, m.interaction_id) for m in models if m.agent == "Analyst"] == [
        ("v-1", None, None),
        ("v-2", 2, None),
    ]


def test_model_facts_on_a_trace_still_open_are_read_too(trace_json: dict[str, Any]) -> None:
    # The runner reads the case's trace before it ends, from MLflow's in-memory spans, where a
    # sequence attribute is still the tuple record_model_facts set (found by the ADK probe test).
    from types import SimpleNamespace

    trace = Trace.from_json(json.dumps(trace_json))
    spans = [
        SimpleNamespace(
            span_id=s.span_id,
            parent_id=s.parent_id,
            name=s.name,
            start_time_ns=s.start_time_ns,
            attributes=dict(s.attributes or {}),
        )
        for s in trace.data.spans
    ]
    for span in spans:
        if span.name == "invoke_agent Analyst":
            span.attributes[MODEL_VERSION_ATTRIBUTE] = ("v-1", "v-2")
            span.attributes[SEARCH_QUERIES_ATTRIBUTE] = (-1, 3)

    ((_tools, models),) = calls_from_trace(SimpleNamespace(data=SimpleNamespace(spans=spans)))

    assert [(m.model_version, m.search_queries) for m in models if m.agent == "Analyst"] == [("v-1", None), ("v-2", 3)]


def test_refusals_come_from_present_recommendations_result(
    turn: tuple[list[ToolCall], list[ModelCall]],
) -> None:
    tools, _models = turn
    present = tools[-1]
    gaudy = next(p["work_id"] for p in present.args["picks"] if p["title"] == "Gaudy Night")
    refused_call = replace(
        present,
        result={
            "presented": [p for p in present.result["presented"] if p["work_id"] != gaudy],
            "refused": [{"work_id": gaudy, "reason": "cooldown", "message": "You pitched this recently."}],
        },
    )

    assert refusals_from_calls(tools) == ()
    assert refusals_from_calls([*tools[:-1], refused_call]) == (
        Refusal(title="Gaudy Night", reason="cooldown", work_id=gaudy),
    )


def test_refusal_of_an_id_the_model_never_sent_keeps_the_id() -> None:
    call = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"picks": {"work_id": "not-a-uuid", "title": "Some Book"}},
        result={"presented": [], "refused": [{"work_id": "zzz", "reason": "invalid_work_id", "message": "m"}]},
    )

    assert refusals_from_calls([call]) == (Refusal(title="zzz", reason="invalid_work_id", work_id="zzz"),)


def _state(**overrides: frozenset[str]) -> ReaderState:
    empty: frozenset[str] = frozenset()
    return ReaderState(**{**{f.name: empty for f in fields(ReaderState)}, **overrides})


def test_case_record_round_trips_through_json(turn: tuple[list[ToolCall], list[ModelCall]]) -> None:
    tools, models = turn
    models = [replace(models[0], model_version="gemini-3.1-flash-lite-001", search_queries=0), *models[1:]]
    before = _state(read_work_ids=frozenset({"w1", "w2"}), history_titles=frozenset({"Gaudy Night", "Emma"}))
    after = replace(before, cooling_work_ids=frozenset({"w3"}))
    picks = (
        Pick(
            pitch_id="p1",
            work_id="w3",
            title="The Thursday Murder Club",
            position=0,
            state="none",
            justification="Dry and warm.",
            because_tropes=("Dry Wit",),
            because_title="Gaudy Night",
            tropes=("Cozy Mystery", "Dry Wit"),
            styles={"pacing": ("Slow-Burn",), "tone": ()},
            genres=("Mystery",),
        ),
        Pick(
            pitch_id="p2",
            work_id="w4",
            title="Case Histories",
            position=1,
            state="saved",
            justification=None,
            because_tropes=(),
            because_title=None,
            tropes=None,
            styles=None,
            genres=(),
        ),
    )
    record = CaseRecord(
        case_id="mystery-1",
        reader="cosy",
        steps=(
            StepRecord(
                index=0,
                kind="message",
                turn_id="5b0e2c1e-0000-4000-8000-000000000001",
                text="A slow-burn mystery, please.",
                reply="Here are three.",
                tool_calls=tuple(tools),
                model_calls=tuple(models),
                picks=picks,
                refusals=(Refusal(title="Gaudy Night", reason="cooldown"),),
                state_before=before,
                state_after=after,
                seconds=15.06,
                error=None,
                applicable=True,
            ),
            StepRecord(
                index=1,
                kind="press",
                turn_id=None,
                text="Not for me: Case Histories",
                reply=None,
                tool_calls=(),
                model_calls=(),
                picks=(),
                refusals=(),
                state_before=after,
                state_after=replace(after, dismissed_work_ids=frozenset({"w4"})),
                seconds=0.2,
                error="pitch not found",
                applicable=False,
            ),
        ),
    )

    text = json.dumps(record.to_dict())

    assert CaseRecord.from_dict(json.loads(text)) == record


def test_a_record_stored_before_to_read_titles_existed_still_loads() -> None:
    # Runs made before 2026-12-16 (the smoke and rehearsal runs) have no such key; a report
    # over them must still read, with nothing known to be on the list.
    state = _state(history_titles=frozenset({"Emma"}), to_read_titles=frozenset({"Dune"}))
    step = StepRecord(
        index=0,
        kind="message",
        turn_id=None,
        text="hello",
        reply="hi",
        tool_calls=(),
        model_calls=(),
        picks=(),
        refusals=(),
        state_before=state,
        state_after=state,
        seconds=1.0,
        error=None,
        applicable=True,
    )
    stored = CaseRecord(case_id="c", reader="cosy", steps=(step,)).to_dict()
    assert stored["steps"][0]["state_before"]["to_read_titles"] == ["Dune"]
    for key in ("state_before", "state_after"):
        del stored["steps"][0][key]["to_read_titles"]

    loaded = CaseRecord.from_dict(json.loads(json.dumps(stored)))

    assert loaded.steps[0].state_before.to_read_titles == frozenset()
    assert loaded.steps[0].state_before.history_titles == frozenset({"Emma"})


def _picked_step(*picks: Pick) -> StepRecord:
    state = _state()
    return StepRecord(
        index=0,
        kind="message",
        turn_id=None,
        text="hello",
        reply="hi",
        tool_calls=(),
        model_calls=(),
        picks=picks,
        refusals=(),
        state_before=state,
        state_after=state,
        seconds=1.0,
        error=None,
        applicable=True,
    )


def _a_pick(**extra: Any) -> Pick:
    return Pick(
        pitch_id="p1",
        work_id="w1",
        title="Brass Meridian",
        position=0,
        state="none",
        justification=None,
        because_tropes=(),
        because_title=None,
        tropes=None,
        styles=None,
        genres=(),
        **extra,
    )


def test_a_picks_reread_mark_round_trips() -> None:
    record = CaseRecord(case_id="c", reader="cosy", steps=(_picked_step(_a_pick(reread_marked=True)),))
    loaded = CaseRecord.from_dict(json.loads(json.dumps(record.to_dict())))
    assert loaded == record
    assert loaded.steps[0].picks[0].reread_marked is True


def test_a_pick_stored_before_the_reread_mark_existed_loads_as_unknown() -> None:
    # Runs before GH #282 carry no such key: unknown (None), so the scorer falls back to the
    # reply's tags for them, never "not marked".
    stored = CaseRecord(case_id="c", reader="cosy", steps=(_picked_step(_a_pick(reread_marked=True)),)).to_dict()
    del stored["steps"][0]["picks"][0]["reread_marked"]

    loaded = CaseRecord.from_dict(json.loads(json.dumps(stored)))

    assert loaded.steps[0].picks[0].reread_marked is None
    assert loaded.steps[0].picks[0].title == "Brass Meridian"


def test_a_picks_description_round_trips_and_is_unknown_in_an_older_record() -> None:
    """ "" says that the catalog has none; None that nobody looked (GH #193)."""
    for description in ("A village, a body.", ""):
        record = CaseRecord(case_id="c", reader="cosy", steps=(_picked_step(_a_pick(description=description)),))
        stored = json.loads(json.dumps(record.to_dict()))
        assert CaseRecord.from_dict(stored).steps[0].picks[0].description == description
        del stored["steps"][0]["picks"][0]["description"]
        assert CaseRecord.from_dict(stored).steps[0].picks[0].description is None


def test_a_record_stored_by_main_with_the_reread_mark_but_none_of_this_branchs_fields_loads() -> None:
    # Main's records carry reread_marked but no authors, formats, call timing, interaction ids,
    # history authors or hold-out truth; neither shape may be read as damaged.
    stored = CaseRecord(case_id="c", reader="cosy", steps=(_picked_step(_a_pick(reread_marked=True)),)).to_dict()
    step = stored["steps"][0]
    for key in ("authors", "formats"):
        del step["picks"][0][key]
    for key in ("state_before", "state_after"):
        del step[key]["history_authors"]
    del stored["holdout"]

    loaded = CaseRecord.from_dict(json.loads(json.dumps(stored)))

    pick = loaded.steps[0].picks[0]
    assert (pick.reread_marked, pick.authors, pick.formats) == (True, (), None)
    assert loaded.holdout is None and loaded.steps[0].state_before.history_authors == frozenset()


def _with_tool_attributes(trace_json: dict[str, Any], tool: str, **raw: str) -> Trace:
    """The fixture with one tool span's raw (JSON-encoded) attributes replaced."""
    edited = json.loads(json.dumps(trace_json))
    span = next(s for s in edited["data"]["spans"] if s["attributes"].get("gen_ai.tool.name") == json.dumps(tool))
    span["attributes"].update(raw)
    return Trace.from_json(json.dumps(edited))


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        # MLflow hands back the raw string when an attribute does not parse as JSON.
        ("{not json", "{not json"),
        # Parses, but not to an object.
        (json.dumps(["a", "b"]), ["a", "b"]),
    ],
)
def test_tool_arguments_that_are_not_an_object_are_kept_under_raw(
    trace_json: dict[str, Any], raw: str, kept: Any
) -> None:
    trace = _with_tool_attributes(trace_json, "present_recommendations", **{"gen_ai.tool.call.arguments": raw})

    ((tools, _models),) = calls_from_trace(trace)

    present = tools[-1]
    assert present.name == "present_recommendations"
    assert present.args == {"_raw": kept}
    assert refusals_from_calls(tools) == ()


def test_malformed_refused_entries_are_skipped_or_blank() -> None:
    call = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"_raw": "{not json"},
        result={
            "presented": [],
            "refused": ["not an entry", None, {"work_id": "w1"}, {"work_id": "w2", "reason": "cooldown"}],
        },
    )

    assert refusals_from_calls([call]) == (
        Refusal(title="w1", reason="", work_id="w1"),
        Refusal(title="w2", reason="cooldown", work_id="w2"),
    )


def test_a_refusal_of_a_book_taken_for_a_mistyped_id_keeps_the_title_sent() -> None:
    # GH #420: the tool reports the handed book's id and the id the model sent for it.
    call = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"picks": [{"work_id": "w1-typo", "title": "Whiteout"}]},
        result={
            "presented": [],
            "refused": [{"work_id": "w1", "work_id_sent": "w1-typo", "reason": "cooldown"}],
        },
    )

    assert refusals_from_calls([call]) == (Refusal(title="Whiteout", reason="cooldown", work_id="w1"),)


def test_refusals_survive_arguments_that_are_not_a_dict() -> None:
    # A ToolCall built by hand (or by an older record) can still carry a non-dict.
    call = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args="picks=?",  # type: ignore[arg-type]
        result={"presented": [], "refused": [{"work_id": "w1", "reason": "unknown_work"}]},
    )

    assert refusals_from_calls([call]) == (Refusal(title="w1", reason="unknown_work", work_id="w1"),)


def test_reader_state_judges_the_cooldown_on_the_apps_own_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, date, datetime
    from uuid import uuid4

    from agentic_librarian.evals.records import reader_state
    from agentic_librarian.pitches import service as pitches
    from agentic_librarian.toread import service as toread

    seen: list[object] = []
    monkeypatch.setattr(toread, "active_work_ids", lambda session, *, user_id: set())
    monkeypatch.setattr(pitches, "dismissed_work_ids", lambda session, *, user_id: set())
    monkeypatch.setattr(pitches, "cooling_work_ids", lambda session, *, user_id, now=None: seen.append(now) or set())

    class _Session:
        def execute(self, statement: object) -> object:
            return type("R", (), {"all": lambda self: []})()

    reader_state(_Session(), uuid4(), today=date(2031, 3, 10))  # type: ignore[arg-type]
    given = datetime(2031, 3, 10, 15, tzinfo=UTC)
    reader_state(_Session(), uuid4(), today=date(2031, 3, 10), now=given)  # type: ignore[arg-type]

    # None: the app's own current time, as present_recommendations uses, not midnight.
    assert seen == [None, given]


def test_a_record_missing_a_field_that_always_existed_does_not_load_as_empty() -> None:
    # Only to_read_titles may be absent. A record without read_work_ids is damaged, and
    # reading it as "nothing read" would let the already-read scorers pass quietly.
    state = _state(read_work_ids=frozenset({"w1"}))
    step = StepRecord(
        index=0,
        kind="message",
        turn_id=None,
        text="hello",
        reply="hi",
        tool_calls=(),
        model_calls=(),
        picks=(),
        refusals=(),
        state_before=state,
        state_after=state,
        seconds=1.0,
        error=None,
        applicable=True,
    )
    stored = CaseRecord(case_id="c", reader="cosy", steps=(step,)).to_dict()
    del stored["steps"][0]["state_before"]["read_work_ids"]

    with pytest.raises(KeyError):
        CaseRecord.from_dict(stored)


def test_previous_interaction_id_and_total_tokens_are_paired_per_model_call(
    trace_json: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    from agentic_librarian.evals.tracing import PREVIOUS_INTERACTION_ID_ATTRIBUTE, TOTAL_TOKENS_ATTRIBUTE

    caplog.set_level(logging.WARNING, logger="agentic_librarian.evals.records")
    base = {
        MODEL_VERSION_ATTRIBUTE: ["v-1", "v-2"],
        SEARCH_QUERIES_ATTRIBUTE: [-1, 2],
        INTERACTION_ID_ATTRIBUTE: ["a", "b"],
    }
    paired = _stamp_analyst(
        trace_json, **base, **{PREVIOUS_INTERACTION_ID_ATTRIBUTE: ["", "a"], TOTAL_TOKENS_ATTRIBUTE: [120, -1]}
    )

    ((_tools, models),) = calls_from_trace(paired)

    analyst = [m for m in models if m.agent == "Analyst"]
    assert [(m.interaction_id, m.previous_interaction_id, m.total_tokens) for m in analyst] == [
        ("a", None, 120),
        ("b", "a", None),
    ]
    assert not caplog.records

    # A span without the newer lists (every trace stored before them): none, the rest kept.
    old = _stamp_analyst(trace_json, **base)
    ((_tools, models),) = calls_from_trace(old)
    assert [(m.interaction_id, m.previous_interaction_id, m.total_tokens) for m in models if m.agent == "Analyst"] == [
        ("a", None, None),
        ("b", None, None),
    ]

    # One previous id for two calls: no fact of that span can be trusted.
    short = _stamp_analyst(trace_json, **base, **{PREVIOUS_INTERACTION_ID_ATTRIBUTE: ["a"]})
    ((_tools, models),) = calls_from_trace(short)
    assert {(m.model_version, m.interaction_id, m.previous_interaction_id) for m in models if m.agent == "Analyst"} == {
        (None, None, None)
    }
    (warning,) = [r for r in caplog.records if r.name == "agentic_librarian.evals.records"]
    assert "1 previous interaction ids" in warning.getMessage()


def test_a_stored_record_from_before_previous_ids_and_totals_loads() -> None:
    model = ModelCall("A", "m", None, 1, 2, None, interaction_id="ix-1", previous_interaction_id="ix-0", total_tokens=3)
    raw = {
        f: getattr(model, f)
        for f in ("agent", "model", "model_version", "input_tokens", "output_tokens", "search_queries")
    }

    loaded = ModelCall(**raw)

    assert (loaded.previous_interaction_id, loaded.total_tokens) == (None, None)
    assert ModelCall(**{**raw, "previous_interaction_id": "ix-0", "total_tokens": 3}).total_tokens == 3


# --- GH #347: timings for the pauses no span covers --------------------------------------------


def test_model_calls_carry_their_span_times_and_their_after_model_work(trace_json: dict[str, Any]) -> None:
    raw = {s["name"]: s for s in trace_json["data"]["spans"]}
    analyst_calls = sorted(
        (
            s
            for s in trace_json["data"]["spans"]
            if s["name"].startswith("generate_content")
            and json.loads(s["attributes"]["gen_ai.agent.name"]) == "Analyst"
        ),
        key=lambda s: s["start_time_unix_nano"],
    )
    ends = [int(s["end_time_unix_nano"]) for s in analyst_calls]
    stamped = _stamp_analyst(
        trace_json,
        **{
            MODEL_VERSION_ATTRIBUTE: ["v-1", "v-2"],
            SEARCH_QUERIES_ATTRIBUTE: [-1, 2],
            AFTER_MODEL_WORK_ATTRIBUTE: [50_000_000, -1],
        },
    )

    ((_tools, models),) = calls_from_trace(stamped)

    analyst = [m for m in models if m.agent == "Analyst"]
    assert [m.ended_ns for m in analyst] == ends
    assert [m.started_ns for m in analyst] == [int(s["start_time_unix_nano"]) for s in analyst_calls]
    # -1: the eval's plugin did not see that call; unknown, not zero.
    assert [m.after_model_work_ns for m in analyst] == [50_000_000, None]
    assert {m.after_model_work_ns for m in models if m.agent != "Analyst"} == {None}
    assert raw  # the fixture holds the spans read above


def test_agent_runs_end_after_their_last_model_call(mystery: Trace) -> None:
    (runs,) = agent_runs_from_trace(mystery)

    by_agent = {run.agent: run for run in runs}
    assert set(by_agent) == {"Librarian", "Analyst", "Critic"}
    librarian = by_agent["Librarian"]
    # As recorded: the Librarian's last model call ended 62 ms before its run did.
    assert (librarian.started_ns, librarian.ended_ns) == (1797341470333695100, 1797341484062136900)
    assert librarian.last_model_ended_ns == 1797341484000106200
    assert by_agent["Critic"].last_model_ended_ns == 1797341481453912700


def test_records_stored_before_the_timings_existed_still_load() -> None:
    data = _minimal_step_dict()
    step = CaseRecord.from_dict({"case_id": "c", "reader": "r", "steps": [data]}).steps[0]
    assert step.started_ns is None and step.agent_runs == ()
    assert step.model_calls[0].started_ns is None and step.model_calls[0].after_model_work_ns is None
    again = CaseRecord.from_dict(
        CaseRecord(case_id="c", reader="r", steps=(replace(step, agent_runs=(AgentRun("L", 1, 3, 2),)),)).to_dict()
    )
    assert again.steps[0].agent_runs == (AgentRun("L", 1, 3, 2),)


def _minimal_step_dict() -> dict[str, Any]:
    empty = {f.name: [] for f in fields(ReaderState)}
    return {
        "index": 1,
        "kind": "message",
        "turn_id": "t",
        "text": "hi",
        "reply": "ok",
        "tool_calls": [],
        "model_calls": [
            {
                "agent": "Librarian",
                "model": "m",
                "model_version": None,
                "input_tokens": 1,
                "output_tokens": 1,
                "search_queries": None,
            }
        ],
        "picks": [],
        "refusals": [],
        "state_before": empty,
        "state_after": empty,
        "seconds": 1.0,
        "error": None,
        "applicable": True,
    }
