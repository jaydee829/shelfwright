"""Did the reader name the format they are starting a book in? (GH #429)

The Librarian called `update_reading_status` (reading) with `format="ebook"` when the reader had
only said "I'll start with the first one": the model supplies a format to get the call through,
and an invented format is wrong data on the reader's list and a wrong edition created and filled
(GH #304). So the tool takes a format only when the reader's own words name it, read here, and
never because the model says they meant it.

THE RULE. `named_format` answers the one format a message names, or None. Words are folded as
titles are (`title_match._fold`: case, accents, punctuation, apostrophes and hyphens do not
matter), and a format is named by one of the catalog's own spellings (`core.formats`, "kindle",
"e-book", "audible", "hardback", "trade paperback"...) or by a few words readers use for one
(`_READER_WORDS`: "listen", "listening", "e-reader"). The message names nothing, and the tool
asks, when:
- it names two formats, whether or not the model's is one of them;
- it uses a word that stands for more than one (`_EITHER`: "print", "physical", "paper",
  "hard copy");
- a negation stands in the three words before a format ("not the audiobook", "I don't have the
  ebook", "no, the paperback"), wherever it is in the message: telling which format is denied
  costs more than one question to the reader;
- the format word is part of the title of the book being started ("The Audiobook Killer"): the
  title is blanked out first, as the tool knows it and as the model sent it.

RESIDUALS. Not read as a format, though a reader may mean it: plurals ("I only do audiobooks"),
store and device names other than Kindle and Audible ("Kobo", "Nook", "Libby"), "listened",
and any phrasing not in the two tables. Read as a format, though it may not be meant so: a format
word inside the title of ANOTHER book the reader wrote in the same message, and a format named
about something else in that message ("the audiobook narrator of my last book was great, I'll
start this one").
"""

from __future__ import annotations

from collections.abc import Iterable

from agentic_librarian.core.formats import FORMAT_SPELLINGS
from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, _fold, fold_title, without_series_label

# Words a reader uses for a format that no source writes as its format.
_READER_WORDS: dict[str, str] = {
    "listen": "audiobook",
    "listening": "audiobook",
    "e reader": "ebook",
    "ereader": "ebook",
}
# Each of these is a paperback or a hardcover: the reader has not said which.
_EITHER = frozenset({"print", "printed", "physical", "paper", "hard copy"})
# Apostrophes are folded away, so "don't" is "dont".
_NEGATIONS = frozenset(
    {
        "not",
        "no",
        "never",
        "without",
        "nor",
        "neither",
        "dont",
        "didnt",
        "doesnt",
        "isnt",
        "wasnt",
        "wont",
        "cant",
        "cannot",
        "havent",
        "hasnt",
    }
)
_NEGATION_REACH = 3  # words before a format looked at for a negation

_EITHER_FORMAT = ""  # what `_PHRASES` maps a two-format word to


def _phrase_table() -> list[tuple[list[str], str]]:
    """Every phrase that names a format or both kinds of printed book, as folded words, longest first so that
    "trade paperback" is read before "paperback" and "paper back" before "paper"."""
    table = {_fold(spelling, strip_article=False): fmt for spelling, fmt in FORMAT_SPELLINGS.items()}
    table.update(_READER_WORDS)
    table.update(dict.fromkeys(_EITHER, _EITHER_FORMAT))
    return sorted(((phrase.split(), fmt) for phrase, fmt in table.items()), key=lambda item: -len(item[0]))


_PHRASES = _phrase_table()


def _title_forms(titles: Iterable[object]) -> list[list[str]]:
    """The folded words of each title, without its series label and before its first colon too: the ways a
    reader writes the book's title."""
    forms: set[str] = set()
    for title in titles:
        if not isinstance(title, str) or len(title) > MAX_TITLE_CHARS:
            continue
        for form in (title, without_series_label(title), title.split(":", 1)[0]):
            folded = fold_title(form) if form else ""
            if folded:
                forms.add(folded)
    return sorted((form.split() for form in forms), key=len, reverse=True)


def _blanked(words: list[str], titles: list[list[str]]) -> set[int]:
    """The places in `words` that belong to one of the `titles`."""
    out: set[int] = set()
    for title in titles:
        width = len(title)
        for start in range(len(words) - width + 1):
            if words[start : start + width] == title:
                out.update(range(start, start + width))
    return out


def named_format(text: object, titles: Iterable[object] = ()) -> str | None:
    """The one format the reader's message names (see the module docstring).

    Args:
        text: What the reader wrote. A non-string names nothing.
        titles: The title of the book being started, as the catalog has it and as the model sent it. A format
            word inside one of them is not read.

    Returns:
        One of `core.formats.CANONICAL_FORMATS`; None when the message names no format, names two, uses a word
        that stands for more than one, or has a negation just before a format.
    """
    if not isinstance(text, str):
        return None
    words = _fold(text, strip_article=False).split()
    skip = _blanked(words, _title_forms(titles))
    named: set[str] = set()
    place = 0
    while place < len(words):
        if place in skip:
            place += 1
            continue
        for phrase, fmt in _PHRASES:
            end = place + len(phrase)
            if words[place:end] == phrase and not skip.intersection(range(place, end)):
                if fmt == _EITHER_FORMAT:
                    return None
                if _NEGATIONS.intersection(words[max(0, place - _NEGATION_REACH) : place]):
                    return None
                named.add(fmt)
                place = end
                break
        else:
            place += 1
    return named.pop() if len(named) == 1 else None
