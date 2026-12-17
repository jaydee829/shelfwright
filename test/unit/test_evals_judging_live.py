"""One real judge call on the owner's Claude subscription (no dollars; draws on its limits).

Marked ``live``: operator-run, never in CI. Needs the ``claude`` extra
(``uv sync --locked --extra dev --extra claude``), an authenticated ``claude`` CLI and
``ANTHROPIC_API_KEY`` unset. The case is made up here; no stored run or reader is read.

It also checks that the call leaves no Claude Code session transcript: it lists the
``*.jsonl`` file names (never their contents) in the CLI's project directory for this working
directory before and after the call. This is the only proof that ``--no-session-persistence``
works under the SDK's streaming mode.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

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


def _transcript_directory() -> Path:
    """Where the Claude CLI would save this process's sessions, located the way the SDK locates it.

    ``project_key_for_directory`` is the SDK's public slug function (the CLI's realpath + NFC +
    sanitising rule); the projects directory is the SDK's own resolution (``CLAUDE_CONFIG_DIR``,
    else ``~/.claude``). The CLI the judge starts inherits this process's working directory.
    Fails, rather than passes, when the projects directory cannot be found.
    """
    from claude_agent_sdk import project_key_for_directory
    from claude_agent_sdk._internal.sessions import _get_projects_dir

    projects = _get_projects_dir()
    assert projects.is_dir(), f"the Claude projects directory was not found at {projects}; cannot check transcripts"
    return projects / project_key_for_directory(Path.cwd())


def _transcript_names(directory: Path) -> set[str]:
    """The ``*.jsonl`` file NAMES in the directory; no file is opened."""
    return {path.name for path in directory.glob("*.jsonl")} if directory.is_dir() else set()


def test_one_real_judge_call_parses_and_leaves_no_session_transcript() -> None:
    pytest.importorskip("claude_agent_sdk")
    settings = load_judge_settings(DEFAULT_RUBRICS / JUDGE_SETTINGS_FILE)
    rubric = load_rubrics(DEFAULT_RUBRICS)["matches_move"]
    record, case = _synthetic()
    data = judge_input(record, case, rubric, {}, "send")
    assert data is not None
    prompt = build_prompt(rubric, data)
    directory = _transcript_directory()
    before = _transcript_names(directory)

    answer = asyncio.run(judging.ClaudeSubscriptionJudge(settings.model).ask(prompt))

    verdict = parse_verdict(answer)
    assert verdict.value in (True, False, None) and verdict.reason
    # The judge's prompt holds a reader's conversation and profile: no transcript of it may stay.
    new = _transcript_names(directory) - before
    assert not new, f"the judge call left {len(new)} session transcript(s) in {directory}"
