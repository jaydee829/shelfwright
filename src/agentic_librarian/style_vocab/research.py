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
the names. Two answer formats, both read here (ADR-080):

* Version 2 (current) asks for one JSON object: the verdict, the source count, the identity
  facts the memory probe also asks for, and every style point with a found / not_found
  status, a finding and the pages it came from. Requested in the prompt, not enforced: the
  API's JSON mode cannot be combined with the search tool on Gemini 2.5, so the answer is
  read tolerantly (fences, surrounding prose) and validated (``ResearchAnswer``).
* Version 1 ended with fixed answer lines (VERIFIED, SOURCES, the identity lines) and
  listed style points as "- Point: finding" bullets. Prod stores such notes and they are
  re-read, so an answer that is not a valid JSON research answer goes to the line parser,
  unchanged.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from agentic_librarian.core.llm_json import json_payload
from agentic_librarian.style_vocab import prompt_store
from agentic_librarian.style_vocab.vocabulary import Entity

_VERIFIED = re.compile(r"^\W*VERIFIED\W*:\W*(true|false|yes|no)\b", re.IGNORECASE | re.MULTILINE)
_VERDICT_WORD = re.compile(r"^\W*(true|false|yes|no)\b", re.IGNORECASE)
_COUNT = re.compile(r"^\W*(\d+)")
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
    """Checkable facts about a subject, read from fixed answer lines or a JSON answer.

    The memory probe ends with the same lines the line-format research note did, and the
    JSON research answer has a key for each, so the two can be compared by code instead of
    by a third model call.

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


def _clean(value: str) -> str:
    return value.strip().strip("*_`").strip()


def _last_value(pattern: re.Pattern[str], text: str) -> str | None:
    found = pattern.findall(text)
    return _clean(found[-1]) if found else None


def _split_list(value: str | None) -> list[str]:
    return [_clean(part) for part in (value or "").split(";") if part.strip()]


# The value readers below are shared by the line parser and the JSON answer, so the same
# fact reads the same in either format: the memory gate compares facts across them.


def _year_of(value: object) -> int | None:
    match = _FOUR_DIGITS.search("" if value is None else str(value))
    return int(match.group(1)) if match else None


def _position_of(value: object) -> float | None:
    match = _NUMBER.search("" if value is None or isinstance(value, bool) else str(value))
    return float(match.group(0)) if match else None


def _series_of(value: str | None) -> tuple[str | None, bool]:
    """(series name or None, whether the answer stated one: a name or an explicit "none")."""
    if not value:
        return None, False
    lowered = value.lower()
    if lowered.startswith(_NO_SERIES):
        return None, True
    if lowered.startswith(_NOT_STATED):
        return None, False
    return value, True


def _title_entry(entry: str) -> tuple[str, int | None] | None:
    """`Title (year)` or `Title` as (title, year or None); None when no title is left."""
    entry = _clean(entry)
    title = re.sub(r"\s*\(.*?\)\s*$", "", entry).strip()
    return (title, _year_of(entry)) if title else None


def parse_identity_facts(text: str) -> IdentityFacts:
    """Read YEAR, SERIES, SERIES_POSITION, KNOWN_WORKS / KNOWN_RECORDINGS and NARRATORS lines.

    A repeated line's last occurrence wins. Anything unparseable is simply absent.
    """
    text = text or ""
    series, stated = _series_of(_last_value(_SERIES, text))
    titles = [entry for entry in map(_title_entry, _split_list(_last_value(_TITLES, text))) if entry]
    return IdentityFacts(
        year=_year_of(_last_value(_YEAR, text)),
        series=series,
        series_stated=stated,
        position=_position_of(_last_value(_POSITION, text)),
        titles=tuple(titles),
        narrators=tuple(_split_list(_last_value(_NARRATORS, text))),
    )


def _answers(finding: str) -> bool:
    """Whether a point's text says something: anything but empty, "not found", "unknown"..."""
    value = _clean(finding).lower()
    return bool(value) and not value.startswith(_NOT_STATED)


# --- the JSON answer (research prompt version 2) ---

FOUND = "found"
NOT_FOUND = "not_found"
# The identity facts a JSON answer can carry; each entity's prompt asks for its own.
IDENTITY_KEYS = ("year", "series", "series_position", "known_works", "known_recordings", "narrators")


def _strings(value: object) -> list[str]:
    items = value if isinstance(value, list) else [] if value is None else [value]
    return [_clean(str(item)) for item in items if item is not None and _clean(str(item))]


