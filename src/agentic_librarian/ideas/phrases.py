"""What the Analyst's words come to in the catalog's names (GH #347, ADR-122).

What a reader asked for, what they refuse and the kind of an idea are in their own words ("a funny science fiction
book", "romance", "cosy fantasy novel"). This finds the genres, moods and story elements that say them, by words
and never by distance between vectors, which says little in this catalog. Pure: no database, no model.

- **A refusal is a promise.** Every book that a name shows to have the thing is left out ("Dark Romance", for
  "romance"). That is no proof that the others are free of it, so the refusal is ALSO handed on, always.
- **A wish ranks and informs, it does not hide.** A book has what was asked for when its names say it, as far as
  any name can. Of the others it is not KNOWN: no good match, but one that may be named among the nearest. Only a
  plain contradiction leaves a book out: a true story where a novel was asked for, or the reverse.
- **`Reading.to_check`** hands every entry on, whole, to whoever judges the books next. So a phrasing that is not
  understood here costs little: nothing is made of it, and that is said. Do not add patterns for rare ones.

Residuals: a book nobody tagged "Romance" can have a romance in it. A word stands for itself and the few in `_SAME`:
"whales" is not found for "about the sea", and "Sea of Sand" is. A refusal in words not listed here ("romance makes
me ill") is read as a wish when it stands among the wishes.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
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
        (r"\b(ya|young[ -]adults?)\b", "youngadult"),
        (r"\balternat(?:e|ive) histor(?:y|ies)\b", "alternatehistory"),
        (r"\b(stand[ -]?alone|one[ -]?off|self[ -]contained|single (volume|book))\b", "standalone"),
        (r"\btrue (story|stories|account|accounts|events?)\b|\bnon[ -]?fiction\b", "nonfiction"),
        (r"\blove (story|stories|interests?|affairs?|plots?|subplots?)\b", "romance"),
        (r"\brom[ -]?coms?\b", "romance humor"),
        (r"\bromantasy\b", "romance fantasy"),
        (r"\blight[ -]?hearted\b", "lighthearted"),
        (r"\blight novels?\b", "lightnovel"),
    )
)
_SAME = {
    **dict.fromkeys(("comic", "comedic", "comedy", "funny", "humorous", "humour", "satire", "satirical"), "humor"),
    "cosy": "cozy",
    "dystopia": "dystopian",
    "light": "lighthearted",
    "romantic": "romance",
}
# Words that say nothing about a book by themselves.
_EMPTY = _word_set(
    "a about account all an and another any anything as at be book collection contain element feature for from full genre"
    " good great has have i in include involving is it its kind like mood more much novel of on one or other part"
    " plot please possible quite read really scene set setting some something story subplot tale that the theme there this title"
    " to too type very want whatsoever with work"
)


# A model writes "non‑war" with a non-breaking hyphen, or an en dash, as often as with a hyphen.
_DASHES = str.maketrans(dict.fromkeys("‐‑‒–", "-"))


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


def words(text: str, *, same: bool = True) -> tuple[str, ...]:
    """The words of a phrase or a name that say something, in their order: lower case, singular, with one
    word for those that mean the same. With ``same`` off, "satire" stays apart from "funny" (`_SAME`)."""
    text = text.lower().replace("’", "'").translate(_DASHES)
    for pattern, rewritten in _REWRITTEN:
        text = pattern.sub(rewritten, text)
    found = (_SAME.get(word, word) if same else word for word in re.findall(r"[^\W_]+", text.replace("'", "")))
    singular = (_singular(word) for word in found)
    return tuple(word for word in singular if word not in _EMPTY)


# --- names ---------------------------------------------------------------------------------------------------


class _Name(NamedTuple):
    """One name of the catalog and the sets of words it can be read as."""

    source: Literal["genre", "mood", "trope"]
    key: str | UUID
    readings: tuple[frozenset[str], ...]


_FICTION = frozenset({"fiction"})  # "literary fiction" is what "Literary" says
# "A novel for adults" asks for nothing that a genre can show.
_SAYS_NOTHING = frozenset({frozenset({"adult"}), frozenset()})
# Said of a book's length or age, which no name tells. "Short Stories" is not what "a short one" asks for.
_NOT_IN_NAMES = _word_set("brief latest long new quick recent short shorter")


class Tags(NamedTuple):
    """What a book is tagged with, as far as a phrase can ask for it."""

    genres: frozenset[str] = frozenset()
    moods: frozenset[str] = frozenset()
    tropes: frozenset[UUID] = frozenset()


class _Said(NamedTuple):
    """Words that names can say, and those names, each with the words it says."""

    needed: frozenset[str]
    by: Mapping[_Name, frozenset[str]]

    def in_(self, tags: Tags) -> bool:
        """Whether the book's names together say every word."""
        carried = {"genre": tags.genres, "mood": tags.moods, "trope": tags.tropes}
        return self.needed <= _union(said for name, said in self.by.items() if name.key in carried[name.source])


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

    def is_name(self, text: str) -> bool:
        """Whether a text says what one name says, no word more and no word less."""
        said = _phrase(text)
        return any(said in name.readings for name in self._names)

    def say(self, phrase: frozenset[str]) -> _Said | None:
        """What the names can say of a phrase, or None for nothing.

        All of it, when some name holds it all, alone or with more words ("Power Vacuum and Political Intrigue").
        Else the words of the names that say nothing else, which a book may carry together ("Mystery", "Murder").
        """
        phrase -= _NOT_IN_NAMES
        parts = {name: _union(said for said in name.readings if said <= phrase) for name in self._names}
        needed = phrase if self._holding(phrase) else _union(parts.values())
        by = {name: said for name, said in parts.items() if said} | dict.fromkeys(self._holding(needed), needed)
        return _Said(needed, by) if needed else None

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

