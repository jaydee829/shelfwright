"""Name rules for the author-credit repair (GH #203; ADR-082). Pure functions, no database.

Two questions are asked of author names, and both answers are only a shortlist: the planner
(`etl/author_credit_repair.py`) acts on one only when the catalog agrees structurally.

**Is this row several people's credits joined into one?** (`credit_shape`) The text is split
on ", ", " & " and " and " (whitespace on both sides of "&" and "and", so "Sandy Andrews" and
"A&W" are one name). Then, before anything is called combined:

* a name suffix after a comma is glued back to the name before it ("Martin Luther King, Jr.");
* a name holding an organization word ("Royston and District Local History Society",
  "Simon & Schuster Audio") is an ORGANIZATION and never split;
* one comma and no "&"/"and", where the two sides are not both full names, is LAST_FIRST:
  "Ware, Ruth" and "Le Guin, Ursula K." are one person. This mirrors the import parser's
  rule (`imports/parsing._primary_author`), which is what fixed new rows in #142;
* "Casualfarmer, CasualFarmer" (every part the same name) is COMBINED and `duplicated`.

A COMBINED shape is not yet a combined credit: the planner also requires every part to name
an existing author row (or, for a duplicated credit, plans the one real name). A bare
"contains a comma" test would split real names; requiring the parts to exist is the
structural distinguisher (CLAUDE.md rule 7).

**Are these two names on one work the same person?** (`near_duplicate`) Names are folded
(case, accents, periods, apostrophes, hyphens) and compared word by word:

* ``punctuation``: equal once folded ("J.R.R. Tolkien" / "J. R. R. Tolkien");
* ``initials``: the same full words in the same order, at least two of them, and one name's
  initials a subsequence of the other's ("Edward Robertson" / "Edward W. Robertson");
* ``word_order``: the same words in another order ("Robertson, Edward" / "Edward Robertson");
* ``spelling``: the same number of words, one of them different by one edit (two for words
  of nine letters or more), both at least five letters and starting with the same letter
  ("Grabrielle Zevin" / "Gabrielle Zevin").

Deliberately left alone: different suffixes ("King" / "King Jr.": another generation),
different initials ("Edward W." / "Edward Q."), an initial against a full given name
("E. Robertson" / "Edward Robertson"), short given names one letter apart ("Ann" / "Anne",
"Jane" / "John"), one-word names, and different first letters ("Mason" / "Jason"). The
planner only asks this of two rows linked to the SAME work, where two different people with
near-identical names are rare; the operator still reviews every pair.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

SINGLE = "single"
COMBINED = "combined"
LAST_FIRST = "last_first"
ORGANIZATION = "organization"

PUNCTUATION = "punctuation"
INITIALS = "initials"
WORD_ORDER = "word_order"
SPELLING = "spelling"

# Commas, or "&" / "and" standing as a word with whitespace on both sides.
_SEPARATOR = re.compile(r"(,|\s+&\s+|\s+and\s+)", re.IGNORECASE)
_INITIAL = re.compile(r"^[^\W\d_]\.?$")

# Compared after removing periods and folding case.
SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "phd", "md", "esq", "dds", "dphil"})

# A name containing one of these words is an organization: never split, never merged.
ORGANIZATION_WORDS = frozenset(
    {
        "agency",
        "archive",
        "archives",
        "association",
        "audio",
        "board",
        "books",
        "brothers",
        "center",
        "centre",
        "church",
        "classics",
        "club",
        "co",
        "college",
        "comics",
        "committee",
        "company",
        "corp",
        "corporation",
        "council",
        "department",
        "district",
        "editions",
        "editors",
        "entertainment",
        "foundation",
        "games",
        "group",
        "guild",
        "inc",
        "institute",
        "library",
        "llc",
        "ltd",
        "magazine",
        "media",
        "ministry",
        "museum",
        "office",
        "partners",
        "press",
        "productions",
        "publications",
        "publishers",
        "publishing",
        "school",
        "society",
        "sons",
        "staff",
        "studio",
        "studios",
        "team",
        "trust",
        "university",
    }
)


@dataclass(frozen=True)
class CreditShape:
    """What a name's text says about how many credits it holds.

    Attributes:
        kind: SINGLE, COMBINED, LAST_FIRST or ORGANIZATION.
        parts: For COMBINED, each credit as written; empty otherwise.
        duplicated: For COMBINED, every part is the same name (case and spacing aside).
    """

    kind: str
    parts: tuple[str, ...] = ()
    duplicated: bool = False


def name_key(name: str | None) -> str:
    """The key two author names collide on: whitespace collapsed, case folded.

    The same fold `contributor_dedup.norm_name` uses; `uq_authors_name_lower` makes two
    rows with one key impossible.
    """
    return " ".join((name or "").split()).casefold()


def _words(text: str) -> list[str]:
    return [word for word in re.split(r"\s+", text.strip()) if word]


def _plain(word: str) -> str:
    return word.replace(".", "").casefold()


def full_name_shaped(segment: str) -> bool:
    """Two or more words, the last not a bare initial ("Candice Fox", not "Ursula K.").

    A trailing suffix is not counted: "Harry Connick, Jr." is a full name, "Jr." is not.
    """
    words = [word.rstrip(",") for word in _words(segment)]
    while words and _plain(words[-1]) in SUFFIXES:
        words.pop()
    return len(words) >= 2 and not _INITIAL.match(words[-1])


def _is_organization(text: str) -> bool:
    return any(re.sub(r"[^\w]", "", word).casefold() in ORGANIZATION_WORDS for word in _words(text))


def credit_shape(name: str | None) -> CreditShape:
    """Classify a name's text. See the module docstring for the rules.

    Args:
        name: An author row's name.

    Returns:
        The shape; `parts` is filled only for COMBINED.
    """
    text = " ".join((name or "").split())
    pieces = _SEPARATOR.split(text)
    # pieces alternates segment, separator, segment, ...
    segments: list[str] = []
    separators: list[str] = []
    for index, piece in enumerate(pieces):
        if index % 2:
            separators.append(piece.strip().casefold())
            continue
        segment = piece.strip()
        if segments and separators and separators[-1] == "," and _plain(segment) in SUFFIXES:
            segments[-1] = f"{segments[-1]}, {segment}"
            separators.pop()
            continue
        segments.append(segment)
    kept = [(segment, separators[index - 1] if index else None) for index, segment in enumerate(segments)]
    parts = [segment for segment, _sep in kept if segment]
    if len(parts) < 2:
        return CreditShape(SINGLE)
    if _is_organization(text):
        return CreditShape(ORGANIZATION)
    used = {sep for segment, sep in kept[1:] if segment and sep is not None}
    duplicated = len({name_key(part) for part in parts}) == 1
    if not duplicated and used == {","} and len(parts) == 2 and not all(full_name_shaped(p) for p in parts):
        return CreditShape(LAST_FIRST)
    return CreditShape(COMBINED, tuple(parts), duplicated)


def well_formed(name: str) -> bool:
    """Whether a name is fit to display: not ALL CAPS, and spaced with single plain spaces.

    Used only to pick between variants of one person's name ("H. G. PARRY" / "H.G. Parry",
    "Scarlett St.  Clair" / "Scarlett St Clair"). Accents and lower case are not judged:
    "Hernan Diaz" is how his books print it, and "bell hooks" is a choice.
    """
    letters = [ch for ch in name if ch.isalpha()]
    all_caps = len(letters) >= 2 and all(ch.isupper() for ch in letters)
    # str.split() breaks on every Unicode space (tab, no-break space), so any spacing other
    # than single plain spaces between words makes the rejoined text differ.
    return not all_caps and name == " ".join(name.split())


def _fold_words(name: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()
    text = re.sub(r"['’]", "", text)
    text = re.sub(r"[.,\-‐-―]", " ", text)
    return [word for word in text.split() if word]


def edit_distance(a: str, b: str) -> int:
    """Edits (insert, delete, substitute, swap two neighbours) that turn ``a`` into ``b``."""
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[len(a)][len(b)]


def _subsequence(short: list[str], long: list[str]) -> bool:
    remaining = iter(long)
    return all(item in remaining for item in short)


def _spelling_variant(a: str, b: str) -> bool:
    if len(a) < 5 or len(b) < 5 or a[0] != b[0]:
        return False
    allowed = 2 if min(len(a), len(b)) >= 9 else 1
    return edit_distance(a, b) <= allowed


def near_duplicate(a: str, b: str) -> str | None:
    """Whether two names read as one person. See the module docstring for the rules.

    Returns:
        PUNCTUATION, INITIALS, WORD_ORDER or SPELLING; None when they do not.
    """
    words_a, words_b = _fold_words(a), _fold_words(b)
    if not words_a or not words_b:
        return None
    if {w for w in words_a if w in SUFFIXES} != {w for w in words_b if w in SUFFIXES}:
        return None
    if words_a == words_b:
        return PUNCTUATION
    core_a = [w for w in words_a if len(w) > 1]
    core_b = [w for w in words_b if len(w) > 1]
    initials_a = [w for w in words_a if len(w) == 1]
    initials_b = [w for w in words_b if len(w) == 1]
    if core_a == core_b and len(core_a) >= 2:
        shorter, longer = sorted((initials_a, initials_b), key=len)
        return INITIALS if _subsequence(shorter, longer) else None
    if len(words_a) >= 2 and sorted(words_a) == sorted(words_b):
        return WORD_ORDER
    if len(words_a) == len(words_b) >= 2:
        differing = [(x, y) for x, y in zip(words_a, words_b, strict=True) if x != y]
        if len(differing) == 1 and _spelling_variant(*differing[0]):
            return SPELLING
    return None
