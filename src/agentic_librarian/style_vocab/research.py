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

The prompt texts are files (``prompt_files/research_*.md``, ADR-079); this module fills in
the names. Each research prompt ends with the same fixed answer lines (VERIFIED, SOURCES,
and for a book, author or narrator the identity lines the memory probe asks for too),
because the parsers below read them.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.vocabulary import Entity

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

# The prompt file of each entity's research question. Every research prompt asks for at
# least two searches, one of them for reviews: a model that has confirmed the subject tends
# to stop searching, and naming the review search keeps it going.
RESEARCH_PROMPTS: dict[Entity, str] = {
    Entity.WORK: "research_work",
    Entity.AUTHOR: "research_author",
    Entity.NARRATOR: "research_narrator",
    Entity.EDITION: "research_edition",
}
# Prepended on a retry after the search tool did not fire.
RETRY_SEARCH_PROMPT = "research_retry_search"
# Prepended on a retry after a verified note answered "not found" for every style point. In
# the 2026-12 pilot every such note came from a single identity search ("<title> <author>
# publication date series"); notes whose searches also asked for reviews found evidence.
RETRY_REVIEWS_PROMPT = "research_retry_reviews"

FIRMER_INSTRUCTION = prompt_store.load(RETRY_SEARCH_PROMPT).render()
REVIEWS_INSTRUCTION = prompt_store.load(RETRY_REVIEWS_PROMPT).render()

# A note's style points are bullet lines "- Point: finding". A point the sources did not cover
# reads "not found" (the prompt's own wording); anything else counts as a finding.
_POINT_LINE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+[^:\n]{2,120}:(.*)$", re.MULTILINE)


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
        retry_prompts: The retry instructions (prompt file names) prepended on any of
            those calls, in the order first used; empty when there was no retry.
    """

    text: str
    verified: bool | None = None
    stated_sources: int | None = None
    search_queries: tuple[str, ...] | None = None
    grounding_sources: int | None = None
    facts: IdentityFacts = IdentityFacts()
    attempts: int = 1
    retry_prompts: tuple[str, ...] = ()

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
    return prompt_store.load(RESEARCH_PROMPTS[Entity.WORK]).render(
        title=title, authors=_people(authors), series_line=series_line
    )


def build_author_research_prompt(name: str) -> str:
    """Factual research question about how an author writes, across their books."""
    return prompt_store.load(RESEARCH_PROMPTS[Entity.AUTHOR]).render(name=name)


def build_narrator_research_prompt(name: str) -> str:
    """Factual research question about an audiobook narrator, across several recordings."""
    return prompt_store.load(RESEARCH_PROMPTS[Entity.NARRATOR]).render(name=name)


def build_edition_research_prompt(title: str, authors: Sequence[str], narrators: Sequence[str]) -> str:
    """Factual research question about one specific audiobook recording."""
    return prompt_store.load(RESEARCH_PROMPTS[Entity.EDITION]).render(
        title=title, authors=_people(authors), narrators=_people(narrators)
    )