# Words that refuse what follows them. "Avoiding fantasy" was read as a wish for fantasy (GH #416). Not "skipping":
# "Skipping Christmas" is a title. Not "avoided", which follows its thing ("war, to be avoided").
_NO = re.compile(
    r"\b(?:anything but|no|not|none|neither|never|nothing|without|zero|minimal|less|avoid(?:s|ing)?|skip|except"
    r"|other than"
    r"|break from|free of|(?:light|low) on|hardly any|(?:^|with |very |as )little|\w+n['’]t|can ?not)\b"
)
_STARTS_WITH_NO = re.compile(r"^\s*" + _NO.pattern)
# "Away from" refuses only at the head of an entry: "away from war", "something away from romance", and the "fresh
# fiction away from military or historical war conflicts" of GH #360. "Running away from home" and "a ship far away
# from earth" are wishes.
_AWAY_FROM = re.compile(r"^(?P<lead>.*?)\baway from\b")
_AWAY_LEAD = _word_set("fresh different new")
# "Non-" refuses a name of the catalog that follows it whole: read as a wish, "non-war books" asked every book to be a
# war book, and none could be, war being refused (GH #360, the first look of the Critic's step). Before a word that no
# name is ("non-human narrator", "non-linear") it describes a trait and is read as it always was. Without the
# catalog's names nothing tells the two apart, so there it refuses nothing.
_NON = re.compile(r"\bnon-(?!fiction|stop)(?=[^\W_])")
_NON_ANY = re.compile(r"\bnon-(?!fiction|stop)[^\W_]")
_NON_WORDS = 3
# With one of these an entry is not read as a wish: it may refuse, without telling by its place what ("leave romance
# out"), or it names a book to compare with, whatever the words of the title say ("like Pride and Prejudice").
_NOT_A_WISH = re.compile(r"\b(?:but|enough|fewer|free|hates?|leave|like|opposite|out|similar to|tired|unlike)\b")
_NOVEL = re.compile(r"(?<!non-)(?<!non )\b(novels?|fiction(al)?)\b")
# What asks for a true story. "History" does not: it is as often a novel's subject ("a town with a dark history").
_TRUE_KINDS = _word_set("autobiography biography essay journalism memoir nonfiction reportage")
_SERIES = frozenset(words("series trilogy"))
_THINGS = r"(?:\s+(?:other|books?|novels?|kinds?|genres?|stor(?:y|ies)|of))*\s+"
_BUT = r"(?:but|except(?:ing)?|other than|apart from|besides)\b"
# "Anything but thrillers" refuses thrillers.
_ANY_BUT = re.compile(rf"^\W*(?:any|every|all)\w*{_THINGS}{_BUT}\s*", re.IGNORECASE)
# "Nothing but thrillers", "no books without a thriller": whoever writes that into a list of refusals means a wish.
_WISH = re.compile(rf"^\W*(?:no\w*{_THINGS}{_BUT}|(?:any|every|all|no)\w*{_THINGS}(?:unless|without)\b)", re.IGNORECASE)


class ToCheck(NamedTuple):
    """One entry of what the reader asked for or refused, for whoever judges the books: the entry, whole, in the
    Analyst's words for what the reader said; whether a word of refusal stands in it, which is also so in "nothing
    but romance"; and how much of it the catalog's names can say. Books that a name shows to have what is refused are
    left out. Not even "all" is proof that the others are free of it."""

    said: str
    refused: bool
    names_say: Literal["all", "part", "nothing"]


