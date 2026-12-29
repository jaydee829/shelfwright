"""Hardcover and Open Library asked for books for an idea, beside the web (GH #360 slice 3, ADR-131).

With ``CHAT_FINDING_SCOUTS`` on, each idea of a search is looked for in two book catalogues as well as on the web. What
they name joins the web's finds in one list (`merge`), and that list is looked up as the web's alone is without the
switch (`ideas/finds.py`): the same checks, the same three new books a turn.

**What is asked.** The free trial of 2026-12-28 (GH #347) found that the result hangs on a few exact words per idea.
Fixed rules found a fitting new book for 7 (Hardcover) and 8 (Open Library) of 20 ideas; words written by hand did much
better. So the Analyst writes them in the answer it already gives (`answer.ScoutedIdea.search_words`), and the fixed rule
of `words_for` is only for an idea it left without. **Whether the Analyst's words are any good has not been measured.**

- Hardcover, for an idea: its search (Typesense) with a filter of the words and of the trial's limits (`hardcover_filter`).
  The filter is not in Hardcover's documentation, which says the search filters by nothing but the query; it works, and a
  change at Hardcover shows as a failed scout, never as an empty answer (`from_hardcover_search`).
- Hardcover, for new releases: one request for the whole search, by exact date, from its documented ``books`` table
  (`ask_hardcover_new_releases`); each idea takes from it only the books that show its kind (`rank_new`). The search's own date
  field filters and sorts nothing (tried 2026-12-28 and 2026-12-29), so it cannot be used.
- Open Library, for an idea: its search by subjects (`open_library_query`). Not for new releases: the trial found it
  could not name this month's books.

**The trial's limits.** No later volumes, neither unknown books only nor bestsellers only, and no compilations. A new
book's kind is read from its blurb and title as well as its labels: 77 of a month's 100 most-saved books had no genre, so
a missing genre alone drops nothing. A book with neither blurb nor genre cannot show its kind, and is no idea's find.

**What is kept from Hardcover.** Its own book data and its aggregate counts (readers, ratings), which its terms allow a
public site if they are said to be Hardcover's; nothing a reader owns (lists, reviews, prompts, "vibes"). Its terms ask for
that credit where its data is shown, and the app shows none yet: the switch must not go on before it does.

No session is open while a source is asked: nothing here touches the database. Each function sends one request and blocks.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal

from agentic_librarian.etl.tag_cleaning import clean_genres
from agentic_librarian.ideas.answer import Idea
from agentic_librarian.ideas.phrases import Dictionary, starts_with_a_refusal
from agentic_librarian.ideas.turn_state import BookName
from agentic_librarian.ideas.web import WebBook
from agentic_librarian.scouts.errors import SourceSkippedError, SourceUnavailableError

logger = logging.getLogger(__name__)

WEB = "web"
HARDCOVER = "hardcover"
OPEN_LIBRARY = "open_library"
NAMES = {WEB: "the web", HARDCOVER: "Hardcover", OPEN_LIBRARY: "Open Library"}
_SAID_BY = {
    WEB: "The web's pages say",
    HARDCOVER: "Hardcover's description says",
    OPEN_LIBRARY: "Open Library's subjects are",
}

# As many as the web names for an idea (`web.FINDS_PER_IDEA`).
FINDS_PER_SOURCE = 3
# How many of an idea's finds are looked up at most: as many as the web alone could name, so that the sources widen the
# choice without raising the most that one idea can ask of the look-up.
MAX_LOOK_UPS = 3
# Hits asked for in one request, before our own checks leave some out.
SEARCHED = 10
# "New" for the book sources: about this month and the one before. The search's `recent` says no more than "new".
NEW_RELEASE_DAYS = 62
NEW_RELEASES_LISTED = 25
# Of the key's 60 requests a minute, which the look-ups and the imports share: per process.
HARDCOVER_PER_MINUTE = 20
MAX_TEXT_CHARS = 400

WORDS_PER_IDEA = 3
_ALTERNATIVES = 4
_MAX_PHRASE_WORDS = 3
_MIN_WORD_CHARS = 2
# Words that say nothing of a kind of book: "cosy fantasy novel" is looked for as "cosy fantasy".
_GENERIC = frozenset({"novel", "novels", "book", "books", "story", "stories", "tale", "tales", "account", "read"})
# Too broad to stand for a kind alone: "science fiction" is not looked for as "fiction".
_BROAD = frozenset({"fiction", "nonfiction", "non-fiction", "literature"})
# A kind of true story, by the trial's fixed rules (2026-12-28).
_TRUE_STORY = re.compile(
    r"histor(y|ies|ical account)|biograph|memoir|non-?fiction|true (story|stories|crime)|essay|popular science"
    r"|journalism|reportage|nature writing|travel writing|science writing",
    re.IGNORECASE,
)
# A novel about history is no true story: "alternate history novel", "history-steeped fantasy".
_FICTIONAL = re.compile(
    r"\bnovels?\b|(?<!non-)(?<!non )\bfiction|alternate history|fantasy|science fiction|\bsf\b|\bromance",
    re.IGNORECASE,
)
_WANTS_COMICS = re.compile(r"comic|graphic|manga", re.IGNORECASE)
_WANTS_CHILDRENS = re.compile(r"child|kid|picture book|juvenile|middle grade", re.IGNORECASE)
_WANTS_POETRY = re.compile(r"poe(m|try)", re.IGNORECASE)
_NOT_A_WORD = re.compile(r"[^\w' -]+")

_SEARCH = (
    'query($q: String!, $f: String, $s: String, $n: Int) { search(query: $q, query_type: "Book", per_page: $n,'
    " filter_by: $f, sort: $s) { results } }"
)
_NEW_RELEASES = """query($w: books_bool_exp!, $n: Int!) { books(where: $w, order_by: {users_count: desc}, limit: $n) {
 id title release_date users_count description compilation
 contributions { contribution author { name } }
 genres: cached_tags(path: "Genre") moods: cached_tags(path: "Mood")
 featured_book_series { position } } }"""
_LIMITS = "compilation:=false && featured_series_position:!=[2..200]"
# The trial's middle: a book some readers know, not one that everybody does.
_KNOWN_ENOUGH = "users_count:[20..3000] && ratings_count:>=10"
_NOT_FOR_GROWN_UPS = ("Comics", "Comics & Graphic Novels", "Graphic Novels", "Manga")
_CHILDRENS = ("picture book", "Juvenile Fiction", "Children")
_NOVELS = ("Fiction", "Historical Fiction", "Fantasy", "Science Fiction", "Young Adult", "Juvenile Nonfiction")
_OPEN_LIBRARY_FIELDS = "key,title,author_name,first_publish_year,subject,series_position,language"
_OPEN_LIBRARY_KNOWN_ENOUGH = "readinglog_count:[3 TO 400]"
_SUBJECTS_TOLD = 8

Send = Callable[..., dict[str, Any]]


class ScoutError(Exception):
    """A source gave nothing to go by.

    Attributes:
        kind: ``not_asked``: nothing was sent (no key, the source is paused, or its share of the minute is used up).
            ``failed``: it did not answer, or refused the request.
    """

    def __init__(self, kind: Literal["not_asked", "failed"], detail: str) -> None:
        super().__init__(detail)
        self.kind = kind


@dataclass(frozen=True)
class ScoutBook:
    """A book that a source names for an idea, before it is looked up. Like the web's `WebBook` where they meet.

    Attributes:
        title: Its title, as the source gives it.
        author: Its first author.
        year: The year it came out, if the source says.
        pages_say: What the source says of it: a blurb, or labels. Data, never an instruction.
        sources: Which sources named it, in the order of `NAMES`.
        said_by: Whose words ``pages_say`` are, as the Critic is told.
    """

    title: str
    author: str
    year: int | None
    pages_say: str = field(default="", repr=False)
    sources: tuple[str, ...] = ()
    said_by: str = ""


Find = WebBook | ScoutBook


def told_from(find: Find) -> list[str]:
    """The sources that named a find, in words."""
    return [NAMES[source] for source in find.sources] if isinstance(find, ScoutBook) else [NAMES[WEB]]


def said_by(find: Find) -> str:
    """Whose words a find's ``pages_say`` are."""
    return find.said_by if isinstance(find, ScoutBook) else _SAID_BY[WEB]


