"""The chat agents' instructions, rendered from versioned files (GH #14, ADR-096).

Each prompt is one file in ``agents/prompt_files/`` in the style scout's format (ADR-079):
``version: N`` front matter, then the text used byte for byte, ``{name}`` placeholders filled
here. The Analyst, Explorer and Critic prompts are shared by the ADK and Claude backends.

The Analyst has a second file, ``analyst_profile``: the text it is given when
``CHAT_READER_PROFILE`` is on (GH #258, ADR-103). It is ``analyst`` with the line about its
tool replaced, and it lists the same style tags.

The Librarian is ONE file for both backends. Its text is the ADK (web chat) instruction; the
few words that name the specialists are placeholders, filled with ``LIBRARIAN_TERMS[backend]``:
the ADK Librarian calls AgentTools ("Call the 'Analyst'"), the Claude backend's delegates to
SDK subagents ("Delegate to the 'analyst' agent", ADR-045).

This module must not import ``google.adk``: the Claude backend and the eval runner use it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Literal

from agentic_librarian.style_vocab.prompt_store import PromptStore
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

Backend = Literal["adk", "claude"]

CHAT_PROMPTS = PromptStore("agentic_librarian.agents")

# The Analyst's style list sits under "Approved style tags:" at the prompt's indent.
_STYLE_TAG_INDENT = "              "
# Both Analyst files end with that list.
_ANALYST_PROMPTS = ("analyst", "analyst_profile")

LIBRARIAN_TERMS: dict[Backend, dict[str, str]] = {
    "adk": {
        "analyst": "Analyst",
        "critic": "Critic",
        "explorer": "Explorer",
        "delegate": "Call the",
        "delegate_lowercase": "call the",
        "agent_suffix": "",
    },
    "claude": {
        "analyst": "analyst",
        "critic": "critic",
        "explorer": "explorer",
        "delegate": "Delegate to the",
        "delegate_lowercase": "delegate to the",
        "agent_suffix": " agent",
    },
}


def style_tag_list(vocabulary: Vocabulary = SEED_VOCABULARY, indent: str = "") -> str:
    """The approved style tags of a book, one line per field ("pacing: Slow-Burn, Measured, ...").

    The chat agents pass the database's vocabulary (agents/style_tags, GH #220), so a tag
    accepted or removed later reaches them. A field left with no approved tag is not listed:
    an empty line would read as "this field has no values" rather than "nothing to offer".
    A style target that is not on this list is still accepted by the search tools, which map
    it to the nearest tag.

    Args:
        vocabulary: The vocabulary to list; the seed by default.
        indent: Prefix for each line.

    Returns:
        One line per book field with at least one approved tag.
    """
    return "\n".join(
        f"{indent}{f.name}: {', '.join(f.approved_names)}"
        for f in vocabulary.fields_for(Entity.WORK)
        if f.approved_names
    )


def render_chat_prompt(
    name: Literal["analyst", "analyst_profile", "explorer", "critic", "critic_verdict"],
    version: int | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
) -> str:
    """A specialist's instruction, rendered from its file.

    Args:
        name: The prompt file's name.
        version: A specific version (a retired one is read from ``history/``); None is current.
        vocabulary: Where the style-tag list of the two Analyst prompts comes from; ignored
            by the other prompts. The chat agents pass the database's (agents/style_tags,
            GH #220); the seed gives ``ANALYST_INSTRUCTION``.
    """
    prompt = CHAT_PROMPTS.load(name, version)
    if name in _ANALYST_PROMPTS:
        return prompt.render(style_tags=style_tag_list(vocabulary, indent=_STYLE_TAG_INDENT))
    return prompt.render()


def analyst_instruction(vocabulary: Vocabulary = SEED_VOCABULARY, *, reader_profile: bool = False) -> str:
    """The current Analyst prompt file rendered with ``vocabulary``'s approved book tags.

    Args:
        vocabulary: Where the tag list comes from. The chat agents pass the database's
            (agents/style_tags.analyst_instruction); the seed gives ``ANALYST_INSTRUCTION``.
        reader_profile: Render ``analyst_profile``, the text for an Analyst that holds
            ``get_reader_profile`` (``CHAT_READER_PROFILE`` on), instead of ``analyst``.

    Returns:
        The instruction text; byte-for-byte ``ANALYST_INSTRUCTION`` (or
        ``ANALYST_PROFILE_INSTRUCTION``) when ``vocabulary``'s book tags are the seed's.
    """
    return render_chat_prompt("analyst_profile" if reader_profile else "analyst", vocabulary=vocabulary)


def render_librarian(backend: Backend, version: int | None = None) -> str:
    """The Librarian's instruction in one backend's terms.

    Args:
        backend: ``"adk"`` for the web chat, ``"claude"`` for the Claude command-line backend.
        version: A specific version of ``librarian.md``; None is current.

    Raises:
        ValueError: An unknown backend.
    """
    if backend not in LIBRARIAN_TERMS:
        raise ValueError(f"no Librarian terms for backend {backend!r}; known: {sorted(LIBRARIAN_TERMS)}")
    return CHAT_PROMPTS.load("librarian", version).render(**LIBRARIAN_TERMS[backend])


@dataclass(frozen=True)
class PromptVersion:
    """Which prompt text a run used.

    Attributes:
        name: The prompt file's name.
        version: Its front matter's ``version``.
        sha256: Hash of the rendered text (what the model received, not the file).
        text: The rendered text.
    """

    name: str
    version: int
    sha256: str
    text: str


def chat_prompt_versions(vocabulary: Vocabulary = SEED_VOCABULARY) -> dict[str, PromptVersion]:
    """The current chat prompts as the web chat renders them, for a tool to record.

    Args:
        vocabulary: The style tags the Analyst's text lists. The web chat renders the
            database's (agents/style_tags), so a tool recording a run passes the vocabulary of
            the database the run reads; the seed is right only while the database holds it.

    Keys: ``analyst``, ``analyst_profile``, ``explorer``, ``critic``, ``critic_verdict`` and
    ``librarian`` (the ADK rendering). The one-shot pipeline's Critic sends ``critic`` followed
    by ``critic_verdict``. Both Analyst texts are always listed, whichever the Analyst is
    given: ``analyst_profile`` when ``CHAT_READER_PROFILE`` is on, ``analyst`` otherwise. This
    record does not say which. An eval run records the switch only when its configuration's
    ``[settings]`` carries it; set in the shell or ``.env`` alone it is not recorded until the
    eval lists it among its ambient settings.
    """
    texts = {
        "analyst": analyst_instruction(vocabulary),
        "analyst_profile": analyst_instruction(vocabulary, reader_profile=True),
        "explorer": render_chat_prompt("explorer"),
        "critic": render_chat_prompt("critic"),
        "critic_verdict": render_chat_prompt("critic_verdict"),
        "librarian": render_librarian("adk"),
    }
    return {
        name: PromptVersion(
            name=name,
            version=CHAT_PROMPTS.load(name).version,
            sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            text=text,
        )
        for name, text in texts.items()
    }


# The seed's rendering. The agents themselves are built with the database's tags
# (agents/style_tags): the web chat's turn warms them with a bounded wait and falls back to
# the seed list, the eval opener loads them without that fallback or raises. This constant is
# what the agents receive only while the database holds the seed (or on the web fallback).
ANALYST_INSTRUCTION = analyst_instruction()
# The Analyst's text when CHAT_READER_PROFILE is on (GH #258); the seed's rendering, as above.
ANALYST_PROFILE_INSTRUCTION = analyst_instruction(reader_profile=True)
EXPLORER_INSTRUCTION = render_chat_prompt("explorer")
CRITIC_INSTRUCTION = render_chat_prompt("critic")
# Appended to CRITIC_INSTRUCTION in the one-shot pipeline only (GH #128). There the pipeline, not
# a Librarian, logs the picks, so it needs each book's id and rationale as data: prose alone does
# not say which book a sentence belongs to. The chat mesh's Critic keeps answering in prose.
CRITIC_VERDICT_INSTRUCTION = render_chat_prompt("critic_verdict")
# The Claude backend's conversational Librarian (ADR-045); the web chat's is ADK_LIBRARIAN_INSTRUCTION.
LIBRARIAN_INSTRUCTION = render_librarian("claude")
ADK_LIBRARIAN_INSTRUCTION = render_librarian("adk")
