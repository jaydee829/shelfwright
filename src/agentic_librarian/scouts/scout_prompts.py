"""The metadata and web-identification scouts' prompts, rendered from versioned files (GH #14, ADR-096).

Each prompt is one file in ``scouts/prompt_files/`` in the style scout's format (ADR-079):
``version: N`` front matter, then the text used byte for byte, ``{name}`` placeholders filled
here. No catalog row records which version produced it (that would need a migration).
"""

from __future__ import annotations

from agentic_librarian.style_vocab.prompt_store import PromptStore

SCOUT_PROMPTS = PromptStore("agentic_librarian.scouts")

AUDIOBOOK_FACTS = "audiobook_facts"
AUDIOBOOK_FACTS_JSON = "audiobook_facts_json"
TROPES = "tropes"
TROPES_JSON = "tropes_json"
SERIES_ORDER = "series_order"
WEB_IDENTIFY_RESEARCH = "web_identify_research"
WEB_IDENTIFY_RETRY = "web_identify_retry"
WEB_IDENTIFY_EXTRACTION = "web_identify_extraction"


def render(name: str, **values: object) -> str:
    """One scout prompt with its placeholders filled.

    Each value is formatted as the f-strings these prompts used to be formatted it (so a
    ``None`` title still reads ``None``), which keeps every rendering byte-identical to them.

    Raises:
        PromptFileError: No such prompt, or a placeholder without a value or a value without one.
    """
    return SCOUT_PROMPTS.load(name).render(**{key: f"{value}" for key, value in values.items()})
