"""Is the title the Librarian is using the title of the work id it sent? (ADR-073)

The Librarian turns a work id into something the reader sees: a Save row, a To Read entry,
a Not for me. It also names the book in prose. On 2026-12-11 the two disagreed: the reply
recommended "Cinder" and the tool call carried the id of "Cress (The Lunar Chronicles,
#3)", so the row and, a turn later, the saved book were Cress. The tools now ask for the
title next to the id and refuse when the two are different books.

THE RULE. Both titles are folded (`fold_title`). They match when one of them, folded IN
FULL, equals the other in full or one of the other's short forms. A short form is the title
with a trailing series parenthetical removed, or cut before one of its colons (the
subtitle removed), or both. One side always counts in full, so two titles that only share
a short form ("Mistborn: The Final Empire" / "Mistborn: The Well of Ascension") are
different books.

`match_strength` says how they matched. DIRECT: equal, or equal once a trailing
parenthetical is removed. BY_COLON: only by cutting at a colon, which is also how a series
name in front of a colon looks ("Dune" / "Dune: House Atreides"), so the tools then ask the
catalog whether the given title is another work's own title (mcp.server._rival_work).

RESIDUALS, by design of a title-only check:
- It cannot tell two works with the same title apart (the same title by two authors).
- A BY_COLON match whose other volume is not in the catalog passes: "The Hunger Games:
  Catching Fire" for the id of "The Hunger Games", or "Dune" for "Dune: House Atreides".
  By title alone that is the same shape as "Babel: An Arcane History" for "Babel".
- A refusal names the catalog title, so a model can pass the check by repeating it. The
  check makes the model state which book the id is; it cannot make the reply agree.
- Symbols are dropped: "C++" and "C" fold alike.
- Spelled-out numbers, translations, a re-worded series parenthetical ("Cress (Lunar
  Chronicles Book 3)") and subtitles set off by a dash do not match. That errs toward a
  refusal, which names the catalog title to call again with.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from itertools import islice

from agentic_librarian.enrichment.two_phase import _normalize

NO_MATCH, BY_COLON, DIRECT = 0, 1, 2

# Longer than any real title. A longer one never matches, and the bound keeps the work per
# comparison small whatever a model or a web-derived catalog title contains.
MAX_TITLE_CHARS = 500
_MAX_CUTS = 4  # colons and trailing bracket groups looked at per title

_APOSTROPHES = str.maketrans("", "", "'’‘`ʼ′")
_ARTICLES = ("the ", "a ", "an ")
# A trailing "(Series, #3)" or "[Series 3]", allowing punctuation after it.
_TRAILING_BRACKET = re.compile(r"\s*[(\[][^()\[\]]*[)\]][\s.,;!]*$")


def _compat(text: object) -> str:
    """Compatibility-composed text: a full-width colon becomes ':', a ligature its letters."""
    return unicodedata.normalize("NFKC", text if isinstance(text, str) else "")


def _fold_char(ch: str) -> str:
    """One character of a folded title. An accented Latin letter becomes its base letter.
    Letters, digits and marks of other scripts are kept as they are: there a mark is part
    of the word (Japanese voicing, Devanagari vowels), not decoration."""
    base = unicodedata.normalize("NFKD", ch)[0]
    if base.isascii() and base.isalpha():
        return base
    return ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " "


def fold_title(text: object) -> str:
    """A title reduced to what identifies it: the repo's `_normalize` (lowercase, collapsed
    whitespace) after dropping Latin accents, apostrophes, punctuation and one leading
    English article, with '&' read as 'and'.

    Returns:
        The folded title; "" for a non-string or a title with no letter or digit.
    """
    chars = _compat(text).replace("&", " and ").translate(_APOSTROPHES)
    folded = _normalize("".join(_fold_char(ch) for ch in chars).casefold())
    for article in _ARTICLES:
        if folded.startswith(article):
            return folded[len(article) :]
    return folded


def _without_brackets(form: str) -> list[str]:
    """`form` with one, two, ... trailing bracket groups removed."""
    out = []
    for _ in range(_MAX_CUTS):
        shorter = _TRAILING_BRACKET.sub("", form)
        if shorter == form:
            break
        out.append(shorter)
        form = shorter
    return out


def _forms(title: object, *, colons: bool) -> set[str]:
    """The folded title and its folded short forms: without trailing series parentheticals
    and, with `colons`, cut before each of its first few colons (and both)."""
    full = _compat(title)
    raw = [full, *_without_brackets(full)]
    if colons:
        for form in list(raw):
            for cut in islice(re.finditer(":", form), _MAX_CUTS):
                head = form[: cut.start()]
                raw.extend([head, *_without_brackets(head)])
    return {folded for folded in (fold_title(form) for form in raw) if folded}


def match_strength(given: object, catalog: object) -> int:
    """How `given` (the title the Librarian is using) names the work whose catalog title is
    `catalog`: DIRECT, BY_COLON or NO_MATCH. See the module docstring.

    Args:
        given: The title the model sent.
        catalog: The work's title in the catalog.

    Returns:
        NO_MATCH for a blank, non-string or over-long title on either side.
    """
    if not isinstance(given, str) or not isinstance(catalog, str):
        return NO_MATCH
    if len(given) > MAX_TITLE_CHARS or len(catalog) > MAX_TITLE_CHARS:
        return NO_MATCH
    given_full, catalog_full = fold_title(given), fold_title(catalog)
    if not given_full or not catalog_full:
        # A title made only of symbols folds to nothing: it can match only itself.
        return DIRECT if given.strip() and _normalize(given) == _normalize(catalog) else NO_MATCH
    for colons, strength in ((False, DIRECT), (True, BY_COLON)):
        if given_full in _forms(catalog, colons=colons) or catalog_full in _forms(given, colons=colons):
            return strength
    return NO_MATCH


def names_title(texts: Iterable[object], catalog: object) -> bool:
    """Whether any of `texts` (what the reader wrote) contains the title `catalog` as whole
    words, both folded (`fold_title`). The title counts in full or without its trailing
    series parentheticals, never cut at a colon: the part before a colon is often the series
    name, and naming a series is not naming the book (GH #282).

    Args:
        texts: The reader's messages. Non-strings are skipped.
        catalog: The work's title in the catalog.

    Returns:
        False for a title that folds to nothing or is over-long.
    """
    if not isinstance(catalog, str) or len(catalog) > MAX_TITLE_CHARS:
        return False
    forms = _forms(catalog, colons=False)
    if not forms:
        return False
    for text in texts:
        if not isinstance(text, str):
            continue
        folded = f" {fold_title(text)} "
        if any(f" {form} " in folded for form in forms):
            return True
    return False


def titles_match(given: object, catalog: object) -> bool:
    """Whether `given` names the work titled `catalog` at all (`match_strength`)."""
    return match_strength(given, catalog) != NO_MATCH