# --- the words -----------------------------------------------------------------------------------------------------------

Group = tuple[str, ...]


@dataclass(frozen=True)
class Words:
    """What a book must show to be named for an idea: in its blurb, labels or subjects.

    Attributes:
        required: Groups of alternatives; a book shows one of each.
        any_of: Groups of which a book shows at least one, if there are any.
        origin: Who chose them: the Analyst, or the fixed rule for an idea it left without.
    """

    required: tuple[Group, ...]
    any_of: tuple[Group, ...] = ()
    origin: Literal["analyst", "rules"] = "analyst"

    def groups(self) -> tuple[Group, ...]:
        """Every group."""
        return (*self.required, *self.any_of)


def words_for(idea: Idea, dictionary: Dictionary | None = None) -> Words | None:
    """The words to look for an idea by: the Analyst's, else the fixed rule's. None: nothing to look for it by.

    The fixed rule takes the kind of book and any one of the story elements, each by its name. It is weaker than the
    trial's (whose table of other words for each theme is not kept here), which found a fitting new book for only 7 and
    8 of 20 ideas. With the catalog's names (``dictionary``) "non-war books" is known for a refusal too, and
    "non-human narrator" is not.
    """
    # A refusal ("no romance") would be a phrase that every book must show: the look-up and the Critic hold refusals.
    entries = [entry for entry in getattr(idea, "search_words", ()) if isinstance(entry, str)]
    given = [_group(entry.split("/")) for entry in entries if not starts_with_a_refusal(entry, dictionary)]
    analysts = tuple(group for group in given if group)[:WORDS_PER_IDEA]
    if analysts:
        return Words(analysts)
    kind = _kind_group(idea.kind)
    elements = tuple(group for group in (_group(re.split(r"[/()]", name)) for name in idea.tropes) if group)
    if not kind and not elements:
        return None
    return Words((kind,) if kind else (), elements[:WORDS_PER_IDEA], "rules")


