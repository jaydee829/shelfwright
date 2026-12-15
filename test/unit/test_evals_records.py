"""Turn records built from a real trace.

The fixture is the spike's "mystery" case (test/data/evals/trace_mystery.json): one
Librarian turn through the real ADK mesh and models, with stand-in database tools, so it
holds no reader data. Its long system-instruction and tool-definition texts are cut to
200 characters; everything else the records read is as recorded.
"""

from __future__ import annotations

import json
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import pytest
from mlflow.entities import Trace

from agentic_librarian.evals.records import (
    CaseRecord,
    ModelCall,
    Pick,
    ReaderState,
    Refusal,
    StepRecord,
    ToolCall,
    calls_from_trace,
    refusals_from_calls,
)
from agentic_librarian.evals.tracing import MODEL_VERSION_ATTRIBUTE, SEARCH_QUERIES_ATTRIBUTE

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


def test_model_calls_are_summed_from_spans(
    turn: tuple[list[ToolCall], list[ModelCall]], trace_json: dict[str, Any]
) -> None:
    _tools, models = turn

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


def test_set_model_response_is_not_reported_as_a_tool_call(
    turn: tuple[list[ToolCall], list[ModelCall]], mystery: Trace
) -> None:
    tools, _models = turn

    recorded = [s.attributes.get("gen_ai.tool.name") for s in mystery.data.spans]
    assert "set_model_response" in recorded
    assert "set_model_response" not in {c.name for c in tools}
    assert "SetModelResponseTool" not in {c.tool_type for c in tools}


def test_model_facts_are_read_per_call_from_the_agent_span(trace_json: dict[str, Any]) -> None:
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

    ((_tools, models),) = calls_from_trace(Trace.from_json(json.dumps(stamped)))

    assert [(m.model_version, m.search_queries) for m in models if m.agent == "Analyst"] == [
        ("gemini-3.1-flash-lite-001", None),
        (None, 2),
    ]
    assert {(m.model_version, m.search_queries) for m in models if m.agent == "Critic"} == {(None, None)}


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
    assert refusals_from_calls([*tools[:-1], refused_call]) == (Refusal(title="Gaudy Night", reason="cooldown"),)


def test_refusal_of_an_id_the_model_never_sent_keeps_the_id() -> None:
    call = ToolCall(
        agent="Librarian",
        name="present_recommendations",
        tool_type="FunctionTool",
        args={"picks": {"work_id": "not-a-uuid", "title": "Some Book"}},
        result={"presented": [], "refused": [{"work_id": "zzz", "reason": "invalid_work_id", "message": "m"}]},
    )

    assert refusals_from_calls([call]) == (Refusal(title="zzz", reason="invalid_work_id"),)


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