@dataclass
class _Entry:
    """An entry, read. A book has what it wishes for, or refuses, when it has ``any_of`` what names can say of it.
    ``notes`` holds, for each thing in the entry, whether names can say it. ``unread`` is whether they could say the
    wish that stands beside a refusal, which is not read. ``emptied``: every name the wish needed is refused
    (`_without_refused_names`), so it asks nothing of a book and our tags tell nothing of it."""

    said: str
    refused: bool
    any_of: list[_Said] = field(default_factory=list)
    notes: list[bool] = field(default_factory=list)
    standalone: bool = False
    true_story: bool | None = None
    unread: bool = False
    held: list[_Said] = field(default_factory=list)
    emptied: bool = False

    def in_(self, tags: Tags) -> bool:
        return any(said.in_(tags) for said in self.any_of)

    def shows_refused(self, tags: Tags) -> bool:
        """Whether a book has what this entry refuses: all of it when the entry refuses, else what it holds beside a
        wish ("non-romance fantasy")."""
        return (self.refused and self.in_(tags)) or any(said.in_(tags) for said in self.held)

    def refusing(self, text: str, names: Dictionary) -> list[_Said]:
        """What names can show of a thing that is refused, read as `refuse` reads it."""
        self.refuse(text, names)
        return self.any_of

    def wish(self, text: str, names: Dictionary) -> None:
        """Read a wish. "Mystery or thriller" is met by either. Of anything else a book must have all."""
        if re.search(r" or |/", text):
            phrases = [_phrase(part) for part in re.split(r",? or |[,/]", text)]
        else:
            phrase = _phrase(text)
            self.standalone = "standalone" in phrase
            if _NOVEL.search(text):
                self.true_story = False
            elif _TRUE_KINDS & phrase and not _INVENTED & phrase:
                self.true_story = True
            phrases = [phrase - {"nonfiction", "standalone"}]
        if any(phrases):
            said = [names.say(phrase) for phrase in phrases]
            self.any_of = said if all(said) else []
            self.notes += [all(said), [one and one.needed for one in said] == phrases]

    def refuse(self, text: str, names: Dictionary) -> None:
        """Read what is refused, thing by thing. What is one name stays one thing ("cat and mouse"), unless its
        parts are names too ("romance and fantasy"). A "sequel" is no thing that a name shows, nor a reason to
        leave out a first volume: it is handed on."""
        for thing in (_STARTS_WITH_NO.sub(" ", thing) for thing in refused_things(text, names)):
            phrase = _phrase(thing)
            if _SERIES >= phrase - _NOT_IN_NAMES > set():
                self.standalone = True
            elif not phrase:
                # "Novels" and "fiction" are no names; "historical fiction" is not all fiction.
                self.true_story = True if _NOVEL.search(thing) else self.true_story
            else:
                self.true_story = False if phrase == {"nonfiction"} else self.true_story
                # A part alone will not do: "no explicit romance" is not "no romance", nor is "not funny" "funny".
                said = names.say(phrase)
                self.notes.append(said is not None and said.needed == phrase)
                self.any_of += [said] if self.notes[-1] else []

    def to_check(self) -> ToCheck:
        notes = [*self.notes, *([True] if self.true_story is not None else [])]
        notes += [True, False] if self.standalone else []  # a book can be in a series nobody has linked it to
        said = "nothing" if self.emptied or not any(notes) else "all" if all(notes) else "part"
        return ToCheck(self.said, self.refused or bool(self.held), said)


@dataclass(frozen=True)
class Reading:
    """What a request asks of every book.

    Attributes:
        to_check: What was asked for and refused, in the Analyst's order.
        standalone: Whether it must be in no series.
        true_story: Whether it must be a true story (True) or a novel (False). None: neither was said, or both.
    """

    entries: tuple[_Entry, ...] = ()
    to_check: tuple[ToCheck, ...] = ()
    standalone: bool = False
    true_story: bool | None = None

    def tropes(self) -> set[UUID]:
        """The story elements the reading looks for, so that a search need read no others."""
        said = [said for entry in self.entries for said in (*entry.any_of, *entry.held)]
        return {name.key for one in said for name in one.by if name.source == "trope"}

    def has_what_is_refused(self, tags: Tags) -> bool:
        """Whether a book's names show anything the reader refuses."""
        return any(entry.shows_refused(tags) for entry in self.entries)

    def contradicts(self, tags: Tags) -> bool:
        """Whether a book is a true story and a novel was asked for, or the reverse."""
        return self.true_story is not None and true_or_novel(tags.genres) is (not self.true_story)

    def not_known_of(self, tags: Tags) -> tuple[str, ...]:
        """What was asked for and is not known of a book that does not contradict it."""
        wishes = [entry for entry in self.entries if entry.unread or (entry.any_of and not entry.refused)]
        missing = [entry.said for entry in wishes if not entry.in_(tags)]
        if self.true_story is not None and true_or_novel(tags.genres) is None:
            missing.append("a true story" if self.true_story else "a novel")
        return tuple(missing)


def read_request(asked_for: Sequence[str], avoid: Sequence[str], dictionary: Dictionary) -> Reading:
    """What the Analyst's reading of the request asks of every book.

    Args:
        asked_for: What every book should have. Of an entry that says "no" to something only the refusal is read.
        avoid: What the reader does not want.
        dictionary: The catalog's names.
    """
    entries = [_Entry(said, refused=False) for said in filter(str.strip, asked_for)]
    for entry in entries:
        nons = _read_nons(_prepared(entry.said), dictionary)
        if nons.novel:
            entry.true_story = False  # "non-fantasy novels" still asks for novels
        if nons.beside is not None:
            # "Non-romance fantasy": a wish for fantasy, and romance held beside it.
            entry.wish(nons.beside, dictionary)
            for name in nons.refused:
                entry.held += _Entry(name, refused=True).refusing(name, dictionary)
            entry.notes.append(bool(entry.held))
            continue
        text = nons.text
        before, *denied = _NO.split(text)
        entry.refused = bool(denied)
        if denied and (words(before) or _NOVEL.search(before)):
            # "A thriller with no romance", but also "romance is a no-go": not read, so not known of any book.
            entry.notes.append(False)
            entry.unread = dictionary.say(_phrase(before)) is not None
        for rest in denied:
            # What a comma or an "and" brings in may be a wish again: "no romance, set in space".
            first, *unread = re.split(r"[,;]|\b(?:and|but)\b", rest, maxsplit=1)
            entry.refuse(first, dictionary)
            entry.notes += [False] * len(unread)
        if not denied and not _NOT_A_WISH.search(text):
            entry.wish(text, dictionary)
    for said in filter(str.strip, avoid):
        entries.append(_Entry(said, refused=True))
        if not _WISH.search(said):
            # A wish of "non-war books" that the turn holds to comes back here in later searches.
            entries[-1].refuse(_read_nons(_prepared(plain_refusal(said)), dictionary).text, dictionary)

    _without_refused_names(entries)
    truth = {entry.true_story for entry in entries} - {None}
    for entry in entries if len(truth) > 1 else ():
        entry.notes += [False] if entry.true_story is not None else []
        entry.true_story = None
    return Reading(
        entries=tuple(entries),
        to_check=tuple(entry.to_check() for entry in entries),
        standalone=any(entry.standalone for entry in entries),
        true_story=truth.pop() if len(truth) == 1 else None,
    )


