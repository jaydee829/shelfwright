"""Did the reader ask for this book by its series and its number? (GH #300, ADR-128)

"Book 3 of the Dresden Files", "Dresden Files 3" and "the third Dresden Files book" name one book, as its
title does (`title_match.names_title`). Used to check `reader_asked` on a volume further on than the
reader's next one, by what the reader wrote and never by what the model says they meant.

THE RULE. In one message the name of a series the book is in and the book's own number there stand
together, in one of the phrases of `_phrases`. The name is the one the app stores, or stored before, folded
as `series/names.py` folds it: case, accents, punctuation, "The" and a last "Series" or "Saga" do not
matter. The number is written in digits, words or Roman numerals, or as an ordinal.

A number beside a series is often something else, so where the words allow both it names nothing. `_NOT_A_VOLUME` is what
may not follow it ("Cradle 3 times", "Cradle 5/5", "Cradle 1-7"). A bare number, with no "book", "volume" or
"#", does not count in a message that rates or ranks, or lists by number. A name that is part of a longer name
of another series is that series ("book 3 of Mistborn Era 2" is not book 3 of Mistborn).

RESIDUALS. Not read as a volume, though a reader may mean it:
- a short name the app does not store ("Murderbot 3" for The Murderbot Diaries);
- the later ones of a list ("Cradle 3 and 4") and a plural ("the third and fourth Cradle books");
- a name between the two ("book 7 of Will Wight's Cradle"), or the two in separate sentences;
- "part 7", "a seventh Cradle book", "is the seventh Cradle any good?" (an ordinal needs "book" or an end), and
  "I" for 1, which is nearly always the reader.
Read as a volume, though it may not be meant so. As with a title, what is said ABOUT the book is not read:
- a volume the reader has finished, liked, turned down or compares with ("I finished Cradle 5", "something like
  Cradle 7", "not Cradle 7"). It lifts the refusal of that one volume, and only if the model sends it;
- the reader's own rating or rank, or a count, without a word that says so ("Cradle 5, Discworld 4", "Cradle 2
  summers ago");
- a series of another author with the same name, and a longer name that no series of the book's own authors has
  ("book 1 of Death Note" for Discworld's Death).
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from itertools import chain
from typing import NamedTuple

from agentic_librarian.pitches.title_match import _compat, _fold_char


class SeriesVolume(NamedTuple):
    """A book's place in one of its series.

    Attributes:
        names: The names the series goes by, folded (`series.names.series_key`).
        number: The book's own whole number in it.
    """

    names: tuple[str, ...]
    number: int


_ONES = [
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve", "thirteen",
    "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]  # fmt: skip
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_IRREGULAR = {
    "one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
    "twelve": "twelfth",
}  # fmt: skip
_ROMAN = (("x", 10), ("ix", 9), ("v", 5), ("iv", 4), ("i", 1))
_LAST_ROMAN = 39  # "xl" and up are never written for a volume

# What the phrases are made of. A message is read as `_as_written` leaves it: in lower case, one space at most.
_QUOTES = "\"'“”‘’"
_QUOTED = rf"[{_QUOTES}]{{0,3}}"  # never without a limit: two such runs side by side take time by the square
_NEAR = rf"{_QUOTED} {_QUOTED}"
_ARTICLE = r"(?:(?:the|a|an) )?"  # which a stored name has lost, as it has its last "series"
_THE = rf"{_QUOTED}{_ARTICLE}{_QUOTED}"
_SET_OFF = rf"[ {_QUOTES},:()\[\]–—-]*"
_KIND = r"(?: (?:series|saga|trilogy|duology|quartet|cycle)(?!\w))?+"
_BOOK = r"(?:book|volume|(?:bk|vol)\.?)(?: number| no\.?| ?#)?"
_ONE_BOOK = r"(?:book|audiobook|novel|volume|instal?lment|entry|one)(?!\w)"
_IN = r" (?:of|in|from) "
_ENDS = r"(?! ?[:(\[])"  # "book 2 of Discworld: Death" is a book of another series
_NOT_THEIR_COUNT = r"(?! (?:that )?(?:i|ive|we|weve)(?!\w))"  # "the second Cradle book I read"

_ANY_NUMBER = rf"(?:\d|(?:{'|'.join(_ONES + _TENS)})(?!\w))"
_COUNTED = (
    r"(?:times?|stars?|books?|novels|novellas|volumes|audiobooks|titles|stories|parts?|entries|more|others?|fans?"
    r"|years?|yrs?|months?|weeks?|days?|hours?|hrs?|minutes?|mins?|pages?|chapters?|points?|percent|am|pm|copies"
    r"|people|friends|readers|picks|recs|recommendations|suggestions|options|dollars|euros|pounds"
    r"|january|february|march|april|june|july|august|september|october|november|december"
    r"|jan|feb|apr|jun|jul|aug|sept?|oct|nov|dec)(?!\w)"
)
# Right after a number: it counts something, rates something, or is not the whole of it.
_NOT_A_VOLUME = re.compile(
    r"\w|[.,:]\d| ?[/%+*=★☆⭐]"  # 70, 7th, 4.5, 7:30, 5/5, 7%
    rf"| ?[–—-] ?{_ANY_NUMBER}| (?:or|to|through|thru|till|until) {_ANY_NUMBER}| {_ANY_NUMBER}"  # 1-7, twenty three
    rf"| out of {_ANY_NUMBER}| of(?! course)(?!\w)| and a half"
    rf"|[ -]{_COUNTED}"
)
# Right before an ordinal: the reader's own count, one more, a share, or the start of a larger number.
_NOT_ITS_PLACE = re.compile(
    rf"(?<!\w)(?:a|an|my|our|your|his|her|their|another|every|each|{'|'.join(_ONES + _TENS)})[ -]$"
)
_GIVEN = re.compile(rf"(?<!\w)(?:give|gave|giving|given) {_ARTICLE}$")
_RATES_OR_LISTS = re.compile(
    r"(?<!\w)(?:rat(?:e|es|ed|ing|ings)|scor(?:e|es|ed|ing)|rank(?:s|ed|ing|ings)?|stars?)(?!\w)"
    rf"|(?<!\w)(?:top|out of) {_ANY_NUMBER}|\d ?/ ?\d|(?:^|[\n:]) ?1[.)] "
)
_LOOK_BACK = 16  # more than the longest word before an ordinal, or "giving the "


class _Phrase(NamedTuple):
    """One way to write a series and a number.

    Attributes:
        pattern: The phrase, with the series' name as the group "name".
        not_after: What may not stand right before it.
        not_before: What may not stand right after it.
        bare: Whether nothing in it says that the number is a volume's.
    """

    pattern: str
    not_after: re.Pattern[str] | None = None
    not_before: re.Pattern[str] | None = None
    bare: bool = False


def _in_words(number: int) -> tuple[str, str]:
    """A number from 1 to 99 as patterns of its cardinal and its ordinal: "twenty[ -]one", "twenty[ -]first"."""
    tens, rest = (_TENS[number // 10 - 2], number % 10) if number > 19 else ("", number)
    if not rest:
        return tens, f"{tens[:-1]}ieth"
    before, last = f"{tens}[ -]" if tens else "", _ONES[rest - 1]
    return before + last, before + _IRREGULAR.get(last, f"{last}th")


def _roman(number: int) -> str:
    out = ""
    for letters, worth in _ROMAN:
        while number >= worth:
            out, number = out + letters, number - worth
    return out


def _cardinal(number: int, *, bare: bool = False) -> str:
    """The ways to write a volume's number. With `bare`, "one" is none ("the Cradle one"), and a V or an X is one
    only as a capital ("Cradle x Dresden Files")."""
    ways = [rf"0*{number}"]
    if number < 100 and not (bare and number == 1):
        ways.append(_in_words(number)[0])
    if 1 < number <= _LAST_ROMAN:
        roman = _roman(number)
        ways += [roman] if len(roman) > 1 else [roman.upper()] if bare else [roman, roman.upper()]
    return f"(?:{'|'.join(ways)})"


def _ordinal(number: int) -> str:
    in_words = f"|{_in_words(number)[1]}" if number < 100 else ""
    return rf"(?<!\w)(?:0*{number}(?:st|nd|rd|th){in_words})(?!\w)"


def _name(folded: str) -> str:
    """A folded series name as a pattern: its words with any marks between them, a number in it also in words
    ("Mistborn Era One"). In either case, for the X that a message keeps ("Adrian X Isolde")."""
    words = [
        rf"(?:{word}|{_in_words(int(word))[0]})" if word.isdecimal() and 0 < int(word) < 100 else re.escape(word)
        for word in folded.split()
    ]
    together = r"[^\w\n]+".join(words)
    return rf"(?<!\w)(?P<name>(?i:{together}))s?(?!\w)"


def _phrases(folded: str, number: int) -> Iterator[_Phrase]:
    """The phrases that name volume `number` of the series with this folded name."""
    card, nth, series = _cardinal(number), _ordinal(number), _name(folded) + _KIND
    # Cradle, book 7 / Cradle #7
    yield _Phrase(rf"{series}{_SET_OFF}(?:{_BOOK}|number|no\.?|#) ?{card}", not_before=_NOT_A_VOLUME)
    # book 7 of Cradle / book 7 Cradle
    yield _Phrase(rf"(?<!\w){_BOOK} ?{card}(?:{_IN}| ){_THE}{series}{_ENDS}")
    # number 7 of Cradle / #7 in Cradle
    yield _Phrase(rf"(?<!\w)(?:number|no\.?|#) ?{card}{_IN}{_THE}{series}{_ENDS}")
    # the seventh Cradle book / the seventh Cradle, please
    ends = rf"(?:{_NEAR}(?:{_ONE_BOOK}{_NOT_THEIR_COUNT}|please(?!\w))|(?=[{_QUOTES}]*(?:[.,?!;\n]|$)))"
    yield _Phrase(rf"{nth} {_THE}{series}{ends}", not_after=_NOT_ITS_PLACE)
    # the seventh book of Cradle / the seventh in Cradle
    ends = _ENDS + _NOT_THEIR_COUNT
    yield _Phrase(rf"{nth} {_ONE_BOOK}{_IN}{_THE}{series}{ends}", not_after=_NOT_ITS_PLACE)
    yield _Phrase(rf"{nth} in {_THE}{series}{ends}", not_after=_NOT_ITS_PLACE)
    # Cradle, the seventh book
    yield _Phrase(rf"{series}{_SET_OFF}(?:the )?{nth} {_ONE_BOOK}{_NOT_THEIR_COUNT}")
    # Cradle 7, but not "I gave Cradle 5"
    bare = _cardinal(number, bare=True)
    yield _Phrase(rf"{series}[{_QUOTES}]* {bare}", not_after=_GIVEN, not_before=_NOT_A_VOLUME, bare=True)


def _as_written(text: str) -> str:
    """A message folded letter by letter as titles are, with its marks and line ends kept: they say what stands
    together. A V or an X alone keeps its case."""
    text = re.sub(r"(?<=\w)['’‘`ʼ′](?=\w)", "", _compat(text)).replace("&", " and ")
    folded = (base if (base := _fold_char(ch)) != " " else ch for ch in text)
    lower = re.sub(r"\b(?![VX]\b)\w+", lambda word: word[0].casefold(), "".join(folded))
    return re.sub(r"[^\S\n]+|_", " ", lower)


def _finds(phrase: _Phrase, message: str) -> Iterator[tuple[int, int]]:
    """Where the phrase stands in a message and means a volume: the span of the series' name."""
    for found in re.finditer(phrase.pattern, message):
        start, end = found.span()
        if phrase.not_after and phrase.not_after.search(message, max(0, start - _LOOK_BACK), start):
            continue
        if phrase.not_before and phrase.not_before.match(message, end):
            continue
        yield found.span("name")


