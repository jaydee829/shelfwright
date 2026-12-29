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
from collections import Counter
from collections.abc import Iterable
from itertools import chain, islice, permutations, product
from typing import NamedTuple

from agentic_librarian.core.titles import INVISIBLE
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
    of the word (Japanese voicing, Devanagari vowels), not decoration. A zero-width space and a
    byte-order mark are nothing (`core.titles`): a new book is stored without them, so the title
    asked for must fold to the title stored, also where one stands inside a word."""
    if ch in INVISIBLE:
        return ""
    base = unicodedata.normalize("NFKD", ch)[0]
    if base.isascii() and base.isalpha():
        return base
    return ch if ch.isalnum() or unicodedata.category(ch).startswith("M") else " "


def _fold(text: object, *, strip_article: bool) -> str:
    chars = _compat(text).replace("&", " and ").translate(_APOSTROPHES)
    folded = _normalize("".join(_fold_char(ch) for ch in chars).casefold())
    if strip_article:
        for article in _ARTICLES:
            if folded.startswith(article):
                return folded[len(article) :]
    return folded


def fold_title(text: object) -> str:
    """A title reduced to what identifies it: the repo's `_normalize` (lowercase, collapsed
    whitespace) after dropping Latin accents, apostrophes, punctuation and one leading
    English article, with '&' read as 'and'.

    Returns:
        The folded title; "" for a non-string or a title with no letter or digit.
    """
    return _fold(text, strip_article=True)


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


# A Goodreads-style series label closing a title: "(The Empyrean, #1)", "(Discworld, #8; City
# Watch, #1)", "(The Lord of the Rings, #1-3)". Entries of a name, then "#" and a position, the
# last one closing the label. "(Volume 2)", "(Book #2)" and "(We Are Bob)" are not one: the
# first two number the title itself, the third is part of it.
_SERIES_LABEL = re.compile(
    r"\s*\((?P<entries>[^()]*?[^\W\d_][^()]*?#\s*\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?)\s*\)[\s.,;!]*$"
)
_SERIES_ENTRY = re.compile(r"^(?P<series>.*?)[,\s]*#\s*(?P<position>\d+(?:\.\d+)?)(?P<range>\s*[-–]\s*\d+(?:\.\d+)?)?")
# A "series name" made only of these numbers the title: "Saga (Book #2)" is volume two of Saga.
_VOLUME_WORDS = frozenset(
    {"book", "books", "bk", "vol", "volume", "part", "no", "number", "issue", "episode", "chapter", "season"}
)


def without_series_label(title: object) -> str | None:
    """`title` without its trailing Goodreads-style series label (GH #285): "Fourth Wing" for
    "Fourth Wing (The Empyrean, #1)". A Goodreads export writes every book of a series this
    way, and the label says where the book sits, not which book it is.

    Returns:
        None when the title carries no such label, is nothing but the label, is over-long or
        is no string. Also None when the label says the title is not the whole of it: an entry
        that names no series ("Saga (Book #2)"), or one whose series is the title's own name
        at anything but position 1: "Saga (Saga, #2)" is the second volume, not "Saga" (so is
        "Saga (Saga, #2; Other Cycle, #1)"), and "Mistborn (Mistborn, #1-3)" is the whole
        trilogy, not its first book.
    """
    if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
        return None
    text = _compat(title)
    label = _SERIES_LABEL.search(text)
    if label is None:
        return None
    base = text[: label.start()]
    folded = fold_title(base)
    if not folded:
        return None
    for part in label["entries"].split(";"):
        entry = _SERIES_ENTRY.match(part.strip())
        if entry is None:
            continue
        series = _fold(entry["series"], strip_article=False)
        if all(word in _VOLUME_WORDS for word in series.split()):
            return None
        first_volume = float(entry["position"]) == 1 and entry["range"] is None
        if fold_title(entry["series"]) == folded and not first_volume:
            return None
    return base


def series_label_positions(title: object) -> list[str]:
    """The positions in `title`'s trailing Goodreads-style series label, as written without
    spaces: ["1"] for "Fourth Wing (The Empyrean, #1)", ["0.5"], ["1-3"], one per entry of a
    label with several. Empty when the title carries no such label (`_SERIES_LABEL`)."""
    if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
        return []
    label = _SERIES_LABEL.search(_compat(title))
    if label is None:
        return []
    entries = (_SERIES_ENTRY.match(part.strip()) for part in label["entries"].split(";"))
    return [re.sub(r"\s", "", entry["position"] + (entry["range"] or "")) for entry in entries if entry]


class LabelEntry(NamedTuple):
    """One entry of a title's series label, as written.

    Attributes:
        series: The series name.
        position: The position, or the first one of a range ("1" of "#1-3").
        position_end: The last position of a range; None for a single volume.
    """

    series: str
    position: str
    position_end: str | None


def series_label_entries(title: object) -> list[LabelEntry]:
    """The series a title's trailing Goodreads-style label names (GH #300), one entry per
    series: [("The Empyrean", "1", None)] for "Fourth Wing (The Empyrean, #1)", two entries
    for "(Discworld, #8; City Watch, #1)", ("The Lord of the Rings", "1", "3") for "#1-3".

    The same label `without_series_label` removes (`_SERIES_LABEL`), read instead of dropped.
    An entry that only numbers the title ("Saga (Book #2)") names no series and is left out.
    Unlike `without_series_label`, "Saga (Saga, #2)" has an entry: the title alone is not
    that book, and the label still says which series and volume it is.

    Returns:
        Empty for a title with no such label, an over-long title or a non-string.
    """
    if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
        return []
    label = _SERIES_LABEL.search(_compat(title))
    if label is None:
        return []
    entries = []
    for part in label["entries"].split(";"):
        entry = _SERIES_ENTRY.match(part.strip())
        if entry is None:
            continue
        series = entry["series"].strip(" ,")
        words = _fold(series, strip_article=False).split()
        if not words or all(word in _VOLUME_WORDS for word in words):
            continue
        end = re.sub(r"[\s\-–]", "", entry["range"]) if entry["range"] else None
        entries.append(LabelEntry(series, entry["position"], end))
    return entries


def series_label_is_all_read(title: object) -> bool:
    """Whether `series_label_entries` can say everything `title`'s label says: each part between
    semicolons is one series and its place, and nothing else. False for "(Discworld; City Watch, #1)"
    and "(Discworld, #8, City Watch, #1)", of which it reads one series, for "(X Files, #1, #2)", and for
    a title with no such label. The readers above take what they can; a caller that would DROP the label
    asks this first (`series/display.py`)."""
    if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
        return False
    label = _SERIES_LABEL.search(_compat(title))
    if label is None:
        return False
    parts = [part.strip() for part in label["entries"].split(";")]
    return all((entry := _SERIES_ENTRY.match(part)) is not None and entry.end() == len(part) for part in parts)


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


# --- did the reader write this book's title? (GH #282) ----------------------------------------
#
# Used to check `reader_asked` on a book the reader finished recently. Words, not substrings,
# folded as titles are; the reader's text keeps its articles. A title match does not count
# when it is the series (a series word follows it) or part of a longer title by the same
# author that the reader wrote there ("Dune" inside "Dune Messiah").

SERIES_WORDS = frozenset(
    {"book", "books", "series", "saga", "trilogy", "cycle", "novels", "universe", "sequel", "sequels", "chronicles"}
)
_NUMBER = r"(?:[0-9]+|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
# What follows a colon that says nothing about which book it is (folded, article kept).
_GENERIC_SUBTITLE = re.compile(rf"^(?:a (?:novel|memoir|thriller)|stories|or .+|(?:book|volume|part) {_NUMBER})$")
_VOLUME_SUBTITLE = re.compile(rf"^(?:book|volume|part) {_NUMBER}$")
# The numbering inside a series parenthetical: "#1", "Book 2", "Vol. 3", "4".
_VOLUME_NUMBER = re.compile(r"(?:\b(?:book|vol|volume|part)\b\.?)?\s*#?\s*\d+(?:\.\d+)?", re.IGNORECASE)
_BRACKETS = re.compile(r"[(\[]([^()\[\]]*)[)\]]")


def _title_variants(form: str) -> set[str]:
    """How a reader may write one form of a title. A title that begins with an article keeps
    it when only one word follows ("the road", never "road"); with two or more words after
    the article, the words without it match as well."""
    with_article, without = _fold(form, strip_article=False), _fold(form, strip_article=True)
    if not without:
        return set()
    if with_article != without and len(without.split()) < 2:
        return {with_article}
    return {without}


def _is_series_name(title: str, head: str, series_keys: set[str]) -> bool:
    """Whether `head` (the part before a colon) is a series the book is in and not its title: "Mistborn" in
    "Mistborn: The Final Empire". The series are given (`series_keys`, a trailing "saga" and the like aside);
    a title that still carries its own numbered series parenthetical also says it, "(Mistborn, #1)"."""
    # Imported here: `series.names` reads titles with this module.
    from agentic_librarian.series.names import series_key, without_kind_word

    if without_kind_word(series_key(head)) in series_keys:
        return True
    folded_head = fold_title(head)
    for content in _BRACKETS.findall(title):
        if re.search(r"\d", content) and fold_title(_VOLUME_NUMBER.sub(" ", content)) == folded_head:
            return True
    return False


def _named_forms(catalog: str, sibling_titles: set[str], sibling_heads: set[str], series_keys: set[str]) -> set[str]:
    """The folded strings that name the work titled `catalog`: the title in full and without
    trailing series parentheticals, and the part before its first colon when what follows is
    a generic subtitle ("Project Hail Mary: A Novel") or when that part is neither another
    same-author work's title (`sibling_titles`, folded) nor the name of a series the book is
    in (`_is_series_name`). A head that is also the part before a sibling's colon is the series and does not
    count ("Cradle" in "Cradle: Volume 2" beside "Cradle: Volume 1"), unless this title's own
    subtitle is plain-generic ("Project Hail Mary: A Novel" beside "...: The Graphic Novel")."""
    full = _compat(catalog)
    raw = [full, *_without_brackets(full)]
    heads = []
    for form in raw:
        if ":" not in form:
            continue
        head, tail = form.split(":", 1)
        folded_head = fold_title(head)
        folded_tail = _fold(tail, strip_article=False)
        generic = bool(_GENERIC_SUBTITLE.match(folded_tail))
        # A sibling sharing the head makes it a series name, unless this title's own subtitle
        # is plain-generic ("a novel"): editions such as "X: The Graphic Novel" share it too.
        if folded_head in sibling_heads and (not generic or _VOLUME_SUBTITLE.match(folded_tail)):
            continue
        if generic or (folded_head not in sibling_titles and not _is_series_name(full, head, series_keys)):
            heads.append(head)
    return {variant for form in (*raw, *heads) for variant in _title_variants(form)}


def _positions(tokens: list[str], needle: list[str]) -> list[int]:
    width = len(needle)
    return [i for i in range(len(tokens) - width + 1) if tokens[i : i + width] == needle]


def names_title(
    texts: Iterable[object], catalog: object, siblings: Iterable[object] = (), series: Iterable[str] = ()
) -> bool:
    """Whether any of `texts` (what the reader wrote) names the book titled `catalog`.

    The title, in one of its `_named_forms`, must appear as whole words in the folded text,
    and that place must not be:
    - followed by a series word (`SERIES_WORDS`, a lone "s" skipped): "the next Red Rising
      book" names the series;
    - inside a longer title of another work by the same author written there
      (`siblings`): "Dune Messiah" names that book, not "Dune".

    Args:
        texts: The reader's messages. Non-strings are skipped.
        catalog: The work's title in the catalog.
        siblings: Titles of other catalog works that share an author with this one.
        series: The names of the series this work is in (`series.stored_title.series_names`), so that
            "Mistborn" does not name "Mistborn: The Final Empire", whose title no longer says that it is one.

    Returns:
        False for a title that folds to nothing or is over-long.
    """
    from agentic_librarian.series.names import series_key, without_kind_word

    if not isinstance(catalog, str) or len(catalog) > MAX_TITLE_CHARS:
        return False
    sibling_list = [t for t in siblings if isinstance(t, str) and len(t) <= MAX_TITLE_CHARS]
    sibling_forms = {fold_title(f) for t in sibling_list for f in (t, *_without_brackets(_compat(t)))} - {""}
    sibling_heads = {fold_title(t.split(":", 1)[0]) for t in sibling_list if ":" in t} - {""}
    series_keys = {without_kind_word(series_key(name)) for name in series} - {""}
    forms = [form.split() for form in _named_forms(catalog, sibling_forms, sibling_heads, series_keys)]
    longer = [form.split() for form in sibling_forms]
    for text in texts:
        if not isinstance(text, str):
            continue
        tokens = _fold(text, strip_article=False).split()
        for form in forms:
            for start in _positions(tokens, form):
                end = start + len(form)
                after = tokens[end + 1 : end + 2] if tokens[end : end + 1] == ["s"] else tokens[end : end + 1]
                if after and after[0] in SERIES_WORDS:
                    continue
                if any(
                    len(other) > len(form)
                    and any(o <= start and o + len(other) >= end for o in _positions(tokens, other))
                    for other in longer
                ):
                    continue
                return True
    return False


def titles_match(given: object, catalog: object) -> bool:
    """Whether `given` names the work titled `catalog` at all (`match_strength`)."""
    return match_strength(given, catalog) != NO_MATCH


# --- is this the title of that one book, with or without its author? (GH #182) -----------------
#
# Used to open a book by its title. The checks above compare a title with a book whose id came
# along; here the title is all there is, so it is stricter: only a series label the catalog
# title carries itself and a subtitle that says no more than the kind of book may be left off. A
# cut at a colon or at any bracket, as `match_strength` makes, would take "Dune" for "Dune: House
# Atreides".

# ": A Novel", " - A Memoir", "(A Thriller)", at the end or with the author after it. It must be
# set off by a mark: "How to Write a Novel" is another book than "How to Write".
_KIND = re.compile(
    r"(?:\s*[:,(]|\s[-–—])\s*a (?P<kind>novel|memoir|thriller)\b\)?(?=\s*(?:$|by\b|[-–—,.(]))", re.IGNORECASE
)
_IS_NUMBER = re.compile(rf"^{_NUMBER}$")


def _with_and_without_kind(title: str) -> list[tuple[str, str | None]]:
    """`title` folded, and, when it names its kind of book, folded without that and the kind."""
    text = _compat(title)
    out: list[tuple[str, str | None]] = [(fold_title(text), None)]
    if (found := _KIND.search(text)) is not None:
        out.append((fold_title(f"{text[: found.start()]} {text[found.end() :]}"), found["kind"].lower()))
    return out


def _is_author(words: list[str], authors: Iterable[object]) -> bool:
    """Whether `words` are all taken from the names of `authors`, each at most as often as it
    stands there, and name somebody: an initial or a number alone may be a volume's ("Vicious V").
    An "and" may join the names of two of them ("&" is folded to it)."""
    names = [_fold(author, strip_article=False).split() for author in authors]
    joins = {
        place
        for place in range(1, len(words) - 1)
        if words[place] == "and"
        and any(words[place - 1] in one and words[place + 1] in other for one, other in permutations(names, 2))
    }
    taken = Counter(word for place, word in enumerate(words) if place not in joins)
    if taken - Counter(chain.from_iterable(names)):
        return False
    return any(len(word) > 1 and not _IS_NUMBER.match(word) for word in taken)


def is_title_of(given: object, catalog: object, authors: Iterable[object] = ()) -> bool:
    """Whether `given` is the title of the book titled `catalog`, alone or followed by its author:
    "Title", "Title by Author", "Title - Author", "Title (Author)", "title_author".

    Args:
        given: What the model sent for the book.
        catalog: The book's title.
        authors: The names of the people credited on the book.

    Returns:
        False when anything else follows the title, whoever it may be about, when the two name
        different kinds of book ("A Memoir", "A Novel"), and for a blank, over-long or non-string
        title on either side.
    """
    if not isinstance(given, str) or not isinstance(catalog, str):
        return False
    if len(given) > MAX_TITLE_CHARS or len(catalog) > MAX_TITLE_CHARS:
        return False
    credited = list(authors)
    titles = [
        name for title in (catalog, without_series_label(catalog)) if title for name in _with_and_without_kind(title)
    ]
    for (asked, asked_kind), (name, kind) in product(_with_and_without_kind(given), titles):
        if not name or not f"{asked} ".startswith(f"{name} ") or (asked_kind and kind and asked_kind != kind):
            continue
        rest = asked[len(name) + 1 :].split()
        if not rest or _is_author(rest[1:] if rest[0] == "by" else rest, credited):
            return True
    return False