def _without_refused_names(entries: Sequence[_Entry]) -> None:
    """The refusal wins: a name that any entry refuses is never what a wish needs a book to have, and the wish's other
    names still count. A wish that needed a refused name and nothing else asks nothing of a book, and our tags are said
    to tell nothing of it. A name counts as refused only where it holds the whole refused phrase.

    Whatever the wording that misreads a wish, a good match cannot need what is refused: in the first look of the
    Critic's step "non-war books" was read as a wish for war while war was refused, and no book of ours could be a good
    match for any idea (GH #360). The contradiction is still told to the Librarian (`cycle._settle`, ``unsettled``),
    which has the last word; a refusal it takes back is no refusal here.
    """
    # As `has_what_is_refused` reads a refusal: with "dark romance" refused, "a romance" still asks for Romance.
    refused = {
        name
        for entry in entries
        if entry.refused
        for said in entry.any_of
        for name, w in said.by.items()
        if said.needed <= w
    }
    refused |= {name for entry in entries for said in entry.held for name, w in said.by.items() if said.needed <= w}
    if not refused:
        return
    for entry in entries:
        if entry.refused or not entry.any_of:
            continue
        kept = []
        for said in entry.any_of:
            by = {name: words for name, words in said.by.items() if name not in refused}
            needed = said.needed & _union(by.values())
            if needed:
                kept.append(_Said(needed, {name: words & needed for name, words in by.items() if words & needed}))
        entry.emptied = not kept
        entry.any_of = kept


def _prepared(text: str) -> str:
    """An entry as the rules read it: lower case, one hyphen for every dash, and "no" for an "away from" at its head."""
    text = text.lower().replace("’", "'").translate(_DASHES)
    found = _AWAY_FROM.match(text)
    # "Set" is in no name and says nothing alone, but "books set away from home" places a story: a wish.
    if (
        found
        and not frozenset(words(found["lead"])) - _FICTION - _AWAY_LEAD
        and not re.search(r"\bset\b", found["lead"])
    ):
        text = f"{found['lead']}no{text[found.end() :]}"
    return text


# What may follow a refused name in its "non-" compound: "non-war books", "non-fantasy novels".
_KINDS_OF_BOOK = _word_set("book books novel novels fiction stories story read reads")
_JOINED = re.compile(r"[^\W_]+(?:[ -][^\W_]+)*")


class _Nons(NamedTuple):
    """An entry as `_read_nons` leaves it: ``text`` with each refused name moved to a "no" at its end ("a mystery, no
    romance", "no war"); ``beside``, the wish that stands beside the refused names, when there is one and nothing else
    refuses; ``refused``, those names; and whether a novel is asked for ("non-fantasy novels")."""

    text: str
    beside: str | None = None
    refused: tuple[str, ...] = ()
    novel: bool = False


def _read_nons(text: str, dictionary: Dictionary | None, also: Dictionary | None = None) -> _Nons:
    """Which "non-" refuses: the one before a name of the catalog (or of ``also``, a new book's own names). The one
    word right after it first, after the rewrites ("sciencefiction", "youngadult"); a longer name only when that word
    is none. Every other "non-" is written apart, as "non human narrator", which reads the same words. Without the
    names the entry is as it was."""
    if dictionary is None or not _NON.search(text):
        return _Nons(text)

    def is_name(said: str) -> bool:
        return dictionary.is_name(said) or (also is not None and also.is_name(said))

    refused: list[str] = []
    kept, rest = "", text
    while found := _NON.search(rest):
        kept += rest[: found.start()]
        tail = rest[found.end() :]
        for pattern, rewritten in _REWRITTEN:
            tail = pattern.sub(rewritten, tail)
        ends = [word.end() for word in re.finditer(r"[^\W_]+", tail)][:_NON_WORDS]
        name = next(
            (
                tail[:end]
                for end in ends
                if _JOINED.fullmatch(tail[:end])
                and (words(tail[:end].split()[-1]) or tail[:end].split()[-1] in _KINDS_OF_BOOK)
                and is_name(tail[:end])
            ),
            None,
        )
        if name is None:
            kept += "non "
            rest = tail
        else:
            refused.append(name)
            rest = tail[len(name) :]
    kept += rest
    if not refused:
        return _Nons(kept)
    novel = any(_NOVEL.search(part) for part in (*refused, kept))
    no = "no " + " or ".join(refused)
    left = kept.strip(" ,;/")
    if not _phrase(left) and not _NO.search(left):
        return _Nons(no, refused=tuple(refused), novel=novel)  # "non-war fiction", "non-fantasy novels"
    beside = left if _phrase(left) and not _NO.search(left) and not _NOT_A_WISH.search(left) else None
    return _Nons(f"{left}, {no}", beside, tuple(refused), novel)