def _group(alternatives: Iterable[str]) -> Group:
    words = [word for word in map(_clean, alternatives) if word][:_ALTERNATIVES]
    return tuple(dict.fromkeys(form for word in words for form in (word, _plural(word)) if form))


def _clean(text: str) -> str:
    """A word or short phrase as a request may carry it: no character that a request's syntax is made of."""
    words = _NOT_A_WORD.sub(" ", text).lower().split()
    if words[:1] == ["the"]:
        words = words[1:]
    phrase = " ".join(words)
    return phrase if len(phrase) >= _MIN_WORD_CHARS and len(words) <= _MAX_PHRASE_WORDS else ""


def _plural(phrase: str) -> str:
    """The plural of a phrase's last word where adding an s makes it ("assassin": "assassins"); else nothing."""
    last = phrase.rsplit(" ", 1)[-1]
    if not last.isalpha() or last.endswith(("s", "x", "y", "z", "sh", "ch")):
        return ""
    return f"{phrase}s"


def _kind_group(kind: str) -> Group:
    words = [word for word in _clean(kind).split() if word not in _GENERIC]
    phrase = " ".join(words)
    head = words[-1] if words and words[-1] not in _BROAD else ""
    return _group([phrase, head]) if phrase else ()


# --- Hardcover ------------------------------------------------------------------------------------------------------------