class StylePoint(BaseModel):
    """One style point of a JSON research answer.

    Lenient where a model's wording varies ("Not Found", "not-found"), strict about what
    counts: only status ``found`` with a finding that says something is a finding. A status
    outside found / not_found reads as not_found.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    point: str
    status: Literal["found", "not_found"] = NOT_FOUND
    finding: str = ""
    sources: list[str] = Field(default_factory=list)

    @field_validator("status", mode="before")
    @classmethod
    def _status(cls, value: object) -> str:
        word = re.sub(r"[\s-]+", "_", str(value or "").strip().lower())
        return word if word in (FOUND, NOT_FOUND) else NOT_FOUND

    @field_validator("finding", mode="before")
    @classmethod
    def _finding(cls, value: object) -> str:
        return "" if value is None else " ".join(str(value).split())

    @field_validator("sources", mode="before")
    @classmethod
    def _sources(cls, value: object) -> list[str]:
        return _strings(value)

    @property
    def answered(self) -> bool:
        """Found, and the finding says something."""
        return self.status == FOUND and _answers(self.finding)


class KnownTitle(BaseModel):
    """A title the answer names to identify an author or a narrator."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    title: str
    year: int | None = None


def _known_title(item: object) -> KnownTitle | None:
    if isinstance(item, dict):
        entry = _title_entry(str(item.get("title") or ""))
        if entry is None:
            return None
        year = _year_of(item.get("year"))
        return KnownTitle(title=entry[0], year=entry[1] if year is None else year)
    entry = _title_entry("" if item is None else str(item))
    return KnownTitle(title=entry[0], year=entry[1]) if entry else None


