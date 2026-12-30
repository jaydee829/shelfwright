"""The Explorer as a function tool for a Claude-run Librarian (GH #190 slice 4): one Claude helper call with web search.

Tested as a function: nothing registers it. The helper underneath is a stand-in `helpers.Run`, so these tests are
about the tool's contract (what it is told, what it returns); the Claude call itself is `test_claude_helper.py`'s.
"""

from __future__ import annotations

import inspect
from datetime import date
from uuid import uuid4

from agentic_librarian.agents import claude_explorer
from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest
from agentic_librarian.agents.prompts import EXPLORER_INSTRUCTION
from agentic_librarian.agents.schemas import Discoveries, Discovery
from agentic_librarian.core.turn_context import as_turn

REQUEST = "Find recent cozy fantasy with found family."


class Recorded:
    """A `helpers.Run` that notes each request and answers in turn."""

    def __init__(self, *answers: HelperAnswer) -> None:
        self.answers = list(answers)
        self.asked: list[HelperRequest] = []

    def __call__(self, request: HelperRequest) -> HelperAnswer:
        self.asked.append(request)
        return self.answers.pop(0)


def _found(*titles: str) -> HelperAnswer[Discoveries]:
    return HelperAnswer(data=Discoveries(books=[Discovery(title=t, author="A. Writer", why="Fits.") for t in titles]))


def test_the_tool_takes_the_explorers_one_input_and_names_itself_as_the_explorer() -> None:
    tool = claude_explorer.make_explorer_tool(Recorded(), model="claude-sonnet-5-5", seconds=20.0)

    assert tool.__name__ == "Explorer"
    assert list(inspect.signature(tool).parameters) == ["request"]
    assert inspect.signature(tool).parameters["request"].annotation in (str, "str")
    assert "web" in (tool.__doc__ or "").lower()


def test_the_discoveries_come_back_in_the_explorers_shape() -> None:
    run = Recorded(_found("Legends & Lattes", "The House in the Cerulean Sea"))
    tool = claude_explorer.make_explorer_tool(run, model="claude-sonnet-5-5", seconds=20.0)

    result = tool(REQUEST)

    assert result == {
        "books": [
            {"title": "Legends & Lattes", "author": "A. Writer", "why": "Fits."},
            {"title": "The House in the Cerulean Sea", "author": "A. Writer", "why": "Fits."},
        ]
    }
    assert Discoveries.model_validate(result)  # what `candidates.extract_discovery_pairs` reads


def test_it_is_one_web_search_call_with_the_explorers_instructions_and_todays_date() -> None:
    run = Recorded(_found())
    tool = claude_explorer.make_explorer_tool(run, model="claude-sonnet-5-5", seconds=20.0)

    with as_turn(uuid4(), uuid4(), today=date(2026, 12, 29)):
        tool(REQUEST)

    (asked,) = run.asked
    assert asked.helper == "Explorer"
    assert asked.model == "claude-sonnet-5-5"
    assert asked.web_search is True
    assert asked.answer is Discoveries
    assert asked.timeout_seconds == 20.0
    assert asked.instructions == EXPLORER_INSTRUCTION  # the same bytes for every reader: cacheable
    assert asked.text.startswith(REQUEST)
    assert "2026-12-29" in asked.text  # as the ADK Explorer is told (`brief.with_facts`)


def test_a_problem_is_an_empty_list_that_says_so_and_never_an_exception() -> None:
    run = Recorded(HelperAnswer(problem="failed", detail="rate_limited 429"))
    tool = claude_explorer.make_explorer_tool(run, model="claude-sonnet-5-5", seconds=20.0)

    result = tool(REQUEST)

    assert result == {"books": [], "problem": "The web search gave no usable answer (failed)."}
    assert "429" not in result["problem"]  # the Librarian hears that it failed, not the provider's details


def test_a_raising_run_is_still_no_exception() -> None:
    def broken(request: HelperRequest) -> HelperAnswer:
        raise RuntimeError("boom")

    tool = claude_explorer.make_explorer_tool(broken, model="claude-sonnet-5-5", seconds=20.0)

    assert tool(REQUEST)["books"] == []