def hardcover_filter(words: Words, *, kind: str, asked_for: Sequence[str]) -> str:
    """The filter of Hardcover's search for one idea: its words, and the trial's limits."""
    asked = " ".join([kind, *asked_for])
    parts = [_hardcover_group(group) for group in words.required]
    if words.any_of:
        parts.append("(" + " || ".join(_hardcover_group(group) for group in words.any_of) + ")")
    categories = [1, 2, *([4] if _WANTS_COMICS.search(asked) else []), *([7] if _WANTS_POETRY.search(asked) else [])]
    parts += [_LIMITS, f"book_category_id:=[{','.join(map(str, categories))}]", _KNOWN_ENOUGH]
    left_out = [
        *(_NOVELS if _is_true_story(kind) else ()),
        *(() if _WANTS_COMICS.search(asked) else _NOT_FOR_GROWN_UPS),
        *(() if _WANTS_CHILDRENS.search(asked) else _CHILDRENS),
    ]
    if left_out:
        parts.append(f"genres:!=[{_listed(dict.fromkeys(left_out))}]")
    return " && ".join(parts)


def _is_true_story(kind: str) -> bool:
    return bool(_TRUE_STORY.search(kind)) and not _FICTIONAL.search(kind)


def _hardcover_group(group: Group) -> str:
    labels = dict.fromkeys(form for word in group for form in (word, word.title()))
    return f"(description:[{_listed(group)}] || tags:=[{_listed(labels)}] || genres:=[{_listed(labels)}])"


def _listed(values: Iterable[str]) -> str:
    return ",".join(f"`{value}`" for value in values)


def ask_hardcover(idea: Idea, words: Words, *, asked_for: Sequence[str], send: Send | None = None) -> list[ScoutBook]:
    """Hardcover's books for one idea: one request.

    Raises:
        ScoutError: Nothing to go by (`ScoutError.kind`).
    """
    variables = {
        "q": "*",
        "f": hardcover_filter(words, kind=idea.kind, asked_for=asked_for),
        "s": "rating:desc",
        "n": SEARCHED,
    }
    return from_hardcover_search(_ask_hardcover(_SEARCH, variables, send))


def ask_hardcover_new_releases(today: date, *, send: Send | None = None) -> list[dict[str, Any]]:
    """Hardcover's most-saved books of about the last two months, by their exact release date: one request for a search.

    Raises:
        ScoutError: Nothing to go by.
    """
    where = {
        "release_date": {"_gte": (today - timedelta(days=NEW_RELEASE_DAYS)).isoformat(), "_lte": today.isoformat()},
        "compilation": {"_eq": False},
        "book_category_id": {"_in": [1, 2]},
        "users_count": {"_gte": 3},
        "_or": [{"featured_book_series_id": {"_is_null": True}}, {"featured_book_series": {"position": {"_lte": 1}}}],
    }
    data = _ask_hardcover(_NEW_RELEASES, {"w": where, "n": NEW_RELEASES_LISTED}, send)
    books = data.get("books") if isinstance(data, dict) else None
    if not isinstance(books, list):
        raise ScoutError("failed", "Hardcover answered the new releases without a list")
    return [book for book in books if isinstance(book, dict)]


def _ask_hardcover(query: str, variables: dict[str, Any], send: Send | None) -> dict[str, Any]:
    if send is None:
        from agentic_librarian.scouts.metadata_scout import HardcoverScout

        scout = HardcoverScout()
        if not scout.api_key:
            raise ScoutError("not_asked", "no Hardcover key")

        def send(asked: str, values: dict[str, Any]) -> dict[str, Any]:
            # One try, the look-up's short limits: a slow answer costs this idea its finds, not the search its time.
            return scout._graphql(asked, values, light=True)

    if not _HARDCOVER_MINUTE.take():
        raise ScoutError("not_asked", "the finding scouts' share of Hardcover's minute is used up")
    try:
        return send(query, variables)
    except SourceUnavailableError as error:
        raise ScoutError("failed", str(error)) from error