def starts_with_a_refusal(entry: str, dictionary: Dictionary | None) -> bool:
    """Whether an entry begins by refusing something: "no romance", "away from war", and with the names "non-war
    books". Not "non-human narrator" or "non-fiction"."""
    return bool(_STARTS_WITH_NO.match(_read_nons(_prepared(entry), dictionary).text))


def own_names_show_what_is_refused(
    asked_for: Sequence[str],
    avoid: Sequence[str],
    genres: Collection[str],
    moods: Collection[str],
    tropes: Mapping[str, UUID],
    *,
    catalog: Dictionary,
) -> bool:
    """Whether a book's own names show something the reader refuses.

    `Reading.has_what_is_refused` goes by the names the catalog had when it was read, and a book that has just come
    from the web can bring one that no other book has. Which "non-" refuses is read by the catalog's names and the
    book's own, one word first: "non-war books" against a book's own "Historical War Novel" holds war, and
    "non-wartime fiction" a book's own "Wartime Fiction" that the catalog lacks.
    """
    own = Dictionary(dict.fromkeys(genres, 1), moods, tropes)
    asked_for = [_read_nons(_prepared(entry), catalog, own).text for entry in asked_for]
    avoid = [_read_nons(_prepared(plain_refusal(entry)), catalog, own).text for entry in avoid]
    tags = Tags(frozenset(genres), frozenset(moods), frozenset(tropes.values()))
    return read_request(asked_for, avoid, own).has_what_is_refused(tags)


def refusals_missing(
    limits: Iterable[str], asked_for: Sequence[str], avoid: Sequence[str], dictionary: Dictionary | None
) -> list[str]:
    """Those of the reader's limits that the Analyst's two lists do not hold, each once.

    A limit is there only when an entry says the same and no more: "explicit romance" is less than "romance". One
    that is there in other words comes back as a second refusal, which costs nothing. With the catalog's names a
    "non-war books" among the wishes holds war.
    """
    plain = [refused_said(entry, dictionary) for entry in plain_refusals(asked_for, dictionary)]
    there = {refused_thing(entry) for entry in (*avoid, *plain)}
    missing: dict[frozenset[str], str] = {}
    for limit in filter(str.strip, limits):
        if refused_thing(limit) not in there:
            missing.setdefault(refused_thing(limit), limit)
    return list(missing.values())


_LISTED = re.compile(r"[,;/&]|\b(?:and|n?or|but)\b")


def refused_things(text: str, names: Dictionary) -> list[str]:
    """The things a refusal lists, as `read_request` refuses them one by one: "romance " and " war" for "romance or
    war". What is one name stays one thing ("cat and mouse"), unless its parts are names too ("romance and fantasy").
    Read as the rules read it (`_prepared`, lower case): "Romance Or War" lists two things, as `read_request` reads it.
    """
    text = _prepared(text)
    things = [thing for thing in _LISTED.split(text) if thing.strip()]
    if len(things) > 1 and names.is_name(text) and not all(map(names.is_name, things)):
        return [text]
    return things


def refused_thing(entry: str, *, same: bool = True) -> frozenset[str]:
    """What an entry of a list of refusals refuses, to be compared with others: its words without a "no" before
    them. The letters of the whole, when no word says anything ("fiction"). "Nothing but horror" keeps its "but", and
    so is not "horror". ``same`` as in `words`."""
    thing = _STARTS_WITH_NO.sub(" ", re.sub(r"^\s*non-(?!fiction|stop)", " ", _prepared(entry)))
    return frozenset(words(thing, same=same)) or frozenset({fold(thing)})


def plain_refusal(entry: str) -> str:
    """ "Horror" for "anything but horror", which a model that reads it in a list of refusals can take for the
    opposite. Every other entry as it is."""
    return _ANY_BUT.sub("", entry)


def plain_refusals(asked_for: Iterable[str], dictionary: Dictionary | None) -> list[str]:
    """The entries among the wishes that refuse one thing and do nothing else ("no romance"). The Analyst is told
    to write them under what to avoid, and does not always. A "non-" counts only with the catalog's names."""
    found = []
    for entry in asked_for:
        text = _read_nons(_prepared(entry), dictionary).text
        _before, _no, rest = _STARTS_WITH_NO.sub("\0", text).partition("\0")
        if rest.strip() and not _WISH.search(entry) and not re.search(r"[,;]|\b(?:and|but)\b", rest):
            found.append(entry)
    return found


def held_beside_a_wish(entry: str, dictionary: Dictionary | None) -> tuple[tuple[str, ...], str]:
    """The names that a "non-" holds back beside a wish, and that wish, as `read_request` reads them: ("romance",) and
    "fantasy" for "non-romance fantasy". No names, and the entry, for any other entry and without the catalog's names."""
    nons = _read_nons(_prepared(entry), dictionary)
    return (nons.refused, nons.beside) if nons.beside is not None else ((), entry)


