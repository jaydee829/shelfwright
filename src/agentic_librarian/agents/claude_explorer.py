"""The Explorer as a function tool, for a Librarian that runs on Claude (GH #190 slice 4).

On Gemini the Explorer is an ADK agent whose only tool is Google's built-in search. ADK cannot give Claude its own
web search (it passes function tools alone and raises on the search's result blocks), so a Claude-run Librarian gets
this plain function in its place: the Explorer's one input (`request`, as ADK's agent tool takes it), the Explorer's
instructions and facts (`brief.with_facts`, today's date at least), one helper call with web search
(`agents/claude_helper.py`), and the Explorer's output shape (`schemas.Discoveries`), which is what
`candidates.extract_discovery_pairs` reads. The titles it returns are unproven, as the ADK Explorer's are: they are
looked up before anybody hears of them, and a book outside the catalog is no fault of a find.

Not registered: neither the tool registry nor the agent mesh knows it. Slice 3 hands it to the Claude-run Librarian
(as a function tool named `Explorer`), with the client, the model and the time it may take.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agentic_librarian.agents import prompts
from agentic_librarian.agents.helpers import HelperRequest, Run, ask
from agentic_librarian.agents.schemas import Discoveries
from agentic_librarian.agents.tool_registry import AgentToolSpec, agent_tools
from agentic_librarian.chat import brief

NAME = "Explorer"


def registry_description() -> str:
    """The Explorer's description as the tool registry holds it for the Librarian (rule 2 of `chat.backend`: one
    source), which ADK's Explorer agent tool also declares. Found missing by the conformance suite's item 1 on Claude
    (GH #190 slice 7, S2): the function's own docstring had been declared in its place."""
    return next(s.description for s in agent_tools()["Librarian"] if isinstance(s, AgentToolSpec) and s.name == NAME)


def make_explorer_tool(run: Run, *, model: str, seconds: float) -> Callable[[str], dict[str, Any]]:
    """The Explorer as a function the Librarian can call.

    Args:
        run: The Claude helper (`claude_helper.ClaudeHelper`) that makes the call.
        model: The Claude model that searches. The owner's decision.
        seconds: How long one call may take, every try included.

    Returns:
        A blocking function of the Librarian's request, named `Explorer`, that never raises. Call it from a worker
        thread with the turn's context, as tools run.
    """

    def explorer(request: str) -> dict[str, Any]:
        """Discovers new and recent books on the web for what the reader is looking for.

        Args:
            request: What to look for, in the Librarian's words.

        Returns:
            The books found, each with its title, author and why it fits; and a problem when the search failed.
        """
        question = HelperRequest(
            helper=NAME,
            model=model,
            instructions=prompts.EXPLORER_INSTRUCTION,
            text=brief.with_facts(brief.EXPLORER, request),
            answer=Discoveries,
            timeout_seconds=seconds,
            web_search=True,
        )
        answer = ask(question, provider="claude", run=run)
        if answer.data is None:
            # The kind of problem alone: the detail is for the log (`helpers.ask` writes it), not for the model.
            return {"books": [], "problem": f"The web search gave no usable answer ({answer.problem})."}
        return answer.data.model_dump()

    explorer.__name__ = explorer.__qualname__ = NAME
    # What the Librarian is told the tool does: the registry's words, as Gemini's Librarian is told them.
    explorer.__doc__ = registry_description()
    return explorer