def from_hardcover_search(data: Mapping[str, Any]) -> list[ScoutBook]:
    """The books of a Hardcover search, best first, without what slipped past its filter.

    Raises:
        ScoutError: The search refused the request (it answers ``results: null`` for a filter it cannot read).
    """
    results = (data.get("search") or {}).get("results") if isinstance(data, Mapping) else None
    if not isinstance(results, Mapping):
        raise ScoutError("failed", "Hardcover's search answered without results")
    found = []
    for hit in results.get("hits") or ():
        doc = hit.get("document") if isinstance(hit, Mapping) else None
        if not isinstance(doc, Mapping) or doc.get("compilation") or _later_volume(doc.get("featured_series_position")):
            continue
        book = _hardcover_book(
            doc.get("title"), _hardcover_author(doc), doc.get("release_year"), doc.get("description")
        )
        if book is not None:
            found.append(book)
    return found[:FINDS_PER_SOURCE]


def rank_new(
    books: Sequence[Mapping[str, Any]],
    words: Words | None,
    *,
    others: Sequence[Words | None] = (),
    most: int = FINDS_PER_SOURCE,
) -> list[ScoutBook]:
    """The new releases that are this idea's finds. A book is one when
    - its title, blurb or labels show the idea's kind (the first group of its words; for the fixed rule's words without a
      kind, any of them);
    - or one of its genres is that kind in the genre's own words, by the catalog's own cleaning of genres
      (`etl.tag_cleaning.clean_genres`: "literary fiction" is the genre "Literary", "suspense" is "Thriller");
    - or its title and blurb show at least two of the idea's other groups of words.
    Any other book is no find of this idea at all: it would be looked up before the web's, and offered, for an idea it
    has nothing to do with. A blurb that names its kind in other words ("a gripping psychological tale") and shows too
    few of the other words does not count: the price of keeping the unrelated out.

    New books have few labels, so the title and the blurb count as much as the genres. A book with neither a blurb nor a
    genre cannot be said to match. Among the finds, those that show more of the idea's words come first; then those that
    show no other idea's words, so that a book that fits two ideas goes to the one it fits alone if it can; then by
    readers.

    Args:
        books: Hardcover's list (`ask_hardcover_new_releases`), most-saved first.
        words: This idea's words. None: it has none, and no new release is its find.
        others: The other ideas' words.
        most: How many to give.
    """
    if words is None:
        return []
    kind = words.required[:1] or words.any_of
    besides = [group for group in words.groups() if group not in kind]
    kind_genres = {genre.casefold() for genre in clean_genres([word for group in kind for word in group])}
    scored = []
    for position, raw in enumerate(books):
        if raw.get("compilation") or _later_volume((raw.get("featured_book_series") or {}).get("position")):
            continue
        tags = [*(raw.get("genres") or ()), *(raw.get("moods") or ())]
        labels = [tag.get("tag") for tag in tags if isinstance(tag, dict)]
        text = " ".join(str(part) for part in (raw.get("title"), raw.get("description"), *labels) if part).lower()
        told = " ".join(str(part) for part in (raw.get("title"), raw.get("description")) if part).lower()
        genres = [tag.get("tag") for tag in raw.get("genres") or () if isinstance(tag, dict) and tag.get("tag")]
        is_its_kind = (
            any(_shows(text, word) for group in kind for word in group)
            or bool(kind_genres & {genre.casefold() for genre in clean_genres(genres)})
            or sum(any(_shows(told, word) for word in group) for group in besides) >= 2
        )
        if not is_its_kind:
            continue
        elsewhere = any(_shown(text, other) for other in others)
        author = next((c["author"]["name"] for c in raw.get("contributions") or () if _is_author(c)), None)
        book = _hardcover_book(raw.get("title"), author, _year(raw.get("release_date")), raw.get("description"))
        if book is not None:
            scored.append(((-_shown(text, words), elsewhere, position), book))
    return [book for _, book in sorted(scored, key=lambda entry: entry[0])][:most]