def refused_said(entry: str, dictionary: Dictionary | None) -> str:
    """The thing that a plain refusal among the wishes refuses, in its words: "war" for "non-war books" and for "no
    war", "gore" for "without gore". What the Analyst and the web are told, and the Librarian sees under to_avoid."""
    return _STARTS_WITH_NO.sub(" ", _read_nons(_prepared(entry), dictionary).text).strip()


def holds_a_refusal(entry: str) -> bool:
    """Whether a word that refuses stands in an entry, also beside a wish ("a thriller with no romance"). Not in
    "nothing but thrillers", which is a wish."""
    text = _prepared(plain_wish(entry))
    return bool(_NO.search(text) or _NON_ANY.search(text))


def plain_wish(entry: str) -> str:
    """ "Thrillers" for "nothing but thrillers" and "no books without a thriller", which wish for them in either list.
    Every other entry as it is."""
    return _WISH.sub("", entry).strip()


def wishes_naming(refusal: str, asked_for: Iterable[str]) -> list[frozenset[str]]:
    """The wishes, as words, that name the thing a refusal names. One that says more ("a horror writer") may mean
    something else by it. "No explicit romance" beside a wish for romance is not named."""
    wishes = [frozenset(words(entry)) for entry in asked_for if not _refuses_or_compares(entry)]
    return [wish for wish in wishes if refused_thing(refusal) <= wish]


def plainly_asks_for(message: str, refusal: str) -> bool:
    """Whether the reader's own message names, as a wish, the thing that an earlier refusal of theirs names.

    It must stand in a clause without any word that refuses or compares, and in no other clause that has one: "I said
    no romance, but a romance is fine" is not plain, and neither is "I don't mind romance".
    """
    thing = refused_thing(refusal)
    clauses = [clause for clause in re.split(r"[.,;:!?\n]", message) if thing <= frozenset(words(clause))]
    return bool(clauses) and not any(map(_refuses_or_compares, clauses))


# Turns of phrase that refuse or avoid, besides `_NO`, `_NON_ANY` and the comparing words of `_NOT_A_WISH`, which
# `reader_asks_for` reads as well. One entry each, so that each has its test. A word here may also stand in a wish ("a
# romance to pass the time", "a story over three generations"): then the refusal holds, which costs a second message.
# The contractions are written out without their apostrophe: `_NO` reads "\w+n't", and a bare "\w+nt" is "want".
AVOIDING = (
    r"stay(?:ing)? away",
    r"(?:steer|stay|keep)(?:ing)? clear",
    r"clear of",
    r"away from",
    r"a miss",
    r"pass",
    r"(?:had|have) (?:my|our|enough)",
    r"fill of",
    r"sick of",
    r"fed up",
    r"done with",
    r"rather",
    r"instead",
    r"nope",
    r"nah",
    r"over",
    r"dont",
    r"didnt",
    r"doesnt",
    r"wont",
    r"wouldnt",
    r"cant",
    r"isnt",
    r"arent",
    r"wasnt",
    r"shouldnt",
    r"neednt",
    r"aint",
    r"gone",
    r"barely",
    r"hardly",
    r"little",
    r"stop",
    r"scratch",
    r"kidding",
    r"any ?more",
    r"wrong",
    r"doubt",
)
_AVOIDING = re.compile(
    "|".join([_NO.pattern, _NON_ANY.pattern, _NOT_A_WISH.pattern, *(rf"\b{entry}\b" for entry in AVOIDING)])
)
# "I'd like a romance", "we would really like", "I like": a wish, where "like" alone compares (`_NOT_A_WISH`). Never
# "like to <verb>" ("I'd like to steer clear of war"), which stays a "like" and so is read as refusing.
_ASKING_LIKE = re.compile(r"\b(?:(?:i|we)(?:'d| would)?|would)(?: really)? like\b(?! to\b)", re.IGNORECASE)
# Words that ask for what follows them. The thing must stand right after, in the words up to `_NOT_THE_THING`.
_ASKING = re.compile(
    r"\b(?:want|give me|looking for|in the mood for|up for|recommend(?: me)?|how about|let'?s try|something with|more"
    r"|torn between)\b"
)
# Where the words that follow an asking phrase stop being what it asks for: "a romance set in Paris" asks for a
# romance, "something set in post-war Britain" for something. A clause after the thing's may begin only so ("..., set
# in Paris", "..., please").
_NOT_THE_THING = _word_set("set in about with for from by to that which who where after before than on at of during")
_QUALIFYING = _NOT_THE_THING | {"please"}
# What may follow the thing among the words asked for: a kind of book ("a war novel") or a time ("this time"). Anything
# else makes the thing a part of something else ("a war museum guide", "war paint"). "Or" and "and" begin another wish.
_AFTER_THE_THING = _word_set("time now today tonight again next fiction series")
_THING_WORDS = 8
_CLAUSES = re.compile(r"[.,;:!\n]")
_QUOTED = re.compile(r"[\"“”][^\"“”]*[\"“”]")
# In place of a word that cannot be the thing nor follow it: a capitalised word (a title, a name), a joined word
# ("post-war"), a sign without letters ("👎").
_NO_WORD = "xnowordx"


