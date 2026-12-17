"""One real judge call on the owner's Claude subscription (no dollars; draws on its limits).

Marked ``live``: operator-run, never in CI. Needs the ``claude`` extra
(``uv sync --locked --extra dev --extra claude``), an authenticated ``claude`` CLI and
``ANTHROPIC_API_KEY`` unset. The case is made up here; no stored run or reader is read.

It also checks that the call leaves no Claude Code session transcript: it lists the
``*.jsonl`` file names (never their contents) in every folder of the CLI's projects directory,
and the size and mtime of ``history.jsonl`` in the config directory, before the call and
``SETTLE_SECONDS`` after it. This is the only proof that ``--no-session-persistence`` works
under the SDK's streaming mode. Another Claude Code session starting, or the operator typing a
prompt into one, during the call would also show here: run it with no other session active.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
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


# The CLI may finish writing after the SDK's stream ends; the listing is taken again after this.
SETTLE_SECONDS = 3.0


def _projects_directory() -> Path:
    """The Claude CLI's projects directory, resolved as the SDK resolves it.

    The SDK's own resolution (``CLAUDE_CONFIG_DIR``, else ``~/.claude``). Fails, rather than
    passes, when the directory cannot be found.
    """
    from claude_agent_sdk._internal.sessions import _get_projects_dir

    projects = _get_projects_dir()
    assert projects.is_dir(), f"the Claude projects directory was not found at {projects}; cannot check transcripts"
    return projects


@dataclass(frozen=True)
class _Snapshot:
    """File NAMES of session transcripts and the history file's size and mtime; nothing is opened."""

    transcripts: frozenset[str]
    history: tuple[int, int] | None


def _snapshot(projects: Path) -> _Snapshot:
    """Session transcripts in EVERY project folder (a transcript under another slug is caught too)."""
    from claude_agent_sdk._internal.sessions import _get_claude_config_home_dir

    names = frozenset(path.relative_to(projects).as_posix() for path in projects.glob("*/*.jsonl"))
    history = _get_claude_config_home_dir() / "history.jsonl"
    stat = history.stat() if history.is_file() else None
    return _Snapshot(names, None if stat is None else (stat.st_size, stat.st_mtime_ns))


def test_one_real_judge_call_parses_and_leaves_no_session_transcript() -> None:
    pytest.importorskip("claude_agent_sdk")
    settings = load_judge_settings(DEFAULT_RUBRICS / JUDGE_SETTINGS_FILE)
    rubric = load_rubrics(DEFAULT_RUBRICS)["matches_move"]
    record, case = _synthetic()
    data = judge_input(record, case, rubric, {}, "send")
    assert data is not None
    prompt = build_prompt(rubric, data)
    projects = _projects_directory()
    before = _snapshot(projects)

    answer = asyncio.run(judging.ClaudeSubscriptionJudge(settings.model).ask(prompt))
    time.sleep(SETTLE_SECONDS)
    after = _snapshot(projects)

    verdict = parse_verdict(answer)
    assert verdict.value in (True, False, None) and verdict.reason
    # The judge's prompt holds a reader's conversation and profile: no transcript of it may stay,
    # under any project folder, and nothing may be appended to the CLI's prompt history.
    new = sorted(after.transcripts - before.transcripts)
    assert not new, f"the judge call left {len(new)} session transcript(s) under {projects}: {new}"
    assert after.history == before.history, "the CLI's history.jsonl changed during the judge call"