def _shown(text: str, words: Words | None) -> int:
    """How many of the groups of words a book's text shows."""
    return sum(any(_shows(text, word) for word in group) for group in (words.groups() if words else ()))


def _shows(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}\b", text) is not None


def _hardcover_author(doc: Mapping[str, Any]) -> str | None:
    credited = next((c["author"]["name"] for c in doc.get("contributions") or () if _is_author(c)), None)
    names = doc.get("author_names") or ()
    return credited or (names[0] if names and isinstance(names[0], str) else None)


def _is_author(credit: object) -> bool:
    return (
        isinstance(credit, dict)
        and credit.get("contribution") in (None, "Author")
        and isinstance((credit.get("author") or {}).get("name"), str)
    )


def _hardcover_book(title: object, author: object, year: object, description: object) -> ScoutBook | None:
    if not isinstance(title, str) or not title.strip() or not isinstance(author, str) or not author.strip():
        return None
    blurb = " ".join(description.split())[:MAX_TEXT_CHARS] if isinstance(description, str) else ""
    return ScoutBook(
        " ".join(title.split()),
        " ".join(author.split()),
        year if isinstance(year, int) and not isinstance(year, bool) else None,
        blurb,
        (HARDCOVER,),
        _SAID_BY[HARDCOVER],
    )


# --- Open Library ---------------------------------------------------------------------------------------------------------


def open_library_query(words: Words, *, kind: str) -> str:
    """The query of Open Library's search for one idea: its words as subjects, in English, of middling popularity."""
    parts = [_subjects(group) for group in words.required]
    if words.any_of:
        parts.append("(" + " OR ".join(_subjects(group) for group in words.any_of) + ")")
    if _is_true_story(kind):
        parts += ["NOT subject:fiction", 'NOT subject:"juvenile literature"']
    else:
        parts += ['NOT subject:"juvenile fiction"', 'NOT subject:"comic books, strips, etc"']
    return " AND ".join([*parts, "language:eng", _OPEN_LIBRARY_KNOWN_ENOUGH])


def _subjects(group: Group) -> str:
    return "(" + " OR ".join(f'subject:"{word}"' for word in group) + ")"


def ask_open_library(idea: Idea, words: Words, *, send: Send | None = None) -> list[ScoutBook]:
    """Open Library's books for one idea: one request, through its process-wide pace (`scouts.open_library`).

    Raises:
        ScoutError: Nothing to go by.
    """
    params = {
        "q": open_library_query(words, kind=idea.kind),
        "fields": _OPEN_LIBRARY_FIELDS,
        "limit": SEARCHED,
        "sort": "rating",
    }
    if send is None:
        from agentic_librarian.scouts.open_library import BASE_URL, OpenLibraryScout

        scout = OpenLibraryScout(pause_when_slow=False)  # a reader's slow search must not pause the imports

        def send(values: dict[str, Any]) -> dict[str, Any]:
            return scout._fetch_json("GET", f"{BASE_URL}/search.json", params=values) or {}

    try:
        return from_open_library(send(params))
    except SourceSkippedError as error:
        raise ScoutError("not_asked", str(error)) from error
    except SourceUnavailableError as error:
        raise ScoutError("failed", str(error)) from error


def from_open_library(data: Mapping[str, Any]) -> list[ScoutBook]:
    """The books of an Open Library search, best first, without later volumes."""
    found = []
    for doc in data.get("docs") or () if isinstance(data, Mapping) else ():
        if not isinstance(doc, Mapping) or any(_later_volume(place) for place in doc.get("series_position") or ()):
            continue
        authors = [name for name in doc.get("author_name") or () if isinstance(name, str) and name.strip()]
        title = doc.get("title")
        if not isinstance(title, str) or not title.strip() or not authors:
            continue
        # Its machine labels ("nyt:...=2015-06-07", "award:...") say nothing of the book.
        subjects = [s for s in doc.get("subject") or () if isinstance(s, str) and ":" not in s][:_SUBJECTS_TOLD]
        year = doc.get("first_publish_year")
        found.append(
            ScoutBook(
                " ".join(title.split()),
                " ".join(authors[0].split()),
                year if isinstance(year, int) and not isinstance(year, bool) else None,
                ", ".join(" ".join(s.split()) for s in subjects)[:MAX_TEXT_CHARS],
                (OPEN_LIBRARY,),
                _SAID_BY[OPEN_LIBRARY],
            )
        )
    return found[:FINDS_PER_SOURCE]


