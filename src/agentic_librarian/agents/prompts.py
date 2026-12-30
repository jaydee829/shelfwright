"""The chat agents' instructions, rendered from versioned files (GH #14, ADR-096).

Each prompt is one file in ``agents/prompt_files/`` in the style scout's format (ADR-079):
``version: N`` front matter, then the text used byte for byte, ``{name}`` placeholders filled
here. The Analyst, Explorer and Critic prompts are shared by the ADK and Claude backends.

The Analyst has a second file, ``analyst_profile``: the text it is given when
``CHAT_READER_PROFILE`` is on (GH #258, ADR-103). It is ``analyst`` with the line about its
tool replaced, and it lists the same style tags.

Three more files are the texts with ``CHAT_GENRE_SEARCH`` on as well (GH #334, ADR-112):
``analyst_profile_genres`` (which also lists the genre tags), ``librarian_genres`` and
``critic_genres``. Each is a copy of its original with the genre lines changed, so a change to
an original is made in its copy too (``test_chat_prompt_files.py``).

And with ``CHAT_IDEAS`` on (GH #347, ADR-124) the Librarian is given ``librarian_ideas``: ``librarian``
without the steps that code has taken over, and with how to use ``find_books``. The two helpers behind that
tool have ``analyst_ideas`` and ``explorer_ideas``, which are not rendered here (``ideas/analyst.py``,
``ideas/web.py``). With ``CHAT_CYCLE_CRITIC`` on as well (GH #360, ADR-130) the Librarian's text is
``librarian_ideas_critic``, a copy without the checking that the Critic then does, and the Critic behind the tool has
``critic_ideas`` (``ideas/critic.py``). ``page_reader`` is the text of the helper that reads a link a reader
pasted (GH #56, ADR-137, ``ideas/page.py``), which no chat uses yet.

The Librarian is ONE file for both backends. Its text is the ADK (web chat) instruction; the
few words that name the specialists are placeholders, filled with ``LIBRARIAN_TERMS[backend]``:
the ADK Librarian calls AgentTools ("Call the 'Analyst'"), the Claude backend's delegates to
SDK subagents ("Delegate to the 'analyst' agent", ADR-045).

This module must not import ``google.adk``: the Claude backend and the eval runner use it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from agentic_librarian.agents.genre_list import SEED_GENRES
from agentic_librarian.style_vocab.prompt_store import PromptStore
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity, Vocabulary

Backend = Literal["adk", "claude"]

CHAT_PROMPTS = PromptStore("agentic_librarian.agents")

# The Analyst's style list sits under "Approved style tags:" at the prompt's indent, and the
# genre list under "Genre tags:".
_STYLE_TAG_INDENT = "              "
_ANALYST_PROMPTS = ("analyst", "analyst_profile")
_ANALYST_GENRES_PROMPT = "analyst_profile_genres"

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


def genre_tag_list(genre_tags: Sequence[str], indent: str = "") -> str:
    """The genres the Analyst may name, on one line ("History, Science Fiction, ...")."""
    return indent + ", ".join(genre_tags)


def render_chat_prompt(
    name: Literal[
        "analyst",
        "analyst_profile",
        "analyst_profile_genres",
        "explorer",
        "critic",
        "critic_genres",
        "critic_verdict",
    ],
    version: int | None = None,
    vocabulary: Vocabulary = SEED_VOCABULARY,
    genre_tags: Sequence[str] = SEED_GENRES,
) -> str:
    """A specialist's instruction, rendered from its file.

    Args:
        name: The prompt file's name.
        version: A specific version (a retired one is read from ``history/``); None is current.
        vocabulary: Where the style-tag list of the Analyst prompts comes from; ignored
            by the other prompts. The chat agents pass the database's (agents/style_tags,
            GH #220); the seed gives ``ANALYST_INSTRUCTION``.
        genre_tags: The genre list of ``analyst_profile_genres``; ignored by the other
            prompts. The chat agents pass the catalog's (agents/genre_list, GH #334).
    """
    prompt = CHAT_PROMPTS.load(name, version)
    if name == _ANALYST_GENRES_PROMPT:
        return prompt.render(
            style_tags=style_tag_list(vocabulary, indent=_STYLE_TAG_INDENT),
            genre_tags=genre_tag_list(genre_tags, indent=_STYLE_TAG_INDENT),
        )
    if name in _ANALYST_PROMPTS:
        return prompt.render(style_tags=style_tag_list(vocabulary, indent=_STYLE_TAG_INDENT))
    return prompt.render()


def analyst_instruction(
    vocabulary: Vocabulary = SEED_VOCABULARY, *, reader_profile: bool = False, genre_tags: Sequence[str] | None = None
) -> str:
    """The current Analyst prompt file rendered with ``vocabulary``'s approved book tags.

    Args:
        vocabulary: Where the tag list comes from. The chat agents pass the database's
            (agents/style_tags.analyst_instruction); the seed gives ``ANALYST_INSTRUCTION``.
        reader_profile: Render ``analyst_profile``, the text for an Analyst that holds
            ``get_reader_profile`` (``CHAT_READER_PROFILE`` on), instead of ``analyst``.
        genre_tags: With ``reader_profile``, render ``analyst_profile_genres`` with this genre
            list: the text for an Analyst that also names genres (``CHAT_GENRE_SEARCH`` on).

    Returns:
        The instruction text; byte-for-byte ``ANALYST_INSTRUCTION`` (or
        ``ANALYST_PROFILE_INSTRUCTION``) when ``vocabulary``'s book tags are the seed's.

    Raises:
        ValueError: Genres without the reader profile, which no switch position builds.
    """
    if genre_tags is not None:
        if not reader_profile:
            raise ValueError("the Analyst names genres only with the reader profile")
        return render_chat_prompt(_ANALYST_GENRES_PROMPT, vocabulary=vocabulary, genre_tags=genre_tags)
    return render_chat_prompt("analyst_profile" if reader_profile else "analyst", vocabulary=vocabulary)


def analyst_ideas_instruction(
    trope_names: Sequence[str], version: int | None = None, *, with_words: bool = False
) -> str:
    """The instruction of the Analyst that thinks up ideas (``CHAT_IDEAS``, GH #347).

    Args:
        trope_names: The catalog's trope names it may copy (``ideas.names.CatalogNames.listed``).
        version: A specific version of the prompt file; None is the current one.
        with_words: ``analyst_ideas_words``, which also asks for search words for the book sources
            (``CHAT_FINDING_SCOUTS``, GH #360).
    """
    name = "analyst_ideas_words" if with_words else "analyst_ideas"
    return CHAT_PROMPTS.load(name, version).render(trope_names="\n".join(trope_names))


def render_librarian(
    backend: Backend,
    version: int | None = None,
    *,
    genre_search: bool = False,
    ideas: bool = False,
    cycle_critic: bool = False,
) -> str:
    """The Librarian's instruction in one backend's terms.

    Args:
        backend: ``"adk"`` for the web chat, ``"claude"`` for the Claude command-line backend.
        version: A specific version of the file; None is current.
        genre_search: Render ``librarian_genres`` (``CHAT_GENRE_SEARCH`` on), not ``librarian``.
        ideas: Render ``librarian_ideas`` (``CHAT_IDEAS`` on), whatever ``genre_search`` says.
        cycle_critic: With ``ideas``, render ``librarian_ideas_critic`` (``CHAT_CYCLE_CRITIC`` on). Without them it
            counts for nothing, as the switch does.

    Raises:
        ValueError: An unknown backend.
    """
    if backend not in LIBRARIAN_TERMS:
        raise ValueError(f"no Librarian terms for backend {backend!r}; known: {sorted(LIBRARIAN_TERMS)}")
    terms = LIBRARIAN_TERMS[backend]
    if ideas:
        prompt = CHAT_PROMPTS.load("librarian_ideas_critic" if cycle_critic else "librarian_ideas", version)
        # It names no Analyst, and a prompt refuses a value it has no place for.
        return prompt.render(**{term: terms[term] for term in prompt.placeholders()})
    name = "librarian_genres" if genre_search else "librarian"
    return CHAT_PROMPTS.load(name, version).render(**terms)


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


def chat_prompt_versions(
    vocabulary: Vocabulary = SEED_VOCABULARY,
    genre_tags: Sequence[str] = SEED_GENRES,
    trope_names: Sequence[str] | None = None,
) -> dict[str, PromptVersion]:
    """The current chat prompts as the web chat renders them, for a tool to record.

    Args:
        vocabulary: The style tags the Analyst's text lists. The web chat renders the
            database's (agents/style_tags), so a tool recording a run passes the vocabulary of
            the database the run reads; the seed is right only while the database holds it.
        genre_tags: The genres the text of an Analyst that names genres lists. The same holds:
            the web chat renders the database's (agents/genre_list).
        trope_names: The catalog's trope names, which the text of the Analyst that thinks up ideas lists
            (``ideas.names.CatalogNames.listed``). Given, the six texts of the search by way of ideas are listed as well
            (GH #347, GH #360). None: they are not, since that Analyst has no text without the names.

    Keys: ``analyst``, ``analyst_profile``, ``explorer``, ``critic``, ``critic_verdict`` and
    ``librarian`` (the ADK rendering); then ``analyst_profile_genres``, ``critic_genres`` and
    ``librarian_genres``, which take the places of ``analyst_profile``, ``critic`` and
    ``librarian`` when ``CHAT_GENRE_SEARCH`` is on as well. With ``trope_names`` also ``librarian_ideas``,
    ``librarian_ideas_critic``, ``analyst_ideas``, ``analyst_ideas_words``, ``explorer_ideas``, ``critic_ideas`` and ``page_reader`` (the reading helper of GH #56, not yet in the chat). The one-shot pipeline's Critic sends ``critic`` followed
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
        "analyst_profile_genres": analyst_instruction(vocabulary, reader_profile=True, genre_tags=genre_tags),
        "critic_genres": render_chat_prompt("critic_genres"),
        "librarian_genres": render_librarian("adk", genre_search=True),
    }
    if trope_names is not None:
        texts |= {
            "librarian_ideas": render_librarian("adk", ideas=True),
            "librarian_ideas_critic": render_librarian("adk", ideas=True, cycle_critic=True),
            "analyst_ideas": analyst_ideas_instruction(trope_names),
            "analyst_ideas_words": analyst_ideas_instruction(trope_names, with_words=True),
            "explorer_ideas": CHAT_PROMPTS.load("explorer_ideas").render(),
            "critic_ideas": CHAT_PROMPTS.load("critic_ideas").render(),
            "page_reader": CHAT_PROMPTS.load("page_reader").render(),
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
# What the Analyst, the Critic and the Librarian are given with CHAT_GENRE_SEARCH on as well
# (GH #334); the Analyst's is the seeds' rendering, as above.
ANALYST_PROFILE_GENRES_INSTRUCTION = analyst_instruction(reader_profile=True, genre_tags=SEED_GENRES)
CRITIC_GENRES_INSTRUCTION = render_chat_prompt("critic_genres")
ADK_LIBRARIAN_GENRES_INSTRUCTION = render_librarian("adk", genre_search=True)
# What the Librarian is given with CHAT_IDEAS on (GH #347).
ADK_LIBRARIAN_IDEAS_INSTRUCTION = render_librarian("adk", ideas=True)
# And with CHAT_CYCLE_CRITIC on as well (GH #360).
ADK_LIBRARIAN_IDEAS_CRITIC_INSTRUCTION = render_librarian("adk", ideas=True, cycle_critic=True)