def reader_asks_for(message: str, refusal: str) -> bool:
    """Whether the reader's latest message asks for the thing a refusal names, so plainly that the refusal may be
    questioned (GH #409, rule C, ADR-143). Narrow on purpose: whenever this says no, the refusal holds for the reply.
    Only for a refusal on an avoid list: one among the Analyst's wishes always holds, as on main.

    All of these:
    - the message is no longer than the Analyst reads, and has no question mark ("Do I want a romance? Doubt it.");
    - no turn of phrase anywhere in it refuses, avoids or compares (`_AVOIDING`), whatever it names;
    - exactly one clause mentions the thing, in any form ("post-war" and "romantic" count as mentions), and in it an
      asking phrase (`_ASKING`, or "I'd like" but never "like to") is followed, within `_THING_WORDS` words and before
      a word of `_NOT_THE_THING`, by the thing as a word of its own: not joined to another, not in quotes, not
      capitalised ("War and Peace"), and followed by nothing but a kind of book or a time (`_AFTER_THE_THING`);
    - every clause after it begins with a word that qualifies the wish (`_QUALIFYING`) or is empty.
    A bare mention never asks ("set in post-war Britain", "I loved War and Peace").
    """
    if len(message) > MAX_REQUEST_CHARS or "?" in message:
        return False
    text = _ASKING_LIKE.sub("want", _QUOTED.sub(" ", message.replace("’", "'").translate(_DASHES)))
    if _AVOIDING.search(text.lower()):
        return False
    mentioned, thing = refused_thing(refusal), refused_thing(refusal, same=False)
    clauses = _CLAUSES.split(text)
    naming = [n for n, clause in enumerate(clauses) if mentioned <= frozenset(words(clause))]
    if len(naming) != 1:
        return False
    after = [clause.split()[:1] for clause in clauses[naming[0] + 1 :]]
    if any(first and first[0].lower() not in _QUALIFYING for first in after):
        return False
    return _asked_in(clauses[naming[0]], thing)


def _asked_in(clause: str, thing: frozenset[str]) -> bool:
    """Whether an asking phrase in one clause is followed by the thing, as `reader_asks_for` reads it."""
    for asking in _ASKING.finditer(clause.lower()):
        named: list[str] = []
        for token in clause[asking.end() :].split()[:_THING_WORDS]:
            bare = token.strip("'()[]")
            if bare.lower() in _NOT_THE_THING:
                break
            plain = bare and re.search(r"[^\W_]", bare) and not bare[:1].isupper() and "-" not in bare
            named.append(bare.lower() if plain else _NO_WORD)
        rewritten = " ".join(named)
        for pattern, one_word in _REWRITTEN:
            rewritten = pattern.sub(one_word, rewritten)
        said = rewritten.split()
        for at, word in enumerate(said):
            if frozenset(words(word, same=False)) == thing and _only_a_kind_after(said[at + 1 :]):
                return True
    return False


def _only_a_kind_after(rest: list[str]) -> bool:
    for word in rest:
        if word in ("or", "and"):
            return True
        if words(word, same=False) and word not in _AFTER_THE_THING:
            return False
    return True


# As much of the reader's message as the Analyst reads (`ideas.analyst.MAX_MESSAGE_CHARS`): a longer text may hold a
# refusing word past it, and is read as holding one. It also bounds the work on a message that has no cap of its own.
MAX_REQUEST_CHARS = 2000
_REFUSING = re.compile(rf"{_NO.pattern}|{_NON.pattern}")
_WORD = re.compile(r"[^\W_]+(?:'[^\W_]+)*")


def _held_back(text: str, thing: frozenset[str]) -> bool:
    """Whether a refusing word stands anywhere before the thing's first mention in a text, or anywhere at all when the
    text never names the thing; and whether the text is too long to tell. One pass: no sentence is split ("Avoid:" and
    "war" on two lines, "Avoid: romance, gore, war" keep theirs), and "more science fiction, less fantasy" holds
    nothing back."""
    if len(text) > MAX_REQUEST_CHARS:
        return True
    text = _prepared(text)
    refusing = _REFUSING.search(text)
    if refusing is None:
        return False
    seen: set[str] = set()
    for found, word in _spelled(text):
        seen.add(word)
        if thing and thing <= seen:
            return refusing.start() < found
    return True


def _spelled(text: str) -> Iterator[tuple[int, str]]:
    """The words of a prepared text where they stand, as written: singular, but neither rewritten nor made one with
    another (`_REWRITTEN`, `_SAME`). "A love story, no romance novels" names romance only after its "no"."""
    for found in _WORD.finditer(text):
        word = _singular(found[0].replace("'", ""))
        if word not in _EMPTY:
            yield found.start(), word


def _spelled_thing(entry: str) -> frozenset[str]:
    """The words of a refusal as written (`_spelled`), without a "no" before them."""
    thing = _STARTS_WITH_NO.sub(" ", re.sub(r"^\s*non-(?!fiction|stop)", " ", _prepared(entry)))
    return frozenset(word for _at, word in _spelled(thing))


