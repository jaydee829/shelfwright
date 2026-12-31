"""The Analyst thinks up three ideas (GH #347, ADR-122): the text it is given, and the one call it is.

The instruction (`agents/prompt_files/analyst_ideas.md`) and the catalog's trope names are the same for every
reader and come first, so the provider can cache them: about 8,000 of the 8,500 tokens of a call. What differs
follows, written by code: the reader's profile, the books offered earlier in the chat with what the reader did,
the Librarian's reading of the request, and the reader's own message, last.

Everything a reader, a model or the web wrote is data. It is put on one line, in quotes or behind a bullet,
without the characters the text's own structure is made of (`chat.thread_note.clean_field`), so that none of it
can add a line or a heading. A cut is said: half a sentence can mean the opposite.

It blocks (`agents/helpers.py`), and it needs no ADK.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agentic_librarian.agents.helpers import HelperAnswer, HelperRequest, Run, ask
from agentic_librarian.agents.prompts import analyst_ideas_instruction
from agentic_librarian.chat.thread_note import MAX_NOTE_ITEMS, clean_field
from agentic_librarian.core import claude_models, ideas_models
from agentic_librarian.ideas.answer import Brainstorm, ScoutedBrainstorm
from agentic_librarian.ideas.names import CatalogNames

HELPER = "Analyst"
PROMPT = "analyst_ideas"
# The same instruction with a few search words per idea for the book sources (``CHAT_FINDING_SCOUTS``, ADR-131).
PROMPT_WITH_WORDS = "analyst_ideas_words"
# For each provider the setting that names this Analyst's model, and the model without it: a model belongs to the
# provider that runs it. Gemini's is the owner's choice after the trial of 2026-12-28, at the model's own default
# thinking level. ANALYST_MODEL and GEMINI_MODEL do not apply: they name the model of the Analyst in today's chat.
# Read by `core.ideas_models.gemini_model_of`, which the eval's estimate reads too.
MODELS = {"gemini": (ideas_models.ANALYST_SETTING, ideas_models.DEFAULT_MODEL)}
# On Claude (eval only, GH #190) the model of the role whose job this is, by the route's one rule
# (`core.claude_models.model_of`): `ANALYST_MODEL`, else `CLAUDE_DEFAULT_MODEL`, else Haiku 5.5. ADK's Analyst is
# built but not called when this helper runs in its place.
CLAUDE = "claude"
CLAUDE_ROLE = "analyst"

MAX_MESSAGE_CHARS = 2000
MAX_READING_CHARS = 1000

_BASIS = {
    "ratings": "enough ratings to show likes and dislikes",
    "reads_only": 'too few ratings: the order only means "reads often"',
    "thin": "few books: weak evidence, lean on the message",
}


@dataclass(frozen=True)
class IdeasRequest:
    """What the Analyst is told of one request.

    Attributes:
        message: The reader's own message.
        reading: What the Librarian understands them to want, in its words. Empty when it added nothing.
        profile: The reader's profile (`reader_profile.ranking.build_profile`), or None when it could not be
            read. The tool's error result counts as None.
        offered: The books offered earlier in the chat with their outcome, as `chat.transcript.thread_items`
            gives them, newest first.
    """

    message: str = field(repr=False)
    reading: str = field(default="", repr=False)
    profile: Mapping[str, Any] | None = field(default=None, repr=False)
    offered: Sequence[Mapping[str, Any]] = field(default=(), repr=False)


def model_name(provider: str) -> str | None:
    """The Analyst's model at a provider, read at every call. None: no model has been chosen for that provider."""
    if provider == CLAUDE:
        return claude_models.model_of(CLAUDE_ROLE, os.environ)
    if provider not in MODELS:
        return None
    return ideas_models.gemini_model_of("analyst", os.environ)


def instructions(names: CatalogNames, version: int | None = None, *, with_words: bool = False) -> str:
    """The fixed text: the instruction with the catalog's trope names, one a line.

    Args:
        names: The catalog's names.
        version: A specific version of the prompt file; None is the current one.
        with_words: The instruction that also asks for search words (`PROMPT_WITH_WORDS`).
    """
    return analyst_ideas_instruction(names.listed, version, with_words=with_words)