def _within_one(spans: Iterable[tuple[int, int]]) -> Callable[[int, int], bool]:
    """Whether a find lies wholly within one of `spans`, in one search per find (GH #449).

    Checking each find against every span took time by the square on a message full of a longer name. The spans
    are not merged: a find across two that touch or overlap lies within neither. Sorted by their start, a find
    lies within one exactly when the furthest end of those starting at or before it reaches its own end."""
    ordered = sorted(spans)
    starts = [left for left, _right in ordered]
    furthest: list[float] = []
    reach = float("-inf")
    for _left, right in ordered:
        reach = max(reach, right)
        furthest.append(reach)

    def within(start: int, end: int) -> bool:
        before = bisect_right(starts, start)
        return before > 0 and furthest[before - 1] >= end

    return within


def names_volume(texts: Iterable[object], volumes: Iterable[SeriesVolume], other_series: Iterable[str] = ()) -> bool:
    """Whether any of `texts` (what the reader wrote) asks for the book by one of its series and its number there.

    Args:
        texts: The reader's messages. Non-strings are skipped.
        volumes: The book's places in its series.
        other_series: Folded names of other series the reader may mean instead, such as its authors'.

    Returns:
        False for a book in no series, or at no place of 1 or more.
    """
    places = [(set(volume.names) - {""}, volume.number) for volume in volumes if volume.number >= 1]
    known = {name for names, _number in places for name in names} | (set(other_series) - {""})
    messages = [_as_written(text) for text in texts if isinstance(text, str)]
    for names, number in places:
        for name in names:
            naming = [message for message in messages if re.search(_name(name), message)]
            if not naming:
                continue
            longer = [_name(other) for other in known - names if f" {name} " in f" {other} "]
            phrases = list(_phrases(name, number))
            for message in naming:
                rates = _RATES_OR_LISTS.search(re.sub(_name(name), "it", message))  # a name may hold "stars"
                inside = _within_one(found.span() for other in longer for found in re.finditer(other, message))
                fitting = (phrase for phrase in phrases if not (phrase.bare and rates))
                for start, end in chain.from_iterable(_finds(phrase, message) for phrase in fitting):
                    if not inside(start, end):
                        return True
    return False
