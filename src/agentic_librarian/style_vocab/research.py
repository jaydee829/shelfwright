"""Step one of the two-step style scout: a web-researched evidence note.

Why two steps. Asked to pick tags from a list, Gemini never calls its search tool, even
when offered: it answers from memory, and for a book it has never seen it invents confident
tags (found in the 2026-12 trial; two post-training releases were tagged with no search at
all). Asked a factual question about the same book, it searches. So the scout first asks a
factual question (this module) and then classifies ONLY the resulting note
(``prompts.build_classify_prompt``).

The note is trusted only when the search demonstrably happened: ``ResearchNote`` carries
the provider's own record of queries and sources, and ``enough_evidence`` is False when the
tool did not fire, whatever the text claims.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

_VERIFIED = re.compile(r"^\W*VERIFIED\W*:\W*(true|false|yes|no)\b", re.IGNORECASE | re.MULTILINE)
_SOURCES = re.compile(r"^\W*SOURCES\W*:\W*(\d+)", re.IGNORECASE | re.MULTILINE)

_FOOTER = """End your answer with exactly these two lines:
VERIFIED: true or false
SOURCES: the number of distinct web pages you actually drew on

Write VERIFIED: false if your search did not find this exact {thing}, or found it but found nothing about {aspect}. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, write "not found" for that point."""


@dataclass(frozen=True)
class ResearchNote:
    """An evidence note and the proof (or absence of proof) that it came from the web.

    Attributes:
        text: The note as the model wrote it.
        verified: The model's own verdict line; None when it wrote none.
        stated_sources: The source count the model claimed; None when it gave none.
        search_queries: Searches the provider reports the model ran. Empty tuple means the
            tool did not fire. None means the provider cannot report it.
        grounding_sources: Distinct web sources the provider reports; None when unreported.
    """

    text: str
    verified: bool | None = None
    stated_sources: int | None = None
    search_queries: tuple[str, ...] | None = None
    grounding_sources: int | None = None

    @property
    def search_fired(self) -> bool | None:
        """Whether a web search demonstrably ran; None when the provider cannot say."""
        return None if self.search_queries is None else bool(self.search_queries)

    @property
    def source_count(self) -> int:
        """The provider's source count when it reports one, else the model's own claim."""
        if self.grounding_sources is not None:
            return self.grounding_sources
        return self.stated_sources or 0

    @property
    def enough_evidence(self) -> bool:
        """True only when the model verified the subject, sources exist, and no provider
        record says the search did not happen. A missing verdict line counts as unverified."""
        return self.verified is True and self.source_count > 0 and self.search_fired is not False

    @property
    def shortfall(self) -> str | None:
        """Why the note may not be classified, or None when it may."""
        if self.search_fired is False:
            return "search did not fire"
        if self.verified is None:
            return "no verdict line"
        if self.verified is False:
            return "not verified"
        if self.source_count <= 0:
            return "no sources"
        return None


def parse_research_note(
    text: str,
    search_queries: Sequence[str] | None = None,
    source_uris: Sequence[str] | None = None,
) -> ResearchNote:
    """Read the verdict and source lines out of a research answer.

    Args:
        text: The model's answer.
        search_queries: The provider's record of searches run; None if unreported.
        source_uris: The provider's record of sources used; None if unreported.

    Returns:
        The note. When a line is repeated, the last one wins (the footer is the verdict).
    """
    verdicts = _VERIFIED.findall(text or "")
    counts = _SOURCES.findall(text or "")
    return ResearchNote(
        text=(text or "").strip(),
        verified=(verdicts[-1].lower() in {"true", "yes"}) if verdicts else None,
        stated_sources=int(counts[-1]) if counts else None,
        search_queries=None if search_queries is None else tuple(search_queries),
        grounding_sources=None if source_uris is None else len(source_uris),
    )


def _people(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "unknown"


def build_work_research_prompt(title: str, authors: Sequence[str], series: str | None = None) -> str:
    """Factual research question about how one book is written."""
    series_line = f' (series: "{series}")' if series else ""
    return f"""Search the web and report what reviews, publisher copy and reader discussion say about how this book is written.

Book: "{title}" by {_people(authors)}{series_line}

First confirm the book exists: give its publication date and its series (or "standalone").

Then report, with a short line for each, only what the sources say about:
- Point of view and number of viewpoint characters
- Tense
- Structure (timeline, framing, chapter style, documents or letters)
- Prose (plain or ornate, sentence style, imagery)
- Pace
- Vocabulary
- Tone
- Humor (how much, and what kind)
- Dialogue
- How much of the book is the characters' inner thoughts
- Emotional closeness to the characters
- Weight of the themes
- How much setting and world detail is on the page

{_FOOTER.format(thing="book", aspect="how it is written")}
"""


def build_author_research_prompt(name: str) -> str:
    """Factual research question about how an author writes, across their books."""
    return f"""Search the web and report what reviews, interviews and reader discussion say about how this author writes, across several of their books.

Author: {name}

First confirm who this is: name three of their books with publication years.

Then report, with a short line for each, only what the sources say about their usual: point of view and tense; structure; prose; pace; vocabulary; tone; humor (how much, and what kind); dialogue; interior thought; emotional closeness to characters; weight of themes; setting and world detail.

{_FOOTER.format(thing="author", aspect="how they write")}
"""


def build_narrator_research_prompt(name: str) -> str:
    """Factual research question about an audiobook narrator, across several recordings."""
    return f"""Search the web and report what listeners and critics say about this audiobook narrator's performances, across several titles.

Narrator: {name}

Look at Audible listings and listener reviews, AudioFile Magazine reviews, Libro.fm, r/audiobooks and similar listener discussion.

First confirm who this is: name three audiobooks they narrated.

Then report, with a short line for each, only what the sources say about:
- Speed of delivery
- How distinctly they voice different characters
- How they voice characters of another gender
- Accents and dialects (describe the skill, do not just list places)
- Pitch and texture of the voice
- Manner of delivery (understated, theatrical, conversational and so on)
- Whether voices and tone stay consistent across a long book or series. Report this only if reviews say something about it.

{_FOOTER.format(thing="narrator", aspect="how they perform")}
"""


def build_edition_research_prompt(title: str, authors: Sequence[str], narrators: Sequence[str]) -> str:
    """Factual research question about one specific audiobook recording."""
    return f"""Search the web and report what listeners and critics say about this specific audiobook recording.

Audiobook: "{title}" by {_people(authors)}, narrated by {_people(narrators)}

Look at the Audible listing and its listener reviews, AudioFile Magazine, Libro.fm, r/audiobooks and similar listener discussion of this recording.

First confirm the recording exists: give its publisher or release year and its narrators.

Then report only what the sources say about:
- Casting: one narrator, narrators splitting sections, narrators each voicing a character throughout, a full cast, or read by the author
- Music or sound effects
- Technical audio quality (noise, edits, levels, mastering). Report this only if reviews say something about it; "not found" otherwise.

{_FOOTER.format(thing="recording", aspect="how it was cast and produced")}
"""
