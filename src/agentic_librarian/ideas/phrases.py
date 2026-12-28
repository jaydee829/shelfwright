"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122).

The Analyst writes what a book must have, what to avoid and what kind of book an idea is in the reader's
own words ("a funny science fiction book", "no romance subplot", "cosy fantasy novel"). The catalog says
such things in genres, moods and story elements. This module finds the names that say a phrase, by words
and never by distance between vectors, which says little in this catalog (ADR-122).

- **Asked for**: a book has it when its names together say every word of the phrase that ANY name
  in the catalog says. "Twisty thriller" is met by a thriller; "a funny science fiction book" by a book that
  is both.
- **To avoid**: a book has it when one of its names holds the whole phrase ("Dark Romance" for "romance"), or
  its names together say all of it.
- **Kind** (`Kind`): whether a book is of the idea's kind, of another, or its genres do not tell.

What no name says ("for a long flight", "short") cannot be checked. It is reported (`Reading.unchecked`) and
never guessed at, so that whoever judges the books next knows that nobody has looked.

Pure: no database, no model.

Residuals:
- The names are what sources and a model wrote. A book nobody tagged "Romance" can have a romance in it.
- A word stands for itself and the few in `_SAME`. "Whales" is not found for "about the sea".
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

# Several words, or one, that mean what a name says in others.
_REWRITTEN = tuple(
    (re.compile(pattern), words)
    for pattern, words in (
        (r"\b(sci[ -]?fi|sf)\b", "science fiction"),
        (r"\bya\b", "young adult"),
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
    "a about account all an and any anything as at be book collection contain element feature for from full good"
    " great has have i in include involving is it its kind like mood more much novel of on one or plot quite read"
    " really scene set setting some something story subplot tale that the theme there this title to too type very"
    " want with work"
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


# "A novel for adults" asks for nothing that a genre can show.
_SAYS_NOTHING = frozenset({frozenset({"fiction"}), frozenset({"adult"}), frozenset()})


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
            if (kept := tuple(reading for reading in name.readings if reading not in _SAYS_NOTHING))
        ]

    def within(self, phrase: frozenset[str]) -> dict[_Name, frozenset[str]]:
        """The names that say part of a phrase and nothing else, each with the words it says."""
        found = {}
        for name in self._names:
            said = [reading for reading in name.readings if reading <= phrase]
            if said:
                found[name] = frozenset().union(*said)
        return found

    def holding(self, phrase: frozenset[str]) -> list[_Name]:
        """The names that hold the whole phrase, alone or with more words."""
        return [name for name in self._names if any(phrase <= reading for reading in name.readings)]


def _readings(name: str) -> tuple[frozenset[str], ...]:
    parts = [part for part in re.split(r"[/()]", name) if part.strip()]
    whole = [name] if len(parts) > 1 else []
    return tuple(dict.fromkeys(frozenset(words(part)) for part in (*parts, *whole)))


def _union(sets: Iterable[frozenset[str]]) -> frozenset[str]:
    return frozenset().union(*sets)


class Tags(NamedTuple):
    """What a book is tagged with, as far as a phrase can ask for it."""

    genres: frozenset[str] = frozenset()
    moods: frozenset[str] = frozenset()
    tropes: frozenset[UUID] = frozenset()


@dataclass(frozen=True)
class _Said:
    """A phrase, the words of it that names can say, and those names."""

    phrase: str
    needed: frozenset[str]
    by: tuple[tuple[_Name, frozenset[str]], ...]

    def in_(self, tags: Tags) -> bool:
        """Whether the book's names together say every word."""
        carried = {"genre": tags.genres, "mood": tags.moods, "trope": tags.tropes}
        return self.needed <= _union(said for name, said in self.by if name.key in carried[name.source])

    def may_be_in(self, tags: Tags) -> bool:
        """Whether a mood could say the rest, for a book whose moods nobody has noted: 44% of the catalog.
        A book with moods noted is known not to have the others."""
        return not tags.moods and self.in_(tags._replace(moods=frozenset(self._moods())))

    def _moods(self) -> set[str]:
        return {name.key for name, _said in self.by if name.source == "mood"}

    def tropes(self) -> set[UUID]:
        return {name.key for name, _said in self.by if name.source == "trope"}


# --- the request ---------------------------------------------------------------------------------------------

_STANDALONE = re.compile(r"\b(stand[ -]?alone|one[ -]?off|self[ -]contained|single (volume|book))\b")
_SERIES = re.compile(r"\b(series|sequels?|trilog(y|ies))\b")
# "Like Project Hail Mary" names a book, whatever the words of its title say.
_COMPARES = re.compile(r"^(?:\w+ ){0,3}?(like|similar to|in the (style|vein|spirit) of|reminiscent of)\b")
# The model writes some of what the reader does not want under what they do ("no romance subplot at all"). Read
# as a wish it would offer romances alone to a reader who wants none.
_NEGATED = re.compile(
    r"\b(?:with(?:out| no)|but (?:no|not)|and no|no|not|none|never|nothing|avoid|less|minimal"
    r"|(?:do|does|is)n'?t|(?:hardly|barely) any|free (?:of|from)|(?:light|low) on)\b"
)
_FREE_OF = re.compile(r"\b(\w+)[ -]free\b")  # "romance-free"
_NONFICTION = re.compile(r"\bnon[ -]fiction\b")
# What "another series" says besides the series.
_NO_SERIES_NAMED = _word_set("another long new other part")
# Said of a book's length or age, which no name tells. "Short Stories" is not what "a short one" asks for.
_NOT_IN_NAMES = _word_set("brief latest long new quick recent short shorter")
# "A memoir" asks for a true story; "a novel about real history" does not.
_TRUE_KINDS = _word_set("autobiography biography essay history journalism memoir nonfiction reportage")
_NOVEL = re.compile(r"\b(novels?|fiction(al)?)\b")


@dataclass(frozen=True)
class Reading:
    """What a request asks of every book.

    Attributes:
        wishes: What a book must have.
        unwanted: What it must not have.
        standalone: Whether it must be in no series.
        true_story: True when it must be a true story, False when it must not; None when either will do.
        unchecked: What no name of the catalog says, or not all of it, in the Analyst's words.
    """

    wishes: tuple[_Said, ...] = ()
    unwanted: tuple[_Said, ...] = ()
    standalone: bool = False
    true_story: bool | None = None
    unchecked: tuple[str, ...] = ()

    def tropes(self) -> set[UUID]:
        """The story elements the reading looks for, so that a search need read no others."""
        return set().union(*(said.tropes() for said in (*self.wishes, *self.unwanted)))

    def lacks_what_is_asked(self, tags: Tags) -> bool:
        """Whether a book is known not to have something that was asked for."""
        if self.true_story is not None and is_true_story(tags.genres) is not self.true_story:
            return True
        return any(not wish.in_(tags) and not wish.may_be_in(tags) for wish in self.wishes)

    def not_known_of(self, tags: Tags) -> tuple[str, ...]:
        """What was asked for and is not known of this book, though names could say it: see `may_be_in`."""
        return tuple(wish.phrase for wish in self.wishes if not wish.in_(tags) and wish.may_be_in(tags))

    def has_what_to_avoid(self, tags: Tags) -> bool:
        """Whether a book has anything the reader wants to avoid."""
        return any(said.in_(tags) for said in self.unwanted)


def read_request(asked_for: Sequence[str], avoid: Sequence[str], dictionary: Dictionary) -> Reading:
    """What the Analyst's reading of the request asks of every book.

    Args:
        asked_for: What every book must have. What an entry says "no" to counts as avoided.
        avoid: What the reader does not want.
        dictionary: The catalog's names.
    """
    wishes: list[_Said] = []
    unwanted: list[_Said] = []
    unchecked: list[str] = []
    standalone = False
    true_story: bool | None = None
    for entry, text, is_wish in _parts(asked_for, avoid):
        if _COMPARES.search(text):
            unchecked.append(entry)
            continue
        if (_STANDALONE if is_wish else _SERIES).search(text):
            text = (_STANDALONE if is_wish else _SERIES).sub(" ", text)
            if not is_wish and set(words(text)) - _NO_SERIES_NAMED:
                unchecked.append(entry)  # one series, by its name
                continue
            standalone = True
            if not is_wish:
                continue
        phrase = frozenset(words(text))
        if _NOVEL.search(text):
            if is_wish:
                true_story = False
            elif phrase <= {"fiction"}:
                true_story = True  # no fiction at all, which "no historical fiction" is not
        elif "nonfiction" in phrase or (is_wish and _TRUE_KINDS & phrase and not _INVENTED & phrase):
            true_story = is_wish
            phrase -= {"nonfiction"}
        if "science" not in phrase:
            phrase -= {"fiction"}
        sayable = phrase - _NOT_IN_NAMES
        if is_wish:
            wish, complete = _wish(entry, sayable, dictionary)
            wishes += [wish] if wish else []
        else:
            found, complete = _unwanted(entry, sayable, dictionary)
            unwanted += found
        if not complete or sayable != phrase:
            unchecked.append(entry)
    return Reading(tuple(wishes), tuple(unwanted), standalone, true_story, tuple(dict.fromkeys(unchecked)))


def _parts(asked_for: Sequence[str], avoid: Sequence[str]) -> Iterable[tuple[str, str, bool]]:
    """(entry, a part of it, whether that part is wished for), with what an entry says "no" to apart."""
    for entries, wanted in ((asked_for, True), (avoid, False)):
        for entry in entries:
            text = _FREE_OF.sub(r"no \1", _NONFICTION.sub("nonfiction", entry.lower().replace("’", "'")))
            first, *negated = (part.strip(" ,.;:") for part in _NEGATED.split(text))
            if first:
                yield entry, first, wanted
                if not wanted:
                    continue  # "books that are not funny", as something to avoid: "funny" is no such thing
            for part in filter(None, negated):
                yield entry, part, False


def _wish(entry: str, phrase: frozenset[str], dictionary: Dictionary) -> tuple[_Said | None, bool]:
    """The part of a phrase that names can say, and whether that is all of it."""
    by = dictionary.within(phrase)
    needed = _union(by.values())
    return (_Said(entry, needed, tuple(by.items())) if needed else None), needed == phrase


def _unwanted(entry: str, phrase: frozenset[str], dictionary: Dictionary) -> tuple[list[_Said], bool]:
    """What a book must not carry for a phrase, and whether names can say all of it.

    A phrase only part of which is known leaves no book out: "no explicit romance" is not "no romance".
    """
    if not phrase:
        return [], True
    found = [_Said(entry, phrase, ((name, phrase),)) for name in dictionary.holding(phrase)]
    by = dictionary.within(phrase)
    if _union(by.values()) == phrase:
        found.append(_Said(entry, phrase, tuple(by.items())))
    return found, bool(found)


# --- the kind of book --------------------------------------------------------------------------------------------

KindSays = Literal["same", "broadly", "unknown", "other"]

# A genre on fewer books than this is not used steadily enough to say that the others are not of it: the
# least the Analyst's genre list asks for (`agents/genre_list.py`).
_STEADY_BOOKS = 5
# Last words of a kind of true story, besides those a reader asks for one by.
_TRUE_KINDS_BY_LAST_WORD = _TRUE_KINDS | _word_set("chronicle diary philosophy psychology science travelogue writing")
# How a book is written, not what kind it is, and sources tag it as they please.
_MANNER = frozenset({"literary", "classic", "contemporary"})

# What a genre tag of a true story says, and what one of a novel does. "Politics" and "War" sit on both.
_TRUE = _word_set(
    "architecture autobiography biography business cooking design economic education essay game health history"
    " journalism mathematic medical medicine memoir nature nonfiction parenting pet philosophy psychology"
    " recreation reference religion science sociology sport technology travel"
)
_INVENTED = _word_set(
    "alien dystopian fae fairy fantasy fiction horror litrpg magic mystery romance superhero thriller vampire"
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
    invented = _INVENTED | {"alternate", "alternative"}
    a_novel = not invented.isdisjoint(said) or _NOVEL.search(_NONFICTION.sub("nonfiction", kind.lower()))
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
