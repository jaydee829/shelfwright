"""The pure readers of series text (GH #300, ADR-104): no database, no network.

THE KEY (design rule R3). A series name is compared on `series_key`: the name folded as
titles are (`title_match.fold_title`: lower case, Latin accents and punctuation removed, "&"
read as "and", one leading article dropped), then ONE trailing word dropped when it is one of
`KIND_WORDS` and something is left. "The Empyrean" and "Empyrean" are one key; "The First Law"
and "First Law World" are two; "Saga" keeps its only word. The key is stored
(`series.match_key`), so changing this rule means recomputing every stored key.

A key is only ever compared INSIDE one author's books or against one book's own sources
(`compare`, `service`): two authors' series with one name are two series.

POSITIONS are `Decimal` with at most two places (`to_position`), the type of the
`numeric(7,2)` column: 1, 2.5 and 0.1 compare for equality exactly, which a float does not.

Imports of `pitches.title_match` are inside the functions: that module imports
`enrichment.two_phase`, which imports `etl.persist`, which imports this package.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Where a link came from (`work_series.source`).
HARDCOVER = "hardcover"
OPEN_LIBRARY = "open_library"
TITLE_LABEL = "title_label"
OPERATOR = "operator"
LINK_SOURCES = (HARDCOVER, OPEN_LIBRARY, TITLE_LABEL, OPERATOR)

# One of these, as a name's last word, says what kind of thing the series is and not which.
KIND_WORDS = frozenset({"series", "saga", "trilogy", "duology", "quartet", "cycle", "books", "novels"})
# The words one book's own label and Hardcover's series for that book may differ by and
# still agree, at the same place (`compare.find_disputes`; the owner, 2026-12-25). "duet" is
# the one the key keeps. Used ONLY there and in a report-only list: never to rename or merge
# rows, and never to compare two rows' keys (it would join an umbrella with its arc).
AGREEING_KIND_WORDS = frozenset({"duet", "duology", "trilogy", "quartet", "saga", "series"})


def without_kind_word(key: str) -> str:
    """A key less one trailing word of `AGREEING_KIND_WORDS`, when something is left."""
    words = key.split()
    return " ".join(words[:-1]) if len(words) > 1 and words[-1] in AGREEING_KIND_WORDS else key


_PLACES = Decimal("0.01")
# numeric(7,2) holds up to 99999.99.
MAX_POSITION = Decimal("99999.99")
MAX_NAME_CHARS = 300

_RANGE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)\s*$")
_NUMBER = r"(?P<position>\d+(?:\.\d+)?)"
# An edition's free-text series with a position that is marked as one. A bare trailing number
# ("Area 51") is part of the name.
_TEXT_POSITION = (
    # "The Empyrean (#1)", "Ender (5)"
    re.compile(rf"^(?P<name>.+?)\s*\(\s*#?\s*{_NUMBER}\s*\)$"),
    # "The Empyrean #2", "Cradle, Volume 1", "The Stormlight Archive, Book 2.5"
    re.compile(
        rf"^(?P<name>.+?)(?:\s*[,;:]\s*|\s+-+\s+|\s+)(?:#\s*|(?:book|bk\.?|vol\.?|volume|no\.?|number|part)\s*#?\s*){_NUMBER}$",
        re.IGNORECASE,
    ),
    # "Discworld -- 1", "Discworld, 8"
    re.compile(rf"^(?P<name>.+?)\s*(?:[,;]|-{{2,}})\s*{_NUMBER}$"),
)
_SUBJECT_PREFIX = "series:"


@dataclass(frozen=True)
class SeriesLink:
    """One series a book is in, as one source states it.

    Attributes:
        name: The series name as the source writes it.
        key: `series_key(name)`.
        position: Where the book sits; None when the source gives the series only.
        position_end: The last position of a volume that holds several ("1-3"), else None.
        position_text: The position as the source wrote it.
        is_compilation: The source says the volume holds several books of the series.
        source: Who gave the link's PLACE (its position, and its end if it has one):
            `HARDCOVER` or `TITLE_LABEL` for a link read from a source. A series only
            Hardcover lists, with no position, is `HARDCOVER`.
        agreed_with: The second source that settled a disagreement in this link's favour.
        hardcover_series_id: Hardcover's id of the series (its canonical one), when known.
            A link whose place came from the label can still carry it: the id says which
            series, `source` says who gave the place. That holds for a position the label
            won in a vote and for one the label supplied because Hardcover had none.
        main_books_count: Hardcover's count of the series' main books, when known.
    """

    name: str
    key: str
    position: Decimal | None = None
    position_end: Decimal | None = None
    position_text: str | None = None
    is_compilation: bool = False
    source: str = HARDCOVER
    agreed_with: str | None = None
    hardcover_series_id: int | None = None
    main_books_count: int | None = None


@dataclass(frozen=True)
class SeriesClaim:
    """A series Open Library gives for a book: the name's key, and a position when it has one."""

    key: str
    position: Decimal | None = None


