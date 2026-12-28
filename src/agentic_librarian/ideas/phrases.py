"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122).

The Analyst writes what the reader asked for, what they refuse and what kind of book an idea is in the reader's
own words ("a funny science fiction book", "romance", "cosy fantasy novel"). The catalog says such things in
genres, moods and story elements. This module finds the names that say a phrase, by words and never by distance
between vectors, which says little in this catalog (ADR-122). Two principles decide every case:

- **A refusal is a promise.** Every book that a name shows to have the thing is left out ("Dark Romance", for
  "romance"). That is no proof that the others are free of it: one odd name may be all the catalog has on it, and
  nearly half of the books have no mood noted. So every refusal is ALSO handed on, whole and in the reader's words.
- **A wish ranks and informs, it does not hide.** A book has what was asked for when its names say all of it that
  any name can say. Of the others it is not KNOWN whether they have it: such a book is no good match, and may be
  named among the nearest, with a note. Only a plain contradiction leaves a book out: a true story where a novel
  was asked for, or the reverse.

`Reading.to_check` is what is handed on: an entry for each refusal and each wish, with whether the names could say
it. It is for whoever judges the books next. What is left out here is the first check, not the only one.

- **Kind** (`Kind`): whether a book is of the idea's kind, of another, or its genres do not tell.

Pure: no database, no model.

