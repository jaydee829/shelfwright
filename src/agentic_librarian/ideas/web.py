"""The web asked for real books for one idea (GH #347, ADR-124): the text it is given, and the one call it is.

It is the Explorer's model with the provider's own web search, as in today's chat, but it answers in a format and
needs no agent framework (`agents/helpers.py`). What it is told is written by code: today's date, the idea, what the
reader asked for and refused, and the books offered before.

- **The idea's sentence is no book.** It often holds a plot that the Analyst made up, and a search for that finds
  nothing. So the kind and the story elements come first, and the sentence is called what it is.
- **The reader's own message is not sent.** A model that searches the web puts what it is told into search queries, and
  the message can hold more than the wish for a book. What goes there instead is the Analyst's two lists, and what the
  Librarian passed on as refused, word for word: it is told to pass the thing alone, never the reason or a person.
- **What comes back is unproven.** The titles are looked up before anybody hears of them (`ideas/finds.py`), and
  the words the pages have for a book are data, put on one line like everything else that others wrote.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from pydantic import BaseModel, Field

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run, ask
from agentic_librarian.agents.prompts import CHAT_PROMPTS
from agentic_librarian.chat.thread_note import MAX_NOTE_ITEMS, clean_field, date_line
from agentic_librarian.core import claude_models, ideas_models
from agentic_librarian.ideas.answer import NEW_FOR_YEARS, Idea

logger = logging.getLogger(__name__)

HELPER = "Explorer"
PROMPT = "explorer_ideas"
# For each provider, its model that searches the web. Gemini's is the one of the chat's Explorer and of the scouts, by
# `core.ideas_models.gemini_model_of`, which the eval's estimate reads too; Claude's (eval only, GH #190) the Claude
# Explorer's (`core.claude_models`), None for a model the route does not run.
MODELS: dict[str, Callable[[], str | None]] = {
    "gemini": lambda: ideas_models.gemini_model_of("web", os.environ),
    "claude": lambda: claude_models.model_of("explorer", os.environ),
}

# The most searches one request may run on Claude (its `max_uses`); Gemini's grounding takes no such limit.
CLAUDE_SEARCHES = claude_models.IDEAS_WEB_SEARCHES

FINDS_PER_IDEA = 3
_MAX_ENTRY_CHARS = 200
_MAX_SENTENCE_CHARS = 400


class WebBook(BaseModel):
    """One book the pages name."""

    title: str = Field(description="The book's title as the pages give it, without its series.")
    author: str = Field(description="Its author. The first one, when there are several.")
    year: int | None = Field(description="The year it was first published. Null when no page says.")
    pages_say: str = Field(description="One or two sentences: what the pages say it is about and how it reads.")


class WebFinds(BaseModel):
    """What the web has for an idea."""

    books: list[WebBook] = Field(description="Up to three real books, the best first. Empty when nothing fits.")


@dataclass(frozen=True)
class WebRequest:
    """What the web is asked for.

    Attributes:
        idea: The idea.
        asked_for: What every book must have, in the Analyst's words.
        avoid: What no book may have.
        recent: Whether only new books are wanted.
        offered: The books offered earlier in the chat (`chat.transcript.thread_items`), newest first.
        today: The reader's date.
    """

    idea: Idea = field(repr=False)
    asked_for: Sequence[str] = field(default=(), repr=False)
    avoid: Sequence[str] = field(default=(), repr=False)
    recent: bool = False
    offered: Sequence[Mapping[str, Any]] = field(default=(), repr=False)
    today: date = field(default_factory=date.today)


def request_text(request: WebRequest) -> str:
    """The text for one idea. The instruction is the same for every idea and reader, so nothing of this is in it."""
    idea = request.idea
    lines = [
        date_line(request.today),
        "THE IDEA",
        f"Kind of book: {clean_field(idea.kind, _MAX_ENTRY_CHARS)}",
        f"Story elements: {'; '.join(_entry(name) for name in idea.tropes)}",
        f"In a sentence (an idea, not a book that exists): {clean_field(idea.book_like, _MAX_SENTENCE_CHARS)}",
    ]
    lines += _listed("MUST HAVE", [_entry(said) for said in request.asked_for])
    lines += _listed("MUST NOT HAVE", [_entry(said) for said in request.avoid])
    if request.recent:
        lines.append(f"NEW BOOKS ONLY: first published in {_years(request.today)}")
    lines += _listed("ALREADY OFFERED", [_offered(book) for book in request.offered[:MAX_NOTE_ITEMS]])
    return "\n".join(lines)


def ask_the_web(
    request: WebRequest,
    *,
    seconds: float,
    provider: str = "gemini",
    run: Run | None = None,
    model: str | None = None,
) -> HelperAnswer[WebFinds]:
    """Ask the web for up to three real books for one idea. One model call, which searches.

    Args:
        request: What it is told.
        seconds: How long it may take.
        provider: Who answers: the provider of the conversation.
        run: A provider's function in place of the registered one.
        model: The model, in place of the provider's in `MODELS`.

    Returns:
        The finds, at most `FINDS_PER_IDEA`, or a problem to carry on without.
    """
    model = model or (MODELS[provider]() if provider in MODELS else None)
    if not model:
        return HelperAnswer(problem="failed", detail=f"no model for provider {provider!r}")
    try:
        # Gemini's alone: on Claude the Gemini settings are not read, as EXPLORER_IDEAS_MODEL is not (ADR-153).
        thinking = ideas_models.thinking_level_of("web", os.environ) if provider == "gemini" else None
    except ValueError as error:
        # No request with a value nobody checked: the web names nothing for this idea, and the log says why.
        logger.error("%s", error)
        return HelperAnswer(problem="failed", detail=f"{ideas_models.WEB_THINKING_SETTING} refused")
    question = HelperRequest(
        helper=HELPER,
        model=model,
        instructions=CHAT_PROMPTS.load(PROMPT).render(),
        text=request_text(request),
        answer=WebFinds,
        timeout_seconds=seconds,
        web_search=True,
        max_searches=CLAUDE_SEARCHES if provider == "claude" else None,
        thinking_level=thinking,
    )
    answer = ask(question, provider=provider, run=run)
    if answer.data is None:
        return answer
    return HelperAnswer(data=WebFinds(books=answer.data.books[:FINDS_PER_IDEA]))


def _years(today: date) -> str:
    return " or ".join(str(year) for year in range(today.year - NEW_FOR_YEARS, today.year + 1))


def _entry(text: str) -> str:
    return clean_field(text, _MAX_ENTRY_CHARS).replace(";", ",")


def _listed(label: str, entries: Sequence[str]) -> list[str]:
    kept = [f"- {entry}" for entry in entries if entry]
    return [label, *kept] if kept else []


def _offered(book: Mapping[str, Any]) -> str:
    by = clean_field(", ".join(str(author) for author in book.get("authors") or ()))
    return f'"{clean_field(book.get("title"))}"' + (f" by {by}" if by else "")
