"""The genres the Analyst may name, read from the catalog (GH #334, ADR-112).

With genre search on, the Analyst names the kinds of book to look for as genre tags, from a
list in its prompt. The list is what the catalog holds on enough works to be worth asking for:
each genre on ``GENRE_MIN_WORKS`` works or more, counted over its spellings
(``etl.genre_match.genre_key``) and written in the commonest one, without the tags that sit on
every kind of book. It guides the Analyst and limits nothing: a search matches any genre that
any work carries.

It is loaded and cached as the style tags are (``loaded_cache``), and only with the switch on.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentic_librarian.agents import loaded_cache, switches
from agentic_librarian.agents.loaded_cache import WARM_WAIT_SECONDS, LoadedCache, bound_load, database_manager
from agentic_librarian.db.models import Work
from agentic_librarian.etl.genre_match import genre_key

logger = logging.getLogger(__name__)

# Two thirds of the catalog's tags are on one work each (places, cast, reading-list labels).
# From five works up they are genres, and they are 87% of the tag uses (measured on the eval's
# copy of the catalog, 2026-12-26).
GENRE_MIN_WORKS = 5

# An audience, or no kind at all: each sits on histories and romances alike, so asking for one
# would lift books of every kind.
NOT_A_KIND = ("Fiction", "Young Adult", "Adult", "Juvenile Fiction", "Juvenile Nonfiction")
_NOT_A_KIND_KEYS = frozenset(genre_key(name) for name in NOT_A_KIND)

# The list goes into an instruction as one comma-separated line, and genre tags come from
# outside sources. ADK fills "{name}" in an instruction from the session and fails the turn when
# it cannot.
_NOT_IN_A_NAME = frozenset("{},")
MAX_GENRE_NAME_CHARS = 60

# Stands in when the database has not answered: the list the rule gives on the eval's copy of
# the catalog of 2026-12-15.
SEED_GENRES: tuple[str, ...] = (
    "Action",
    "Action & Adventure",
    "Adventure",
    "Aliens",
    "Biography",
    "Biography & Autobiography",
    "Classics",
    "Comics",
    "Comics Graphic Novels",
    "Contemporary",
    "Contemporary Romance",
    "Cozy Fantasy",
    "Crime",
    "Dark",
    "Dark Academia",
    "Dark Fantasy",
    "Dark Romance",
    "Detective And Mystery Stories",
    "Dystopia",
    "Dystopian",
    "Enemiestolovers",
    "Epic",
    "Epic Fantasy",
    "Espionage",
    "Fae",
    "Fantasy",
    "Fantasy Humour",
    "Fantasy Romance",
    "Fantasy Wuxia",
    "Friendship",
    "Hard Science Fiction",
    "High Fantasy",
    "Historical",
    "History",
    "Horror",
    "Humor",
    "LGBTQ",
    "Light Novels",
    "Literary",
    "Literary Collections",
    "Litrpg",
    "Magic",
    "Military",
    "Murder",
    "Mystery",
    "Mystery Thriller",
    "Nonfiction",
    "Occult",
    "Paranormal",
    "Paranormal Romance",
    "Philosophy",
    "Police",
    "Political Science",
    "Politics",
    "Psychological Thriller",
    "Retellings",
    "Romance",
    "Romantasy",
    "Romantic Suspense",
    "Science",
    "Science Fiction",
    "Space",
    "Space Opera",
    "Spicy",
    "Spy Thriller",
    "Thriller",
    "Travel",
    "Urban Fantasy",
    "Vampires",
    "War",
    "Women",
)

_WHAT = "genres"


def closed_list(genres_per_work: Iterable[Iterable[object] | None]) -> tuple[str, ...]:
    """The genres worth offering, in name order.

    Args:
        genres_per_work: The genre tags of each work.

    Returns:
        One name per genre: the spelling on the most works, and of equally common ones the
        first in text order ("Dark Academia" before "Darkacademia"). A spelling that could not
        be written in the prompt's list is passed over.
    """
    works: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    for genres in genres_per_work:
        tags = {tag for tag in genres or () if isinstance(tag, str)}
        works.update({key for tag in tags if (key := genre_key(tag))})
        for tag in tags:
            if len(tag) <= MAX_GENRE_NAME_CHARS and tag.isprintable() and not _NOT_IN_A_NAME & set(tag):
                spellings.setdefault(genre_key(tag), Counter())[tag] += 1
    names = [
        min(spellings[key], key=lambda tag: (-spellings[key][tag], tag))
        for key, count in works.items()
        if count >= GENRE_MIN_WORKS and key in spellings and key not in _NOT_A_KIND_KEYS
    ]
    return tuple(sorted(names, key=lambda name: (name.casefold(), name)))


def read_genres(session: Session) -> tuple[str, ...]:
    """The list as the catalog in ``session``'s database gives it; may be empty."""
    return closed_list(session.execute(select(Work.genres).where(Work.genres.is_not(None))).scalars())


def load_from_database() -> tuple[str, ...]:
    """The list as the app's catalog gives it, in a session closed before returning."""
    with database_manager().get_session() as session:
        bound_load(session)
        return read_genres(session)


def require_genres(genres: tuple[str, ...]) -> tuple[str, ...]:
    """``genres``, or ValueError when the list is empty: the Analyst could then name nothing."""
    if not genres:
        raise ValueError(f"no genre is on {GENRE_MIN_WORKS} works or more")
    return genres


_CACHE: LoadedCache[tuple[str, ...]] = LoadedCache(
    load_from_database,
    seed=SEED_GENRES,
    check=require_genres,
    what=_WHAT,
    size=len,
    log=logger,
    source=database_manager,
)


def current() -> tuple[str, ...]:
    """The cached list, or the seed before the first load. Never loads."""
    return _CACHE.current()


def load_strict() -> tuple[str, ...]:
    """Load the current database's list into the process cache, or raise.

    For a measurement (the eval harness), where falling back to the seed would make the agents
    run on text other than the one recorded. Loads whatever the switch says; any failure
    propagates and nothing is cached. Blocking: call it off the event loop.
    """
    genres = require_genres(load_from_database())
    _CACHE.install(genres)
    return genres


def prime() -> None:
    """Start loading in the background, for app start-up. Nothing with the switch off. Never raises."""
    if switches.genre_search_on():
        loaded_cache.prime(_CACHE, what=_WHAT, log=logger)


async def awarm(timeout: float = WARM_WAIT_SECONDS) -> None:
    """Make sure a turn's Analyst gets a list (``loaded_cache.awarm``). Nothing with the switch
    off. Never raises.

    Args:
        timeout: Longest wait when nothing is cached, in seconds.
    """
    if switches.genre_search_on():
        await loaded_cache.awarm(_CACHE, timeout, what=_WHAT, log=logger)
