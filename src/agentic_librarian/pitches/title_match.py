"""Is the title the Librarian is using the title of the work id it sent? (ADR-073)

The Librarian turns a work id into something the reader sees: a Save row, a To Read entry.
It also names the book in prose. On 2026-12-11 the two disagreed: the reply recommended
"Cinder" and the tool call carried the id of "Cress (The Lunar Chronicles, #3)", so the row
and, a turn later, the saved book were Cress. The tools now ask for the title next to the
id and refuse when `titles_match` says they are different books.

THE RULE. Both titles are folded (`fold_title`). They match when one of them, folded IN
FULL, equals the other in full or one of the other's short forms. A short form is the title
with a trailing series parenthetical removed, or cut before one of its colons (the
subtitle removed), or both. One side always counts in full, so two titles that only share a short form
("Mistborn: The Final Empire" / "Mistborn: The Well of Ascension") are different books.

RESIDUALS, by design of a title-only check:
- It cannot tell two works with the same title apart (the same title by two authors).
- A series name used as the part before a colon passes for any volume titled that way
  ("The Lord of the Rings" matches "The Lord of the Rings: The Two Towers").
- A refusal names the catalog title, so a model can pass the check by repeating it. The
  check makes the model state which book the id is; it cannot make the reply agree.
- Spelled-out numbers, translations and subtitles set off by a dash do not match. That
  errs toward a refusal, which names the catalog title to call again with.
"""

from __future__ import annotations

import re
import unicodedata

from agentic_librarian.enrichment.two_phase import _normalize

_APOSTROPHES = str.maketrans("", "", "'’‘`ʼ′")
_ARTICLES = ("the ", "a ", "an ")
# A trailing "(Series, #3)" or "[Series 3]". Only the last bracket group, with nothing after it.
_TRAILING_BRACKET = re.compile(r"\s*[(\[][^()\[\]]*[)\]]\s*$")


def _compat(text: object) -> str:
    """Compatibility-decomposed text: a full-width colon becomes ':', 'é' becomes 'e' plus
    a combining mark (dropped by `fold_title`)."""
    return unicodedata.normalize("NFKD", text if isinstance(text, str) else "")


def fold_title(text: object) -> str:
    """A title reduced to what identifies it: the repo's `_normalize` (lowercase, collapsed
    whitespace) after dropping accents, apostrophes, punctuation and one leading English
    article, with '&' read as 'and'. Letters and digits of every script are kept.

    Returns:
        The folded title; "" for a non-string or a title with no letter or digit.
    """
    chars = "".join(ch for ch in _compat(text) if not unicodedata.combining(ch))
    chars = chars.replace("&", " and ").translate(_APOSTROPHES).casefold()
    folded = _normalize("".join(ch if ch.isalnum() else " " for ch in chars))
    for article in _ARTICLES:
        if folded.startswith(article):
            return folded[len(article) :]
    return folded


def _forms(title: object) -> set[str]:
    """The folded title and its folded short forms: without a trailing series
    parenthetical, cut before any of its colons, and both."""
    pending = [_compat(title)]
    raw: set[str] = set()
    while pending:
        form = pending.pop()
        if form in raw:
            continue
        raw.add(form)
        pending.append(_TRAILING_BRACKET.sub("", form))
        pending.extend(form[: m.start()] for m in re.finditer(":", form))
    return {folded for folded in (fold_title(form) for form in raw) if folded}


def titles_match(given: object, catalog: object) -> bool:
    """Whether `given` (the title the Librarian is using) names the work whose catalog
    title is `catalog`. See the module docstring for the rule and what it cannot see.

    Args:
        given: The title the model sent.
        catalog: The work's title in the catalog.

    Returns:
        False for a blank or non-string title on either side.
    """
    if not isinstance(given, str) or not isinstance(catalog, str):
        return False
    given_full, catalog_full = fold_title(given), fold_title(catalog)
    if not given_full or not catalog_full:
        # A title made only of symbols folds to nothing: it can match only itself.
        return bool(given.strip()) and _normalize(given) == _normalize(catalog)
    return given_full in _forms(catalog) or catalog_full in _forms(given)