def series_key(name: object) -> str:
    """What a series name is compared on (the rule above); "" when it has no letter or digit,
    or when the name or its key is longer than `MAX_NAME_CHARS` (no column holds it)."""
    from agentic_librarian.pitches.title_match import fold_title

    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS:
        return ""
    words = fold_title(name).split()
    if len(words) > 1 and words[-1] in KIND_WORDS:
        words = words[:-1]
    key = " ".join(words)
    # Folding can lengthen a name ("&" becomes "and"); the column holds MAX_NAME_CHARS.
    return key if len(key) <= MAX_NAME_CHARS else ""


def to_position(value: object) -> Decimal | None:
    """A position as the column stores it, or None when `value` is not one: not a number, not
    finite, negative, or too large for `numeric(7,2)`."""
    if isinstance(value, bool) or not isinstance(value, int | float | str | Decimal):
        return None
    try:
        number = Decimal(value.strip() if isinstance(value, str) else str(value))
        if not number.is_finite() or number < 0:
            return None
        # Raises as well: for a number of 27 digits or more.
        number = number.quantize(_PLACES, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None
    return number if number <= MAX_POSITION else None


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def label_links(title: object) -> list[SeriesLink]:
    """The series a title's label names (`title_match.series_label_entries`), typed. Two
    entries that fold to one key are one link, the first."""
    from agentic_librarian.pitches.title_match import series_label_entries

    links: dict[str, SeriesLink] = {}
    for entry in series_label_entries(title):
        key, position = series_key(entry.series), to_position(entry.position)
        if not key or position is None or key in links:
            continue
        end = to_position(entry.position_end) if entry.position_end is not None else None
        if end is not None and end <= position:
            end = None
        links[key] = SeriesLink(
            name=entry.series,
            key=key,
            position=position,
            position_end=end,
            position_text=entry.position + (f"-{entry.position_end}" if entry.position_end else ""),
            is_compilation=end is not None,
            source=TITLE_LABEL,
        )
    return list(links.values())


def hardcover_links(answer: object) -> list[SeriesLink] | None:
    """Hardcover's series links of one book (`HardcoverScout`'s `series_links`), typed.

    Args:
        answer: A list of `{"series_id", "name", "position", "details", "compilation",
            "primary_books_count", ...}`, or anything else when Hardcover gave no answer.

    Returns:
        None for no answer: the scout was not asked, did not find the book, or had to drop
        the series part of its request. Otherwise every usable link, each series once: the
        first link to it, or the first that has a position when that one has none (a book
        can be linked to a series and to its duplicate row). An empty list is a record that
        lists no series, which is NOT "in no series" (Hardcover holds records with none for
        books that are in one).
    """
    if not isinstance(answer, list):
        return None
    links: dict[int, SeriesLink] = {}
    for raw in answer:
        if not isinstance(raw, dict):
            continue
        series_id, name = raw.get("series_id"), raw.get("name")
        if not isinstance(series_id, int) or isinstance(series_id, bool):
            continue
        key = series_key(name)
        if not key:
            continue
        position = to_position(raw.get("position"))
        if series_id in links and (links[series_id].position is not None or position is None):
            continue
        details = raw.get("details") if isinstance(raw.get("details"), str) and raw["details"].strip() else None
        end = None
        if position is not None and details and (found := _RANGE.match(details)):
            first, last = to_position(found[1]), to_position(found[2])
            # Hardcover: a compilation's position is the first book it holds, its details the range.
            if first == position and last is not None and last > position:
                end = last
        links[series_id] = SeriesLink(
            name=name.strip(),
            key=key,
            position=position,
            position_end=end,
            position_text=details.strip() if details and position is not None else None,
            is_compilation=raw.get("compilation") is True or end is not None,
            source=HARDCOVER,
            hardcover_series_id=series_id,
            main_books_count=_count(raw.get("primary_books_count")),
        )
    return list(links.values())


def parse_series_text(text: object) -> tuple[str, Decimal | None] | None:
    """A free-text series as an Open Library edition holds it: the name, and the position when
    the text marks one ("The Empyrean (#1)", "Cradle, Volume 1", "Ender (5)").

    Returns:
        None for a blank or over-long text, a non-string, or one with no name in it.
    """
    if not isinstance(text, str) or len(text) > MAX_NAME_CHARS:
        return None
    text = " ".join(text.split())
    for pattern in _TEXT_POSITION:
        found = pattern.match(text)
        if found is None:
            continue
        name, position = found["name"].strip(" ,;:-"), to_position(found["position"])
        if series_key(name) and position is not None:
            return name, position
    name = text.lstrip("#").strip()
    return (text, None) if series_key(name) and not re.fullmatch(r"#?\s*[\d.]+", text) else None


def _work_claims(record: dict) -> list[SeriesClaim]:
    work = []
    for entry in record.get("work") if isinstance(record.get("work"), list) else []:
        if isinstance(entry, dict) and (key := series_key(entry.get("name"))):
            work.append(SeriesClaim(key, to_position(entry.get("position"))))
    return work


def _answered(record: dict) -> bool:
    """Whether the record says anything about the book's series: the search gave a work link,
    or the editions were fetched. `editions: None` is a failed or skipped editions request,
    which is never read as "no edition names a series"."""
    return bool(_work_claims(record)) or isinstance(record.get("editions"), list)


def _recorded_claims(record: dict) -> list[SeriesClaim]:
    """What Open Library's search and editions say (shapes 1 and 2), the work's link first.
    The editions' text is read when the work has no link, and also when its link gives no
    position (the text may give one)."""
    claims = _work_claims(record)
    if claims and all(claim.position is not None for claim in claims):
        return claims
    for text in record.get("editions") if isinstance(record.get("editions"), list) else []:
        if (parsed := parse_series_text(text)) is not None:
            claims.append(SeriesClaim(series_key(parsed[0]), parsed[1]))
    return claims


def open_library_claims(record: object, subjects: object = None) -> tuple[SeriesClaim, ...] | None:
    """Open Library's series for one book, from its three shapes:

    1. the work's own series link (a name and a position), which the search returns. With a
       position on every link it is the answer on its own;
    2. free text on the book's editions ("The Mistborn Saga #1"), read when the work has no
       link or its link gives no position;
    3. the work's `series:` subjects, which never carry a position. They cost a request, so
       they are fetched only when needed (`subjects_work_key`) and, when given, are added.

    Args:
        record: `OpenLibraryScout`'s `open_library_series` for a record the guard accepted:
            `{"work_key", "work": [{"name", "position"}], "editions": [text] or None}`.
            `editions` is None when the editions request failed or was not sent.
        subjects: The work record's subjects, when they were fetched.

    Returns:
        None when Open Library gave NO ANSWER: there is no accepted record, or the record has
        no work link and its editions were not fetched. Otherwise a tuple, each claim once and
        possibly empty: an empty one says Open Library holds the book and lists no series.
    """
    if not isinstance(record, dict) or not _answered(record):
        return None
    claims = _recorded_claims(record)
    for subject in subjects if isinstance(subjects, list) else []:
        if not isinstance(subject, str) or not subject.strip().casefold().startswith(_SUBJECT_PREFIX):
            continue
        parsed = parse_series_text(subject.strip()[len(_SUBJECT_PREFIX) :])
        if parsed is not None:
            claims.append(SeriesClaim(series_key(parsed[0]), None))
    return tuple(dict.fromkeys(claims))


def subjects_work_key(record: object, keys: object = None) -> str | None:
    """The Open Library work whose subjects are worth one request, or None.

    Args:
        record: `open_library_series`, as for `open_library_claims`.
        keys: The series keys in dispute (the label's series and Hardcover's). The subjects
            are worth fetching when no claim of the record is about one of them: a junk
            edition text ("Painted Edges Paperback") is not Open Library speaking to the
            dispute. With None, any claim at all counts.

    Returns:
        The record's work key; None when a claim already bears on the dispute, when the
        record gave no answer (the source is failing: it is not asked again), or when it
        has no work key.
    """
    if not isinstance(record, dict) or not _answered(record):
        return None
    claims = _recorded_claims(record)
    wanted = set(keys) if isinstance(keys, set | frozenset | list | tuple) else None
    if any(wanted is None or claim.key in wanted for claim in claims):
        return None
    key = record.get("work_key")
    return key if isinstance(key, str) and key.startswith("/works/") else None