def request_text(request: IdeasRequest) -> str:
    """What differs from call to call: the reader, then what they want."""
    parts = [_profile(request.profile)]
    if request.offered:
        parts.append("\n".join(["OFFERED EARLIER IN THIS CHAT, and what the reader did", *_offered(request.offered)]))
    reading = _quoted(request.reading, MAX_READING_CHARS)
    if reading:
        parts.append(f"THE LIBRARIAN'S READING OF THE REQUEST\n{reading}")
    message = _quoted(request.message, MAX_MESSAGE_CHARS)
    parts.append(f"READER'S MESSAGE\n{message or '(none)'}")
    return "\n\n".join(parts)


def think_up_ideas(
    request: IdeasRequest,
    names: CatalogNames,
    *,
    seconds: float = HelperRequest.timeout_seconds,
    provider: str = "gemini",
    run: Run | None = None,
    with_words: bool = False,
) -> HelperAnswer[Brainstorm]:
    """Ask the Analyst for its reading of the request and three ideas. One model call.

    Args:
        request: What it is told.
        names: The catalog's names (`names.for_turn`).
        seconds: How long it may take.
        provider: Who answers: the provider of the conversation.
        run: A provider's function in place of the registered one.
        with_words: Ask for a few search words per idea as well, in the same call (`ScoutedBrainstorm`). Without it the
            call is the one of ``CHAT_IDEAS`` alone, to the byte.

    Returns:
        The answer, or a problem to carry on without (`helpers.HelperAnswer`). With no trope name to copy
        nothing is asked: the catalog could not be read, and could not be searched for the ideas either. Nor is
        a provider that no model was chosen for.
    """
    if not names.listed:
        return HelperAnswer(problem="failed", detail="no names from the catalog")
    model = model_name(provider)
    if model is None:
        return HelperAnswer(problem="failed", detail=f"no model for provider {provider!r}")
    question = HelperRequest(
        helper=HELPER,
        model=model,
        instructions=instructions(names, with_words=with_words),
        text=request_text(request),
        answer=ScoutedBrainstorm if with_words else Brainstorm,
        timeout_seconds=seconds,
    )
    return ask(question, provider=provider, run=run)


# --- the reader's side of the text --------------------------------------------------------------------------------


def _quoted(text: str, limit: int) -> str:
    line = clean_field(text, limit + 1)
    if len(line) <= limit:
        return f'"{line}"' if line else ""
    return f'"{line[:limit].rstrip()}" (cut short)'


def _offered(books: Sequence[Mapping[str, Any]]) -> list[str]:
    lines = []
    for book in books[:MAX_NOTE_ITEMS]:
        authors = clean_field(", ".join(str(author) for author in book.get("authors") or ())) or "unknown author"
        lines.append(f'- "{clean_field(book.get("title"))}" by {authors} | {clean_field(book.get("outcome"))}')
    return lines


def _profile(profile: Mapping[str, Any] | None) -> str:
    """The profile as short lines: all it says, and nothing added."""
    if profile is None or "error" in profile:
        return "READER'S PROFILE\nIt could not be read this time. Work from the message alone."
    if not profile["books_read"]:
        return "READER'S PROFILE\nThey have logged no book yet. Work from the message alone."
    basis = _BASIS[profile["basis"]]
    lines = [f"READER'S PROFILE ({profile['books_read']} books read, {profile['books_rated']} rated; {basis})"]
    if profile["tropes"]:
        lines.append("Tropes on their books, strongest first:")
        lines += [f"- {clean_field(entry['trope'])} ({_counts(entry, ' books')})" for entry in profile["tropes"]]
    lines += _listed(
        "Genres they read most",
        (f"{clean_field(entry['genre'])} {entry['books']}{_disliked(entry)}" for entry in profile["genres"]),
    )
    style = profile["style"]
    lines += _listed(
        "Usual style", (f"{name.replace('_', ' ')} {clean_field(tag)}" for name, tag in style["usual"].items())
    )
    lines += _listed("Often", (f"{clean_field(entry['tag'])} ({_counts(entry)})" for entry in style["tags"]))
    return "\n".join(lines)


def _counts(entry: Mapping[str, Any], unit: str = "") -> str:
    return f"{entry['books']}{unit}, {entry['liked']} liked, {entry['rated_low']} rated low{_disliked(entry)}"


def _disliked(entry: Mapping[str, Any]) -> str:
    """Code decides what is a dislike (ADR-117); the counts beside it do not say so."""
    return ", DISLIKED" if entry.get("disliked") else ""


def _listed(label: str, entries: Iterable[str]) -> list[str]:
    text = ", ".join(entries)
    return [f"{label}: {text}"] if text else []