def names_the_request(entry: str, asked_for: Iterable[str], said: Iterable[str]) -> bool:
    """Whether an entry of the Analyst's refusals is what the request itself asks for (GH #416).

    It is when its thing is that of a plain wish, or of a whole text of the request ("romance" for "A romance,
    please"), and no refusing word stands before the thing's first mention in the reader's message or the Librarian's
    words, nor in one that never names it. Comparing words ("like") count only in a wish ("like Romance" is no wish for
    romance), so "I'd like some science fiction" drops a refusal of science fiction; a refusal that holds more words
    than the request ("dark romance" beside "a romance", PR #388) is kept.

    Kept, as on main (held, and the Librarian asked), whenever in doubt. Residuals (review of PR #422): a refusing word
    for ANOTHER thing before the wish keeps the wrong refusal ("Less fantasy please, I'm in a science fiction mood", the
    comparison critic-1's own step 2); a refusal that comes after its thing in the same message is lost when the
    Librarian also leaves it out of 'avoid' ("Romance? No.", "I loved the romance in the last one, but no romance this
    time"); wordings `_NO` does not know ("dont want", "sick of", "done with") refuse nothing here. Words are compared
    as written (`_spelled`) and without `_SAME`, so "satire" beside a wish for something funny is no lost refusal.

    Args:
        entry: The refusal.
        asked_for: The Analyst's wishes.
        said: The texts of the request: the reader's own message and the Librarian's words for it.
    """
    texts = [text for text in said if text.strip()]
    spelled = _spelled_thing(entry)
    if any(_held_back(text, spelled) for text in texts):
        return False
    # Without `_SAME`: "satire" refused beside a wish for something funny is no refusal of the wish.
    thing = refused_thing(entry, same=False)
    wishes = [frozenset(words(wish, same=False)) for wish in asked_for if not _refuses_or_compares(wish)]
    return thing in wishes or thing in [frozenset(words(text, same=False)) for text in texts]


def _refuses_or_compares(text: str) -> bool:
    # Any "non-" counts: without the names a wish of "non-war books" must not be taken for one of war.
    text = _prepared(text)
    return bool(_NO.search(text) or _NON_ANY.search(text) or _NOT_A_WISH.search(text))


def idea_is_refused(refusals: Sequence[str], kind: str, tropes: Iterable[str], dictionary: Dictionary) -> bool:
    """Whether an idea is itself something the reader refuses: its kind or a story element of it names the thing, or
    it is a kind of true story where they want none, or a novel."""
    ids = {name: UUID(int=n) for n, name in enumerate(tropes)}
    if own_names_show_what_is_refused([], refusals, [kind], [], ids, catalog=dictionary):
        return True
    reading = read_request([], refusals, dictionary)
    if reading.true_story is None:
        return False
    if reading.true_story:
        return bool(_NOVEL.search(kind.lower())) or not _INVENTED.isdisjoint(words(kind))
    return read_kind(kind, dictionary).true_story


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


def true_or_novel(genres: Collection[str]) -> bool | None:
    """Whether a book's genres say that it is a true story (True) or a novel (False). None for the tenth of the
    catalog that they leave open.

    "History" makes a true story only where no tag is a novel's: sources put it on novels set in the past.
    """
    tags = [_words_of_tag(tag) for tag in genres]
    if any(tag in _SURELY_TRUE for tag in tags):
        return True
    if any(tag & _INVENTED for tag in tags):
        return False
    return True if any(tag & _TRUE for tag in tags) else None


@dataclass(frozen=True)
class Kind:
    """The kind of book an idea is.

    Attributes:
        true_story: Whether it names a kind of true story ("narrative history", "memoir").
        genres: The tags that name it, by its last word that a tag says: "cosy fantasy novel" is named by
            "Cozy Fantasy" and by "Fantasy". Empty when no genre names it ("heist novel").
        broad: Those of them that so many books carry that they say little ("Fantasy" is on half).
        beside: The words of a second genre it names, which a book must have as well ("science fiction comedy").
    """

    true_story: bool
    genres: frozenset[str]
    broad: frozenset[str] = frozenset()
    beside: frozenset[str] = frozenset()

    def of(self, genres: Collection[str]) -> KindSays:
        """What a book's genres say: it is of this kind, broadly so, of another, or they do not tell.

        "Unknown" is no reason to refuse a book: a quarter of the catalog has no genre that names a kind.
        """
        true = true_or_novel(genres)
        if self.true_story:
            return "unknown" if true is None else "same" if true else "other"
        if true or not self.genres:
            return "other" if true else "unknown"
        if carried := self.genres.intersection(genres):
            both = self.beside <= _union(map(_words_of_tag, genres))
            return "same" if carried - self.broad and both else "broadly"
        return "other" if any(genre_key(tag) not in NOT_A_KIND_KEYS for tag in genres) else "unknown"


def read_kind(kind: str, dictionary: Dictionary) -> Kind:
    """The kind an idea names, in the catalog's genres."""
    said = words(kind)
    a_novel = not _INVENTED.isdisjoint(said) or _NOVEL.search(kind.lower())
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
    carriers = dictionary.genre_books
    if sum(carriers.get(tag, 0) for tag in tags) < _STEADY_BOOKS:
        return Kind(true_story=False, genres=frozenset())
    beside = _union(said for tag, said in naming.items() if last not in said and carriers[tag] >= _STEADY_BOOKS)
    broad = frozenset(tag for tag in tags if says_little(carriers[tag], dictionary.books))
    return Kind(true_story=False, genres=tags, broad=broad, beside=beside)