Residuals:
- The names are what sources and a model wrote. A book nobody tagged "Romance" can have a romance in it.
- A word stands for itself and the few in `_SAME`. "Whales" is not found for "about the sea", and "Sea of Sand" is.
- A refusal among the wishes is told by the words of `_NO` and `_DOUBTFUL`. One in other words ("romance makes me
  ill") is read as a wish. The Analyst is told to put every refusal under what to avoid, and the entry is handed on.
- After a "no" among the wishes an "or" carries on ("no romance or horror"). What follows a comma or an "and" may be
  a wish again ("no romance, set in space"): it is not read, and handed on.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal, NamedTuple
from uuid import UUID

from agentic_librarian.etl.genre_match import NOT_A_KIND_KEYS, genre_key


def _word_set(text: str) -> frozenset[str]:
    return frozenset(text.split())


# More than a fifth of all books. In the catalog of 2026-12-15 that is one story element, "Found Family" (on
# a third), and four genres that name a kind: "Fantasy" (on half), "Adventure", "Science Fiction" and "Young
# Adult". Books that shared such an element and one other were most of the bad matches (ADR-122).
_BROAD_SHARE = 0.2


# --- words --------------------------------------------------------------------------------------------------

# Several words, or one, that mean what a name says in others. What is one thing becomes one word: "no science"
# is not "no science fiction".
_REWRITTEN = tuple(
    (re.compile(pattern), words)
    for pattern, words in (
        (r"\b(science[ -]?fiction|sci[ -]?fi|sf)\b", "sciencefiction"),
        (r"\b(ya|young adults?)\b", "youngadult"),
        (r"\balternat(?:e|ive) histor(?:y|ies)\b", "alternatehistory"),
        (r"\btrue (story|stories|account|accounts|events?)\b|\bnon[ -]?fiction\b", "nonfiction"),
        (r"\blove (story|stories|interests?|affairs?|plots?|subplots?)\b", "romance"),
        (r"\brom[ -]?coms?\b", "romance humor"),
        (r"\bromantasy\b", "romance fantasy"),
        (r"\blight[ -]?hearted\b", "lighthearted"),
        (r"\bwho ?dunn?its?\b", "mystery"),
        (r"\blight novels?\b", "lightnovel"),
        (r"\bshort (story|stories)\b", "shortstory"),
    )
)
_SAME = {
    **dict.fromkeys(("comic", "comedic", "comedy", "funny", "humorous", "humour", "satire", "satirical"), "humor"),
    "cosy": "cozy",
    "dystopia": "dystopian",
    "historic": "historical",
    "light": "lighthearted",
    "romantic": "romance",
}
# Words that say nothing about a book by themselves.
_EMPTY = _word_set(
    "a about account all an and any anything as at be book collection contain element feature for from full genre"
    " good great has have i in include involving is it its kind like mood more much novel of on one or plot please"
    " possible quite read really scene set setting some something story subplot tale that the theme there this title"
    " to too type very want whatsoever with work"
)


def fold(name: str) -> str:
    """What two spellings of one name are compared by: its letters and digits, whatever the case."""
    return "".join(character for character in name.casefold() if character.isalnum())


def says_little(carriers: int, books: int) -> bool:
    """Whether a name is on so many of the catalog's books (`_BROAD_SHARE`) that sharing it says little."""
    return carriers > _BROAD_SHARE * books


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return f"{word[:-3]}y"
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")) else word


def words(text: str) -> tuple[str, ...]:
    """The words of a phrase or a name that say something, in their order: lower case, singular, with one
    word for those that mean the same."""
    text = text.lower().replace("’", "'")
    for pattern, rewritten in _REWRITTEN:
        text = pattern.sub(rewritten, text)
    found = (_SAME.get(word, word) for word in re.findall(r"[^\W_]+", text.replace("'", "")))
    singular = (_singular(word) for word in found)
    return tuple(word for word in singular if word not in _EMPTY)


# --- names ---------------------------------------------------------------------------------------------------


class _Name(NamedTuple):
    """One name of the catalog and the sets of words it can be read as."""

    source: Literal["genre", "mood", "trope"]
    key: str | UUID
    readings: tuple[frozenset[str], ...]


# Not a thing a genre can show, or to be told by one: "literary fiction" is what "Literary" says.
_FICTION = frozenset({"fiction"})
# "A novel for adults" asks for nothing that a genre can show.
_SAYS_NOTHING = frozenset({frozenset({"adult"}), frozenset()})
# Said of a book's length or age, which no name tells. "Short Stories" is not what "a short one" asks for.
_NOT_IN_NAMES = _word_set("brief latest long new quick recent short shorter")


class Tags(NamedTuple):
    """What a book is tagged with, as far as a phrase can ask for it."""

    genres: frozenset[str] = frozenset()
    moods: frozenset[str] = frozenset()
    tropes: frozenset[UUID] = frozenset()


@dataclass(frozen=True)
class _Said:
    """Words that names can say, and those names, each with the words it says."""

    needed: frozenset[str]
    by: tuple[tuple[_Name, frozenset[str]], ...]

    def in_(self, tags: Tags) -> bool:
        """Whether the book's names together say every word."""
        carried = {"genre": tags.genres, "mood": tags.moods, "trope": tags.tropes}
        return self.needed <= _union(said for name, said in self.by if name.key in carried[name.source])

    def tropes(self) -> set[UUID]:
        return {name.key for name, _said in self.by if name.source == "trope"}


class Dictionary:
    """The catalog's names, ready to be looked up by word.

    Args:
        genres: Each genre tag with the number of books that carry it.
        moods: The mood tags.
        tropes: Each story element's name with its id. A name of several parts ("The Heist / Long Con") is
            also read by each part.
        books: How many books the catalog holds.
    """

    def __init__(
        self, genres: Mapping[str, int], moods: Iterable[str], tropes: Mapping[str, UUID], books: int = 0
    ) -> None:
        # "Fantasyromance" is read as "Fantasy Romance", where some book spells it so.
        spelled = {key: tag for tag in sorted(genres) if " " in tag and (key := genre_key(tag))}
        self.genre_books = dict(genres)
        self.books = books
        self.genres = {tag: frozenset(words(spelled.get(genre_key(tag), tag))) for tag in genres}
        names = [_Name("genre", tag, (said,)) for tag, said in self.genres.items()]
        names += [_Name("mood", tag, (frozenset(words(tag)),)) for tag in moods]
        names += [_Name("trope", trope_id, _readings(name)) for name, trope_id in tropes.items()]
        self._names = [
            name._replace(readings=kept)
            for name in names
            if (kept := tuple(said for reading in name.readings if (said := reading - _FICTION) not in _SAYS_NOTHING))
        ]
        self._whole = {reading for name in self._names for reading in name.readings}

    def is_name(self, text: str) -> bool:
        """Whether a text says what one name says, no word more and no word less."""
        return _phrase(text) in self._whole

    def say(self, phrase: frozenset[str]) -> _Said | None:
        """What the names can say of a phrase, or None for nothing.

        That is all of it when some name holds it all, alone or with more words ("Power Vacuum and Political
        Intrigue"). Otherwise it is the words said by names that say nothing else, which a book may carry
        together ("Mystery" and "Murder").
        """
        phrase -= _NOT_IN_NAMES
        parts = {
            name: _union(said)
            for name in self._names
            if (said := [reading for reading in name.readings if reading <= phrase])
        }
        needed = phrase if self._holding(phrase) else _union(parts.values())
        if not needed:
            return None
        return _Said(needed, tuple({**parts, **dict.fromkeys(self._holding(needed), needed)}.items()))

    def _holding(self, phrase: frozenset[str]) -> list[_Name]:
        return [name for name in self._names if any(phrase <= reading for reading in name.readings)]


def _readings(name: str) -> tuple[frozenset[str], ...]:
    parts = [part for part in re.split(r"[/()]", name) if part.strip()]
    whole = [name] if len(parts) > 1 else []
    return tuple(dict.fromkeys(frozenset(words(part)) for part in (*parts, *whole)))


def _phrase(text: str) -> frozenset[str]:
    return frozenset(words(text)) - _FICTION


def _union(sets: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset().union(*sets)


# --- the request ---------------------------------------------------------------------------------------------

# Words that refuse what follows them.
_NO = re.compile(
    r"\b(?:(?:any|every)thing but|(?:any|every) \w+ but|all but|(?:no|not|none|neither|never|without|sans|minus|zero)"
    r"|nothing(?! but)|minimal|less|avoid(?:ing)?|skip(?:ping)?|exclud(?:e|ing)|except(?: for)?|besides"
    r"|(?:hardly|barely) any|(?:light|low) on|free (?:of|from)|(?:other|rather) than|instead of"
    r"|(?:apart|aside|break) from|(?:tired|sick|enough) of|(?:bored|done|fed up) with"
    r"|(?:do|does|did)(?:n't| not) like|\w+n't(?: stand)?|can ?not(?: stand)?)\b"
    r"|(?:^|[,;]|\b(?:with|very|so|as|has|have))\s*\b(?:little|few)\b"
)
# Words of refusal that do not tell by their place what is refused ("leave romance out", "the opposite of romance").
_DOUBTFUL = re.compile(
    r"\b(?:absent|allergic|anti|averse|away|ban|banned|barely|dislikes?|drop|enough|excluded|fewer|free|hardly|hates?"
    r"|keep|lack|lacking|lacks|leave|left|opposite|out|overdone|rarely|stop|unlike|unwanted)\b|\w- "
)
_FREE_OF = re.compile(r"\b(\w+)-free\b(.*)")
_NONFICTION = re.compile(r"\bnon[ -]fiction\b")
# "Like Project Hail Mary" names a book, whatever the words of its title say.
_COMPARES = re.compile(r"(?<![-\w])(?:like|similar to|in the (?:style|vein|spirit) of|reminiscent of)\b")
_BETWEEN = re.compile(r"(?:\s*(?:[,;/&]|\b(?:and|or|nor|but)\b))+\s*")
_OR = re.compile(r"/|\bn?or\b")

_STANDALONE = re.compile(r"\b(stand[ -]?alone|one[ -]?off|self[ -]contained|single (volume|book))\b")
_SERIES = re.compile(r"\b(series|sequels?|trilog(y|ies))\b")
# What "another series" says besides the series.
_NO_SERIES_NAMED = _word_set("another long new other part")
_NOVEL = re.compile(r"\b(novels?|fiction(al)?)\b")
# What asks for a true story. "History" does not: it is as often a novel's subject ("a town with a dark history").
_TRUE_KINDS = _word_set("autobiography biography essay journalism memoir nonfiction reportage")


class ToCheck(NamedTuple):
    """One thing the reader asked for or refused, for whoever judges the books.

    Attributes:
        said: The Analyst's entry, whole. An entry that asks for one thing and refuses another is here twice.
        refused: Whether the reader does not want it.
        names_say: Whether the catalog's names can say it: "all" of it, a "part", or "nothing". For a refusal,
            the books that a name shows to have what can be said are left out; what cannot be said, nobody has
            looked for. "All" is no proof that the books found are free of it.
    """

    said: str
    refused: bool
    names_say: Literal["all", "part", "nothing"]


@dataclass(frozen=True)
class _Wish:
    """An entry of what was asked for, and what names can say of it: any one of these will do."""

    entry: str
    any_of: tuple[_Said, ...]

    def in_(self, tags: Tags) -> bool:
        return any(said.in_(tags) for said in self.any_of)


@dataclass(frozen=True)
class Reading:
    """What a request asks of every book.

    Attributes:
        wishes: What a book should have, as far as names can say it.
        unwanted: What it must not have, as far as names can say it.
        standalone: Whether it must be in no series.
        true_story: True when it must be a true story, False when it must be a novel; None when nothing was said,
            or both.
        to_check: Everything asked for and refused, in the Analyst's order.
    """

    wishes: tuple[_Wish, ...] = ()
    unwanted: tuple[_Said, ...] = ()
    standalone: bool = False
    true_story: bool | None = None
    to_check: tuple[ToCheck, ...] = ()

    def tropes(self) -> set[UUID]:
        """The story elements the reading looks for, so that a search need read no others."""
        said = [*self.unwanted, *(said for wish in self.wishes for said in wish.any_of)]
        return set().union(*(one.tropes() for one in said))

    def has_what_is_refused(self, tags: Tags) -> bool:
        """Whether a book's names show anything the reader refuses."""
        return any(said.in_(tags) for said in self.unwanted)

    def contradicts(self, tags: Tags) -> bool:
        """Whether a book is a true story and a novel was asked for, or the reverse."""
        return self.true_story is not None and _true_or_novel(tags.genres) is (not self.true_story)

    def not_known_of(self, tags: Tags) -> tuple[str, ...]:
        """What was asked for and is not known of a book that does not contradict it."""
        missing = [wish.entry for wish in self.wishes if not wish.in_(tags)]
        if self.true_story is not None and _true_or_novel(tags.genres) is None:
            missing.append("a true story" if self.true_story else "a novel")
        return tuple(dict.fromkeys(missing))


def read_request(asked_for: Sequence[str], avoid: Sequence[str], dictionary: Dictionary) -> Reading:
    """What the Analyst's reading of the request asks of every book.

    Args:
        asked_for: What every book should have. What an entry says "no" to counts as refused.
        avoid: What the reader does not want.
        dictionary: The catalog's names.
    """
    reader = _Reader(dictionary)
    for entry in filter(str.strip, asked_for):
        reader.ask(entry)
    for entry in filter(str.strip, avoid):
        reader.refuse(entry)
    return reader.reading()


class _Reader:
    """Reads the entries one after the other. For each it notes, thing by thing, whether names can say it."""

    def __init__(self, dictionary: Dictionary) -> None:
        self._names = dictionary
        self._wishes: list[_Wish] = []
        self._unwanted: list[_Said] = []
        self._standalone = False
        self._entries: list[tuple[str, bool, list[bool]]] = []
        # The notes of the entries that ask for true stories, and of those that ask for novels.
        self._truth: dict[bool, list[list[bool]]] = {True: [], False: []}

    def ask(self, entry: str) -> None:
        text = _plain(entry)
        wished, *refused = re.split(r"\bno\b", _before_comparison(text))
        placed = not _DOUBTFUL.search(text)
        refuses = re.search(r"\bno\b", text) is not None
        if refuses:
            notes = self._note(entry, refused=True)
            for rest in refused:
                things = self._refused_in(rest, notes)
                # "Romance is a no-go": nothing after the "no" is a thing, so it may stand before it.
                placed = all([self._leave_out(thing, notes) for thing in things]) and bool(things) and placed
        wishes = self._things(wished)
        if not wishes and refuses:
            return
        notes = self._note(entry, refused=False)
        if not placed:
            return
        for alternatives in [wishes] if _OR.search(wished) else [[wish] for wish in wishes]:
            self._wish_for(entry, alternatives, notes)
        if _COMPARES.search(text):
            notes.append(False)

    def refuse(self, entry: str) -> None:
        text = _plain(entry)
        notes = self._note(entry, refused=True)
        for thing in self._things(_leading_no(_before_comparison(text))):
            thing = _leading_no(thing)
            if re.search(r"\bno\b", thing):
                notes.append(False)  # "books that are not funny": funny is not what is refused
            else:
                self._leave_out(thing, notes)

    def reading(self) -> Reading:
        asked = [true for true, entries in self._truth.items() if entries]
        settled = len(asked) == 1
        for notes in (*self._truth[True], *self._truth[False]):
            notes.append(settled)
        to_check = (
            ToCheck(entry, refused, "nothing" if not any(notes) else "all" if all(notes) else "part")
            for entry, refused, notes in self._entries
        )
        return Reading(
            wishes=tuple(self._wishes),
            unwanted=tuple(self._unwanted),
            standalone=self._standalone,
            true_story=asked[0] if settled else None,
            to_check=tuple(dict.fromkeys(to_check)),
        )

    def _note(self, entry: str, *, refused: bool) -> list[bool]:
        notes: list[bool] = []
        self._entries.append((entry, refused, notes))
        return notes

    def _things(self, text: str) -> list[str]:
        """The things a text names, without the parts that say nothing. What is one name stays one thing ("cat and
        mouse"), unless its parts are names too ("romance and fantasy")."""
        things = [part for part in _BETWEEN.split(text) if words(part) or _NOVEL.search(part)]
        if len(things) > 1 and self._names.is_name(text) and not all(map(self._names.is_name, things)):
            return [text]
        return things

    def _refused_in(self, rest: str, notes: list[bool]) -> list[str]:
        """What a "no" among the wishes refuses of the text after it."""
        things = self._things(rest)
        if len(things) < 2:
            return things
        last_or = max((found.end() for found in _OR.finditer(rest)), default=0)
        end = _BETWEEN.search(rest, last_or)
        refused = self._things(rest[: end.start()] if end else rest)
        if len(refused) < len(things):
            notes.append(False)
        return refused

    def _leave_out(self, thing: str, notes: list[bool]) -> bool:
        """Refuse one thing. Returns whether it is understood."""
        phrase = _phrase(thing)
        if _SERIES.search(thing):
            if set(words(_SERIES.sub(" ", thing))) - _NO_SERIES_NAMED:
                notes.append(False)  # one series, by its name
                return False
            self._refuse_series(notes)
        elif _NOVEL.search(thing) and not phrase:
            self._truth[True].append(notes)  # no fiction at all, which "no historical fiction" is not
        elif phrase == {"nonfiction"}:
            self._truth[False].append(notes)
        else:
            said = self._names.say(phrase)
            # In part is not enough: "no explicit romance" is not "no romance".
            sayable = said is not None and said.needed == phrase
            if sayable:
                self._unwanted.append(said)
            notes.append(sayable)
            return sayable
        return True

    def _refuse_series(self, notes: list[bool]) -> None:
        self._standalone = True
        notes += [True, False]  # a book can be in a series that nobody has linked it to

    def _wish_for(self, entry: str, alternatives: Sequence[str], notes: list[bool]) -> None:
        """Ask for one thing, or for any one of several."""
        if len(alternatives) == 1 and _STANDALONE.search(alternatives[0]):
            self._refuse_series(notes)
            alternatives = [_STANDALONE.sub(" ", alternatives[0])]
        kinds = {_asks_for_true(wish) for wish in alternatives}
        if len(kinds) == 1 and None not in kinds:
            self._truth[kinds.pop()].append(notes)
        phrases = [_phrase(wish) - {"nonfiction"} for wish in alternatives]
        if not any(phrases):
            return
        said = [self._names.say(phrase) for phrase in phrases]
        if all(said):
            self._wishes.append(_Wish(entry, tuple(said)))
            notes.append(True)
        if not all(one and one.needed == phrase for one, phrase in zip(said, phrases, strict=True)):
            notes.append(False)


def _plain(entry: str) -> str:
    """An entry in lower case, with "no" for every word of `_NO`."""
    text = _NONFICTION.sub("nonfiction", entry.lower().replace("’", "'"))
    return _NO.sub(" no ", _FREE_OF.sub(r"\2 no \1", text))


def _leading_no(text: str) -> str:
    return re.sub(r"^\s*no\b", " ", text)


def _before_comparison(text: str) -> str:
    """The text without the thing that a book is compared with, and without that book."""
    compares = _COMPARES.search(text)
    if compares is None:
        return text
    ends = [between.start() for between in _BETWEEN.finditer(text[: compares.start()])]
    return text[: ends[-1]] if ends else ""


def _asks_for_true(wish: str) -> bool | None:
    """Whether a wish asks for a true story, or for a novel. None when it asks for neither."""
    if _NOVEL.search(wish):
        return False
    phrase = _phrase(wish)
    return True if "nonfiction" in phrase or (_TRUE_KINDS & phrase and not _INVENTED & phrase) else None


# --- the kind of book --------------------------------------------------------------------------------------------

KindSays = Literal["same", "broadly", "unknown", "other"]

# A genre on fewer books than this is not used steadily enough to say that the others are not of it: the
# least the Analyst's genre list asks for (`agents/genre_list.py`).
_STEADY_BOOKS = 5
# Last words of a kind of true story, besides those a reader asks for one by.
_TRUE_KINDS_BY_LAST_WORD = _TRUE_KINDS | _word_set(
    "chronicle diary history philosophy psychology science travelogue writing"
)
# How a book is written, not what kind it is, and sources tag it as they please.
_MANNER = frozenset({"literary", "classic", "contemporary"})

# What a genre tag of a true story says, and what one of a novel does. "Politics" and "War" sit on both.
_TRUE = _word_set(
    "architecture autobiography biography business cooking design economic education essay game health history"
    " journalism mathematic medical medicine memoir nature nonfiction parenting pet philosophy psychology"
    " recreation reference religion science sociology sport technology travel"
)
_INVENTED = _word_set(
    "alien alternatehistory dystopian fae fairy fantasy fiction horror litrpg magic mystery romance sciencefiction"
    " superhero thriller vampire"
)
# A tag that outweighs a stray novel's genre beside it.
_SURELY_TRUE = frozenset({frozenset({"nonfiction"}), frozenset({"true", "crime"})})


@lru_cache(maxsize=4096)
def _words_of_tag(tag: str) -> frozenset[str]:
    """The words of a genre tag. Kept: a search reads the same few hundred tags thousands of times."""
    return frozenset(words(tag))


def is_true_story(genres: Collection[str]) -> bool:
    """Whether a book's genres say that it is true, not a novel.

    "History" alone does not: sources put it on novels set in the past. It counts where no tag is a novel's.
    """
    tags = [_words_of_tag(tag) for tag in genres]
    if any(tag in _SURELY_TRUE for tag in tags):
        return True
    return any(tag & _TRUE for tag in tags) and not any(tag & _INVENTED for tag in tags)


def _true_or_novel(genres: Collection[str]) -> bool | None:
    """Whether a book is known to be a true story (True) or a novel (False). None when its genres say neither, as
    those of a tenth of the catalog do."""
    if is_true_story(genres):
        return True
    return False if any(_words_of_tag(tag) & _INVENTED for tag in genres) else None


@dataclass(frozen=True)
class Kind:
    """The kind of book an idea is.

    Attributes:
        true_story: Whether it names a kind of true story ("narrative history", "memoir").
        genres: The tags that name it, by its last word that a tag says: "cosy fantasy novel" is named by
            "Cozy Fantasy" and by "Fantasy". Empty when no genre names it ("heist novel").
        broad: Those of them that so many books carry that they say little ("Fantasy" is on half).
    """

    true_story: bool
    genres: frozenset[str]
    broad: frozenset[str] = frozenset()

    def of(self, genres: Collection[str]) -> KindSays:
        """What a book's genres say: it is of this kind, broadly so, of another, or they do not tell.

        "Unknown" is no reason to refuse a book: a quarter of the catalog has no genre that names a kind.
        """
        if self.true_story:
            if is_true_story(genres):
                return "same"
            return "other" if genres else "unknown"
        if is_true_story(genres):
            return "other"
        if not self.genres:
            return "unknown"
        if carried := self.genres.intersection(genres):
            return "same" if carried - self.broad else "broadly"
        return "other" if any(genre_key(tag) not in NOT_A_KIND_KEYS for tag in genres) else "unknown"


def read_kind(kind: str, dictionary: Dictionary) -> Kind:
    """The kind an idea names, in the catalog's genres."""
    said = words(kind)
    a_novel = not _INVENTED.isdisjoint(said) or _NOVEL.search(_NONFICTION.sub("nonfiction", kind.lower()))
    names_a_true_kind = said[-1:] and (said[-1] in _TRUE_KINDS_BY_LAST_WORD or frozenset(said[-2:]) in _SURELY_TRUE)
    if names_a_true_kind and not a_novel:
        return Kind(true_story=True, genres=frozenset())
    naming = {
        tag: reading
        for tag, reading in dictionary.genres.items()
        if reading and reading <= set(said) and genre_key(tag) not in NOT_A_KIND_KEYS and not reading <= _MANNER
    }
    named = _union(naming.values())
    last = next((word for word in reversed(said) if word in named), None)
    tags = frozenset(tag for tag, reading in naming.items() if last in reading)
    steady = sum(dictionary.genre_books.get(tag, 0) for tag in tags) >= _STEADY_BOOKS
    if not steady:
        return Kind(true_story=False, genres=frozenset())
    broad = frozenset(tag for tag in tags if says_little(dictionary.genre_books[tag], dictionary.books))
    return Kind(true_story=False, genres=tags, broad=broad)
