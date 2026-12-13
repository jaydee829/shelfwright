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

_YEAR = re.compile(r"^\W*YEAR\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_SERIES = re.compile(r"^\W*SERIES\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_POSITION = re.compile(r"^\W*SERIES_POSITION\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_TITLES = re.compile(r"^\W*KNOWN_(?:WORKS|RECORDINGS)\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_NARRATORS = re.compile(r"^\W*NARRATORS\W*:(.*)$", re.IGNORECASE | re.MULTILINE)
_FOUR_DIGITS = re.compile(r"\b(1[5-9]\d\d|20\d\d)\b")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_NO_SERIES = ("none", "standalone", "stand-alone", "n/a", "no series", "not part of")
_NOT_STATED = ("unknown", "not found", "unsure", "unclear", "?")

# Why a note may not be classified (`ResearchNote.shortfall`). Stored on the scout record,
# where the re-scout tool reads them to pick a re-scout interval.
SEARCH_DID_NOT_FIRE = "search did not fire"
NO_VERDICT_LINE = "no verdict line"
NOT_VERIFIED = "not verified"
NO_SOURCES = "no sources"

# Prepended on a retry after the search tool did not fire.
FIRMER_INSTRUCTION = (
    "IMPORTANT: your previous answer did not use web search. You MUST run web searches for this "
    "request before answering, and answer only from what those searches return.\n\n"
)

# Prepended on a retry after a verified note answered "not found" for every style point. In
# the 2026-12 pilot every such note came from a single identity search ("<title> <author>
# publication date series"); notes whose searches also asked for reviews found evidence.
REVIEWS_INSTRUCTION = (
    "IMPORTANT: your previous answer searched only for publication facts and found nothing about the "
    "writing. This time, search specifically for reviews and reader discussion of it, for example "
    '"<title> <author> review writing style", "<title> review prose pacing" or "<title> point of view", '
    "and report what they say.\n\n"
)

# A model that has confirmed the subject tends to stop searching; naming the review search
# keeps it going.
_SEARCH_PLAN = (
    "Run at least two separate web searches: one to confirm the details below, and at least one for "
    "reviews or reader discussion of {topic} (for example: {example})."
)

# A note's style points are bullet lines "- Point: finding". A point the sources did not cover
# reads "not found" (the prompt's own wording); anything else counts as a finding.
_POINT_LINE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+[^:\n]{2,120}:(.*)$", re.MULTILINE)

WORK_FACT_LINES = """YEAR: the year of first publication, or unknown
SERIES: the series name, or none
SERIES_POSITION: this book's number in the series, or none"""
AUTHOR_FACT_LINES = "KNOWN_WORKS: up to five of their best-known books, as Title (year); Title (year)"
NARRATOR_FACT_LINES = "KNOWN_RECORDINGS: up to five audiobooks they narrated, as Title; Title"

_FOOTER = """End your answer with exactly these lines:
{facts}VERIFIED: true or false
SOURCES: the number of distinct web pages you actually drew on

Write VERIFIED: false if your search did not find this exact {thing}, or found it but found nothing about {aspect}. Do not fill gaps from memory or from what is typical of the genre: where the sources say nothing about a point, write "not found" for that point."""


@dataclass(frozen=True)
class IdentityFacts:
    """Checkable facts about a subject, read from fixed answer lines.

    The research note and the memory probe both end with the same lines, so the two can be
    compared by code instead of by a third model call.

    Attributes:
        year: Year of first publication; None when not given.
        series: Series name; None when the book is standalone OR the line was not given.
        series_stated: True when the SERIES line was given (a name, or an explicit "none").
        position: Number in the series; None when not given.
        titles: (title, year or None) pairs from a KNOWN_WORKS or KNOWN_RECORDINGS line.
        narrators: Names from a NARRATORS line.
    """

    year: int | None = None
    series: str | None = None
    series_stated: bool = False
    position: float | None = None
    titles: tuple[tuple[str, int | None], ...] = ()
    narrators: tuple[str, ...] = ()


def _last_value(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.findall(text)
    return found[-1].strip().strip("*_`").strip() if found else None


def _split_list(value: str | None) -> list[str]:
    return [part.strip().strip("*_`").strip() for part in (value or "").split(";") if part.strip()]


def parse_identity_facts(text: str) -> IdentityFacts:
    """Read YEAR, SERIES, SERIES_POSITION, KNOWN_WORKS / KNOWN_RECORDINGS and NARRATORS lines.

    A repeated line's last occurrence wins. Anything unparseable is simply absent.
    """
    text = text or ""
    year_text = _last_value(_YEAR, text)
    year_match = _FOUR_DIGITS.search(year_text or "")
    series_text = _last_value(_SERIES, text)
    series: str | None = None
    stated = False
    if series_text:
        lowered = series_text.lower()
        if lowered.startswith(_NO_SERIES):
            stated = True
        elif not lowered.startswith(_NOT_STATED):
            stated = True
            series = series_text
    position_match = _NUMBER.search(_last_value(_POSITION, text) or "")
    titles: list[tuple[str, int | None]] = []
    for entry in _split_list(_last_value(_TITLES, text)):
        entry_year = _FOUR_DIGITS.search(entry)
        title = re.sub(r"\s*\(.*?\)\s*$", "", entry).strip()
        if title:
            titles.append((title, int(entry_year.group(1)) if entry_year else None))
    return IdentityFacts(
        year=int(year_match.group(1)) if year_match else None,
        series=series,
        series_stated=stated,
        position=float(position_match.group(0)) if position_match else None,
        titles=tuple(titles),
        narrators=tuple(_split_list(_last_value(_NARRATORS, text))),
    )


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
        facts: Identity facts read from the note's footer lines.
        attempts: How many research calls it took (more than 1 means the search had to be
            demanded again because it did not fire).
    """

    text: str
    verified: bool | None = None
    stated_sources: int | None = None
    search_queries: tuple[str, ...] | None = None
    grounding_sources: int | None = None
    facts: IdentityFacts = IdentityFacts()
    attempts: int = 1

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
    def style_findings(self) -> int | None:
        """How many style points the note answered with something other than "not found".

        None when the note has no point lines to count (an answer in prose): only a note
        that demonstrably answered every point "not found" is researched again.
        """
        values = [value.strip().strip("*_`").strip().lower() for value in _POINT_LINE.findall(self.text)]
        if not values:
            return None
        return sum(1 for value in values if value and not value.startswith(_NOT_STATED))

    @property
    def shortfall(self) -> str | None:
        """Why the note may not be classified, or None when it may."""
        if self.search_fired is False:
            return SEARCH_DID_NOT_FIRE
        if self.verified is None:
            return NO_VERDICT_LINE
        if self.verified is False:
            return NOT_VERIFIED
        if self.source_count <= 0:
            return NO_SOURCES
        return None


def parse_research_note(
    text: str,
    search_queries: Sequence[str] | None = None,
    source_uris: Sequence[str] | None = None,
    attempts: int = 1,
) -> ResearchNote:
    """Read the verdict and source lines out of a research answer.

    Args:
        text: The model's answer.
        search_queries: The provider's record of searches run; None if unreported.
        source_uris: The provider's record of sources used; None if unreported.
        attempts: How many research calls it took to get this answer.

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
        facts=parse_identity_facts(text or ""),
        attempts=attempts,
    )


def _people(names: Sequence[str]) -> str:
    return ", ".join(names) if names else "unknown"


def build_work_research_prompt(title: str, authors: Sequence[str], series: str | None = None) -> str:
    """Factual research question about how one book is written."""
    series_line = f' (series: "{series}")' if series else ""
    return f"""Search the web and report what reviews, publisher copy and reader discussion say about how this book is written.

Book: "{title}" by {_people(authors)}{series_line}

{_SEARCH_PLAN.format(topic="its writing", example=f'"{title} {_people(authors)} review writing style"')}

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

{_FOOTER.format(facts=WORK_FACT_LINES + chr(10), thing="book", aspect="how it is written")}
"""


def build_author_research_prompt(name: str) -> str:
    """Factual research question about how an author writes, across their books."""
    return f"""Search the web and report what reviews, interviews and reader discussion say about how this author writes, across several of their books.

Author: {name}

{_SEARCH_PLAN.format(topic="how they write", example=f'"{name} writing style review"')}

First confirm who this is: name three of their books with publication years.

Then report, with a short line for each, only what the sources say about their usual: point of view and tense; structure; prose; pace; vocabulary; tone; humor (how much, and what kind); dialogue; interior thought; emotional closeness to characters; weight of themes; setting and world detail.

{_FOOTER.format(facts=AUTHOR_FACT_LINES + chr(10), thing="author", aspect="how they write")}
"""


def build_narrator_research_prompt(name: str) -> str:
    """Factual research question about an audiobook narrator, across several recordings."""
    return f"""Search the web and report what listeners and critics say about this audiobook narrator's performances, across several titles.

Narrator: {name}

{_SEARCH_PLAN.format(topic="their narration", example=f'"{name} narrator review"')}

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

{_FOOTER.format(facts=NARRATOR_FACT_LINES + chr(10), thing="narrator", aspect="how they perform")}
"""


def build_edition_research_prompt(title: str, authors: Sequence[str], narrators: Sequence[str]) -> str:
    """Factual research question about one specific audiobook recording."""
    return f"""Search the web and report what listeners and critics say about this specific audiobook recording.

Audiobook: "{title}" by {_people(authors)}, narrated by {_people(narrators)}

{_SEARCH_PLAN.format(topic="this recording", example=f'"{title} audiobook {_people(narrators)} review"')}

Look at the Audible listing and its listener reviews, AudioFile Magazine, Libro.fm, r/audiobooks and similar listener discussion of this recording.

First confirm the recording exists: give its publisher or release year and its narrators.

Then report only what the sources say about:
- Casting: one narrator, narrators splitting sections, narrators each voicing a character throughout, a full cast, or read by the author
- Music or sound effects
- Technical audio quality (noise, edits, levels, mastering). Report this only if reviews say something about it; "not found" otherwise.

{_FOOTER.format(facts="", thing="recording", aspect="how it was cast and produced")}
"""