class ResearchAnswer(BaseModel):
    """A research answer in the JSON format of research prompt version 2.

    Every field is optional so a partial answer still reads; what is missing is absent, as
    a missing line is in the line format. Values are read with the line parser's own rules
    (a four-digit year, "none" versus "unknown" for a series...), so the same facts give the
    same ``IdentityFacts`` in either format.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    verified: bool | None = None
    source_count: int | None = None
    year: int | None = None
    series: str | None = None
    series_position: float | None = None
    known_works: list[KnownTitle] = Field(default_factory=list)
    known_recordings: list[KnownTitle] = Field(default_factory=list)
    narrators: list[str] = Field(default_factory=list)
    style_points: list[StylePoint] = Field(default_factory=list)

    @field_validator("verified", mode="before")
    @classmethod
    def _verified(cls, value: object) -> bool | None:
        if isinstance(value, bool):
            return value
        match = _VERDICT_WORD.match("" if value is None else str(value))
        return match.group(1).lower() in {"true", "yes"} if match else None

    @field_validator("source_count", mode="before")
    @classmethod
    def _source_count(cls, value: object) -> int | None:
        match = None if value is None or isinstance(value, bool) else _COUNT.match(str(value))
        return int(match.group(1)) if match else None

    @field_validator("year", mode="before")
    @classmethod
    def _year(cls, value: object) -> int | None:
        return _year_of(value)

    @field_validator("series", mode="before")
    @classmethod
    def _series(cls, value: object) -> str | None:
        return None if value is None else (_clean(str(value)) or None)

    @field_validator("series_position", mode="before")
    @classmethod
    def _position(cls, value: object) -> float | None:
        return _position_of(value)

    @field_validator("known_works", "known_recordings", mode="before")
    @classmethod
    def _titles(cls, value: object) -> list[KnownTitle]:
        items = value if isinstance(value, list) else _split_list(value) if isinstance(value, str) else []
        return [title for title in map(_known_title, items) if title is not None]

    @field_validator("narrators", mode="before")
    @classmethod
    def _narrators(cls, value: object) -> list[str]:
        return _split_list(value) if isinstance(value, str) else _strings(value)

    def facts(self) -> IdentityFacts:
        """The identity facts, as the line parser reads the same values."""
        series, stated = _series_of(self.series)
        titles = self.known_works or self.known_recordings
        return IdentityFacts(
            year=self.year,
            series=series,
            series_stated=stated,
            position=self.series_position,
            titles=tuple((t.title, t.year) for t in titles),
            narrators=tuple(self.narrators),
        )

    def render(self) -> str:
        """The answer as a version 1 line-format note, which is what the classifier and the
        memory gate's title search read. Only keys the answer gave are rendered. Per-point
        source addresses are left out: the classifier tags findings, not pages."""
        points = [f"- {p.point}: {p.finding if p.answered else 'not found'}" for p in self.style_points]
        given = self.model_fields_set
        lines = []
        if "year" in given:
            lines.append(f"YEAR: {'unknown' if self.year is None else self.year}")
        if "series" in given:
            lines.append(f"SERIES: {self.series or 'unknown'}")
        if "series_position" in given:
            position = self.series_position
            lines.append(f"SERIES_POSITION: {'none' if position is None else f'{position:g}'}")
        for key, titles in (("KNOWN_WORKS", self.known_works), ("KNOWN_RECORDINGS", self.known_recordings)):
            if titles:
                entries = (t.title if t.year is None else f"{t.title} ({t.year})" for t in titles)
                lines.append(f"{key}: " + "; ".join(entries))
        if self.narrators:
            lines.append("NARRATORS: " + "; ".join(self.narrators))
        if self.verified is not None:
            lines.append(f"VERIFIED: {'true' if self.verified else 'false'}")
        if self.source_count is not None:
            lines.append(f"SOURCES: {self.source_count}")
        return "\n\n".join(part for part in ("\n".join(points), "\n".join(lines)) if part)


def parse_json_answer(text: str) -> ResearchAnswer | None:
    """The answer's JSON research object, or None when it has none.

    None when no JSON object can be read (fences and surrounding prose are tolerated), when
    the object has neither a "verified" nor a "style_points" key (a stray object inside a
    line-format note), or when it does not fit the schema.
    """
    try:
        data: Any = json.loads(json_payload(text or ""))
    except ValueError:
        return None
    if not isinstance(data, dict) or not {"verified", "style_points"} & data.keys():
        return None
    try:
        return ResearchAnswer.model_validate(data)
    except ValidationError:
        return None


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
        facts: Identity facts read from the note's footer lines or its JSON.
        attempts: How many research calls it took (more than 1 means the search had to be
            demanded again because it did not fire).
        retry_prompts: The retry instructions (prompt file names) prepended on any of
            those calls, in the order first used; empty when there was no retry.
        answer: The validated JSON answer; None for a line-format or unreadable answer.
    """

    text: str
    verified: bool | None = None
    stated_sources: int | None = None
    search_queries: tuple[str, ...] | None = None
    grounding_sources: int | None = None
    facts: IdentityFacts = IdentityFacts()
    attempts: int = 1
    retry_prompts: tuple[str, ...] = ()
    answer: ResearchAnswer | None = None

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

        A JSON answer counts its points with status found and a finding that says something.
        None when there is nothing to count (a JSON answer with no style points, or an answer
        with no point lines: prose, or JSON that could not be read): only a note that
        demonstrably answered every point "not found" is researched again.
        """
        if self.answer is not None:
            points = self.answer.style_points
            return sum(point.answered for point in points) if points else None
        values = _POINT_LINE.findall(self.text)
        if not values:
            return None
        return sum(1 for value in values if _answers(value))

    @property
    def evidence_text(self) -> str:
        """The note as the classifier and the memory gate read it: a line-format note as
        stored, a JSON answer rendered in the line format (``ResearchAnswer.render``)."""
        return self.text if self.answer is None else self.answer.render()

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
    """Read the verdict, the source count and the identity facts out of a research answer.

    A JSON research answer (version 2) is read first. Anything else, including JSON that
    cannot be read, goes to the line parser (version 1) exactly as before JSON prompts.
    Either way the grounding record is the provider's, never the model's.

    Args:
        text: The model's answer.
        search_queries: The provider's record of searches run; None if unreported.
        source_uris: The provider's record of sources used; None if unreported.
        attempts: How many research calls it took to get this answer.

    Returns:
        The note. When a line is repeated, the last one wins (the footer is the verdict).
    """
    queries = None if search_queries is None else tuple(search_queries)
    grounding_sources = None if source_uris is None else len(source_uris)
    answer = parse_json_answer(text)
    if answer is not None:
        return ResearchNote(
            text=(text or "").strip(),
            verified=answer.verified,
            stated_sources=answer.source_count,
            search_queries=queries,
            grounding_sources=grounding_sources,
            facts=answer.facts(),
            attempts=attempts,
            answer=answer,
        )
    verdicts = _VERIFIED.findall(text or "")
    counts = _SOURCES.findall(text or "")
    return ResearchNote(
        text=(text or "").strip(),
        verified=(verdicts[-1].lower() in {"true", "yes"}) if verdicts else None,
        stated_sources=int(counts[-1]) if counts else None,
        search_queries=queries,
        grounding_sources=grounding_sources,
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
