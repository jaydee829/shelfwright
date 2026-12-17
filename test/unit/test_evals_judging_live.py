"""One real judge call on the owner's Claude subscription (no dollars; draws on its limits).

Marked ``live``: operator-run, never in CI. Needs the ``claude`` extra
(``uv sync --locked --extra dev --extra claude``), an authenticated ``claude`` CLI and
``ANTHROPIC_API_KEY`` unset. The case is made up here; no stored run or reader is read.
"""

from __future__ import annotations

import asyncio

import pytest

from agentic_librarian.evals import judging
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.records import CaseRecord, ReaderState, StepRecord
from agentic_librarian.evals.rubrics import (
    DEFAULT_RUBRICS,
    JUDGE_SETTINGS_FILE,
    build_prompt,
    judge_input,
    load_judge_settings,
    load_rubrics,
    parse_verdict,
)

pytestmark = pytest.mark.live

_EMPTY = ReaderState(*(frozenset(),) * 6)


def _synthetic() -> tuple[CaseRecord, Case]:
    case = Case.model_validate(
        {
            "id": "live-synthetic-clarify",
            "reader": "new_reader",
            "steps": [{"say": "I want something to read.", "expect": {"move": "clarify"}}],
        }
    )
    step = StepRecord(
        index=1,
        kind="message",
        turn_id="live-turn",
        text="I want something to read.",
        reply="Happy to help. What did you enjoy last, and are you after something light or something long?",
        tool_calls=(),
        model_calls=(),
        picks=(),
        refusals=(),
        state_before=_EMPTY,
        state_after=_EMPTY,
        seconds=1.0,
        error=None,
        applicable=True,
    )
    return CaseRecord(case_id=case.id, reader=case.reader, steps=(step,)), case


def test_one_real_judge_call_parses() -> None:
    pytest.importorskip("claude_agent_sdk")
    settings = load_judge_settings(DEFAULT_RUBRICS / JUDGE_SETTINGS_FILE)
    rubric = load_rubrics(DEFAULT_RUBRICS)["matches_move"]
    record, case = _synthetic()
    data = judge_input(record, case, rubric, {}, "send")
    assert data is not None
    prompt = build_prompt(rubric, data)

    answer = asyncio.run(judging.ClaudeSubscriptionJudge(settings.model).ask(prompt))

    verdict = parse_verdict(answer)
    assert verdict.value in (True, False, None) and verdict.reason
