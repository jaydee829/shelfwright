"""Did the reader say anything about the format of the book they are starting? (GH #429)

The Librarian called `update_reading_status` (reading) with `format="ebook"` when the reader had
only said "I'll start with the first one": the model supplies a format to get the call through.
The tool does not try to read WHICH format the reader meant; the model reads that better than a
word list can (negations, comparisons, other languages). It only asks whether the reader's
message says anything about a format at all: `mentions_format`. When it does, the model's reading
stands, as before GH #429. When it does not, the tool may set the passed format aside, at most once
per book per server instance (`mcp.server._reader_format`).

THE RULE. Words are folded as titles are (`title_match._fold`: case, accents, punctuation,
apostrophes and hyphens do not matter). A message mentions a format when it holds one of the
catalog's own spellings (`core.formats`: "kindle", "e-book", "audible", "hardback", "trade
paperback"...) or one of `_READER_WORDS`: plurals, "listen" and its forms, e-readers and the
apps a reader names a format by, and the words for any printed copy. A format word inside the
title of the book being started does not count ("The Audiobook Killer"): the title is blanked out
first, as the catalog has it and as the model sent it.

The list is generous on purpose: a word in it lets the model's format through, which is what the
tool did before; a word missing from it costs the reader one question, never wrong data.

RESIDUALS. A stray format word, written for another reason ("Listen, ...", "physical", "is there an
audiobook?", a quote of the Librarian, another book's title), counts, and the model's format,
invented or not, goes through as before GH #429. A format named only in another language ("Hörbuch") is not seen; the reader
is asked once, and their answer is then taken in any language (`toread.format_asks`).
"""

from __future__ import annotations

from collections.abc import Iterable

from agentic_librarian.core.formats import FORMAT_SPELLINGS
from agentic_librarian.pitches.title_match import MAX_TITLE_CHARS, _fold, fold_title, without_series_label

# Words a reader uses about a format that no source writes as its format. Kobo and Nook are e-readers;
# Libby lends ebooks and audiobooks, and "on Libby" is a reader telling the format, even if not which.
_READER_WORDS = frozenset(
    {
        "ebooks",
        "e books",
        "epubs",
        "audiobooks",
        "audio books",
        "audibles",
        "paperbacks",
        "paper backs",
        "softcovers",
        "softbacks",
        "hardcovers",
        "hard covers",
        "hardbacks",
        "hard backs",
        "listen",
        "listens",
        "listened",
        "listening",
        "e reader",
        "ereader",
        "kindles",
        "kobo",
        "nook",
        "libby",
        "print",
        "printed",
        "physical",
        "paper",
        "hard copy",
    }
)


def _phrase_table() -> list[list[str]]:
    """Every phrase that mentions a format, as folded words."""
    phrases = {_fold(spelling, strip_article=False) for spelling in FORMAT_SPELLINGS} | _READER_WORDS
    return [phrase.split() for phrase in phrases]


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
    return [form.split() for form in forms]


def _blanked(words: list[str], titles: list[list[str]]) -> set[int]:
    """The places in `words` that belong to one of the `titles`."""
    out: set[int] = set()
    for title in titles:
        width = len(title)
        for start in range(len(words) - width + 1):
            if words[start : start + width] == title:
                out.update(range(start, start + width))
    return out


def mentions_format(text: object, titles: Iterable[object] = ()) -> bool:
    """Whether the reader's message says anything about a book format (see the module docstring).

    Args:
        text: What the reader wrote. A non-string mentions nothing.
        titles: The title of the book being started, as the catalog has it and as the model sent it. A format
            word inside one of them does not count.

    Returns:
        True when a format word stands in the message outside the book's own title.
    """
    if not isinstance(text, str):
        return False
    words = _fold(text, strip_article=False).split()
    skip = _blanked(words, _title_forms(titles))
    for place in range(len(words)):
        for phrase in _PHRASES:
            end = place + len(phrase)
            if words[place:end] == phrase and not skip.intersection(range(place, end)):
                return True
    return False
