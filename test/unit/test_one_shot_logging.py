"""GH #128, one-shot pipeline (CLI `--once`, both backends): the Critic returns its picks as
structured data, and each pick is logged with its own rationale. Without structured picks the
pipeline cannot tell which book the prose is about, so it logs nothing."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agentic_librarian.agents import prompts
from agentic_librarian.agents.candidates import extract_verdict
from agentic_librarian.agents.schemas import CriticVerdict

PROSE = (
    "[New] The Glass Orchard — a found-family salvage crew. "
    "[New] Saltwater Hymnal — slow first contact. "
    "[Re-read: last read 2020] Brass Meridian — slide-rule problem solving."
)
PICKS = [
    {"work_id": "11111111-1111-4111-8111-111111111111", "justification": "A salvage crew becomes a family."},
    {"work_id": "22222222-2222-4222-8222-222222222222", "justification": "First contact told through one verb."},
]
VERDICT = {"recommendation": PROSE, "picks": PICKS}
EXPECTED_PICKS = [(p["work_id"], p["justification"]) for p in PICKS]


@pytest.mark.parametrize(
    "value",
    [VERDICT, json.dumps(VERDICT), f"```json\n{json.dumps(VERDICT)}\n```", CriticVerdict(**VERDICT)],
    ids=["dict", "json", "fenced-json", "model"],
)
def test_extract_verdict_reads_every_structured_shape(value):
    assert extract_verdict(value) == (PROSE, EXPECTED_PICKS)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (PROSE, (PROSE, [])),  # the model ignored the format: keep the reply, attribute nothing
        (None, ("", [])),
        ("", ("", [])),
        ({"recommendation": PROSE}, (PROSE, [])),
        ({"recommendation": PROSE, "picks": "not a list"}, (PROSE, [])),
        (
            {"recommendation": PROSE, "picks": [{"work_id": "w1"}, {"justification": "orphan"}, "junk", None]},
            (PROSE, [("w1", "")]),  # a pick needs a work; a rationale without one is dropped
        ),
        ({"picks": PICKS}, ("", [])),  # picks the user was never shown are not picks
        ({"recommendation": "", "picks": PICKS}, ("", [])),
    ],
)
def test_extract_verdict_degrades_without_inventing_attribution(value, expected):
    assert extract_verdict(value) == expected


def _run_logger(state: dict, log_replies=None):
    from agentic_librarian.agents.pipeline import LoggerAgent

    ctx = SimpleNamespace(session=SimpleNamespace(state=state))

    async def _collect():
        return [event async for event in LoggerAgent(name="Logger")._run_async_impl(ctx)]

    with patch("agentic_librarian.agents.pipeline.log_suggestion", side_effect=log_replies) as mock_log:
        (event,) = asyncio.run(_collect())
    return event.actions.state_delta, mock_log


def test_logger_logs_each_pick_with_its_own_rationale():
    delta, mock_log = _run_logger(
        {"critic_verdict": VERDICT, "candidate_ids": ["some-other-gathered-id"]},
        log_replies=["Logged suggestion for work 1.", "Logged suggestion for work 2."],
    )
    assert [c.kwargs for c in mock_log.call_args_list] == [
        {"work_id": wid, "context": "recommendation", "justification": why} for wid, why in EXPECTED_PICKS
    ]
    assert delta == {"recommendation": PROSE, "logged": True}


def test_logger_logs_nothing_when_the_critic_returned_only_prose():
    # The old behaviour logged candidate_ids[0] (gather order, not the Critic's choice) with the
    # whole reply as its justification.
    delta, mock_log = _run_logger({"critic_verdict": PROSE, "candidate_ids": ["w1", "w2"]})
    mock_log.assert_not_called()
    assert delta == {"recommendation": PROSE, "logged": False}


def test_logger_reports_not_logged_when_every_pick_is_rejected():
    delta, mock_log = _run_logger(
        {"critic_verdict": VERDICT},
        log_replies=["Error: no work exists with id 1.", "Error: work_id must be a valid UUID, got 'x'."],
    )
    assert mock_log.call_count == 2
    assert delta == {"recommendation": PROSE, "logged": False}


def test_logger_passes_an_empty_verdict_through():
    delta, mock_log = _run_logger({})
    mock_log.assert_not_called()
    assert delta == {"recommendation": "", "logged": False}


def test_pipeline_critic_is_asked_for_a_structured_verdict(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-adk-key")
    from agentic_librarian.agents.pipeline import create_recommendation_pipeline
    from agentic_librarian.agents.services import create_agent_mesh

    critic = create_recommendation_pipeline().sub_agents[4]
    assert critic.output_key == "critic_verdict"
    assert critic.output_schema is CriticVerdict
    assert critic.instruction == prompts.CRITIC_INSTRUCTION + prompts.CRITIC_VERDICT_INSTRUCTION
    # The chat mesh's Critic answers the Librarian in prose, as before.
    mesh_critic = create_agent_mesh()["critic"]
    assert mesh_critic.output_schema is None
    assert mesh_critic.instruction == prompts.CRITIC_INSTRUCTION


@pytest.mark.parametrize("phrase", ["one or two sentences", "that book only", "work_id", '"picks"'])
def test_verdict_instruction_states_the_per_book_contract(phrase):
    assert phrase in " ".join(prompts.CRITIC_VERDICT_INSTRUCTION.split())


@pytest.mark.parametrize(
    "raw",
    ["{}", '{"recommendation": "x"}', '{"recommendation": "x", "picks": [{}]}', '{"picks": [{"work_id": "w"}]}'],
)
def test_incomplete_verdict_json_validates_instead_of_failing_the_run(raw):
    # ADK validates the Critic's JSON against the schema and raises on failure; a missing field
    # must not take the whole one-shot run down. extract_verdict then drops what is unusable.
    verdict = CriticVerdict.model_validate_json(raw)
    recommendation, picks = extract_verdict(verdict)
    assert all(work_id for work_id, _why in picks)
    assert picks == [] or recommendation