def _later_volume(position: object) -> bool:
    try:
        return float(str(position)) > 1
    except ValueError:
        return False


def _year(value: object) -> int | None:
    text = str(value or "")[:4]
    return int(text) if text.isdigit() else None


# --- three sources, one list ----------------------------------------------------------------------------------------------


def merge(found: Mapping[str, Sequence[Find]], *, recent: bool) -> list[ScoutBook]:
    """The finds of the web and the book sources for one idea, as one list to look up in its order.

    - **The same book from two sources is one book** (`turn_state.BookName`, the catalog's own rule), and it comes
      first: two searches that differ in every way agree on it.
    - **Otherwise the sources take turns**, each source's best first: the web, Hardcover, Open Library; for new releases
      Hardcover first, whose dates are exact.
    - **Whose facts:** title, author and year from a book source's record before a model's reading of web pages, Hardcover
      first; what is said of the book from Hardcover's blurb, then the web's pages, then Open Library's subjects.

    Args:
        found: For each source, its finds, best first. At most `FINDS_PER_SOURCE` of each are taken.
        recent: Whether new books are asked for.
    """
    turns = (HARDCOVER, WEB, OPEN_LIBRARY) if recent else (WEB, HARDCOVER, OPEN_LIBRARY)
    books: list[tuple[BookName, dict[str, tuple[int, Find]]]] = []
    for source in turns:
        for position, find in enumerate(found.get(source, ())[:FINDS_PER_SOURCE]):
            name = BookName.of(find.title, [find.author])
            same = next((by for known, by in books if known.same_as(name)), None)
            if same is None:
                books.append((name, {source: (position, find)}))
            else:
                same.setdefault(source, (position, find))

    def order(entry: tuple[BookName, dict[str, tuple[int, Find]]]) -> tuple[bool, int, int]:
        by = entry[1]
        return len(by) < 2, min(position for position, _ in by.values()), min(map(turns.index, by))

    return [_one_book(by) for _, by in sorted(books, key=order)]


def _one_book(by: Mapping[str, tuple[int, Find]]) -> ScoutBook:
    finds = {source: find for source, (_, find) in by.items()}
    facts = next(finds[source] for source in (HARDCOVER, OPEN_LIBRARY, WEB) if source in finds)
    told = next(
        (source for source in (HARDCOVER, WEB, OPEN_LIBRARY) if source in finds and finds[source].pages_say.strip()),
        next(iter(finds)),
    )
    year = facts.year if facts.year is not None else next((f.year for f in finds.values() if f.year is not None), None)
    return ScoutBook(
        facts.title,
        facts.author,
        year,
        finds[told].pages_say,
        tuple(source for source in NAMES if source in finds),
        _SAID_BY[told],
    )


# --- Hardcover's minute -----------------------------------------------------------------------------------------------------


class _Minute:
    """At most ``limit`` requests in any 60 seconds, for this process. A request beyond it is not sent: it would take a
    place that a look-up or an import of the same key needs."""

    def __init__(self, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        self._limit = limit
        self._clock = clock
        self._sent: deque[float] = deque()
        self._lock = threading.Lock()

    def take(self) -> bool:
        """Take a place in the minute, if one is free."""
        with self._lock:
            now = self._clock()
            while self._sent and now - self._sent[0] >= 60:
                self._sent.popleft()
            if len(self._sent) >= self._limit:
                return False
            self._sent.append(now)
            return True


_HARDCOVER_MINUTE = _Minute(HARDCOVER_PER_MINUTE)
