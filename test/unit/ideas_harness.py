"""A made-up library for the search of ideas (GH #347), answered in Python instead of by Postgres.

`search_for_ideas` runs as it is. Its own statements and the reader's history are recognised by the function
that builds them and answered from the books below; the holds, the second copies and the loading of the chosen
books are replaced; the place in a series is worked out by the real rule (`series.place.places`) over rows as
its statement returns them. The statements themselves are read in `test_ideas_search_sql.py` and executed in
`test/integration/test_ideas_search_db.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid5

import pytest

from agentic_librarian.db.models import TROPE_APPROVED
from agentic_librarian.ideas import search
from agentic_librarian.ideas.answer import Brainstorm, Idea
from agentic_librarian.ideas.names import CatalogNames
from agentic_librarian.series.display import LinkRow
from agentic_librarian.series.names import series_key
from agentic_librarian.series.place import SeriesRow, places

READER = UUID("00000000-0000-4000-8000-0000000000a1")
TODAY = date(2026, 12, 28)
_SPACE = UUID("00000000-0000-4000-8000-0000000000ff")

# Enough other books that none of the made-up names is on a fifth of them.
CATALOG_BOOKS = 1000


def key(name: str) -> UUID:
    """The id of a made-up book, story element or series."""
    return uuid5(_SPACE, name)


@dataclass
class Book:
    """One catalog book as a test describes it."""

    title: str
    tropes: tuple[str, ...]
    genres: tuple[str, ...] = ()
    moods: tuple[str, ...] = ()
    year: int | None = 2015
    series: tuple[str, int] | None = None
    authors: tuple[str, ...] = ("Ada Vane",)


@dataclass
class Library:
    """The catalog, one reader's side of it, and what the search asked for.

    Attributes:
        books: The catalog.
        read: The reader's history: (title, finished, rating) per read.
        held: Titles held back from every search.
        copies: {title: when the reader last finished ANOTHER copy of it}.
        gone: Titles deleted between the search and the loading of its books.
        near: {(story element, story element): distance}; any other two are 0.25 apart.
        broad: Story elements on so many books that sharing one says little.
        also_in: {title: (another series, its position there)}.
        unordered: Series whose order does not matter; every other one's does.
        asked: The names of the statements issued, in their order.
    """

    books: list[Book]
    read: list[tuple[str, date, int | None]] = field(default_factory=list)
    held: Collection[str] = ()
    copies: Mapping[str, date] = field(default_factory=dict)
    gone: Collection[str] = ()
    near: Mapping[tuple[str, str], float] = field(default_factory=dict)
    broad: Collection[str] = ()
    also_in: dict[str, tuple[str, int]] = field(default_factory=dict)
    unordered: Collection[str] = ()
    asked: list[str] = field(default_factory=list)

    def names(self) -> CatalogNames:
        """The names as `names.read_names` would load them."""
        tropes = {trope for book in self.books for trope in book.tropes}

        def count(tags: str) -> dict[str, int]:
            # Counted as in a bigger catalog: used steadily, and on less than a fifth of its books.
            found = {tag for book in self.books for tag in getattr(book, tags)}
            return {tag: 400 if tag == "Fantasy" else 50 for tag in found}

        return CatalogNames(
            tropes={name: key(name) for name in tropes},
            trope_books={name: 400 if name in self.broad else 5 for name in tropes},
            genres=count("genres"),
            moods=count("moods"),
            books=CATALOG_BOOKS,
        )

    # --- the statements -----------------------------------------------------------------------------------------

    def _carriers(self, trope_ids: Collection[UUID]) -> list[Book]:
        return [book for book in self.books if any(key(trope) in trope_ids for trope in book.tropes)]

    def _distance(self, one: str, other: str) -> float:
        if one == other:
            return 0.0
        return self.near.get((one, other), self.near.get((other, one), 0.25))

    def likeness(self, trope_ids: Collection[UUID], measured: Collection[UUID]) -> list[tuple]:
        name_of = {key(trope): trope for book in self.books for trope in book.tropes}
        return [
            (
                key(book.title),
                wanted,
                min(self._distance(name_of[wanted], trope) for trope in book.tropes),
                name_of[wanted] in book.tropes,
            )
            for book in self._carriers(trope_ids)
            for wanted in measured
        ]

    def facts(self, trope_ids: Collection[UUID]) -> list[tuple]:
        return [
            (
                key(book.title),
                book.title,
                list(book.authors) or None,
                list(book.genres) or None,
                list(book.moods) or None,
                book.year,
            )
            for book in self._carriers(trope_ids)
        ]

    def asked_tropes(self, trope_ids: Collection[UUID], asked: Collection[UUID]) -> list[tuple]:
        return [
            (key(book.title), key(trope))
            for book in self._carriers(trope_ids)
            for trope in book.tropes
            if key(trope) in asked
        ]

    def readers_books(self, user_id: UUID, work_ids: Collection[UUID], held: Collection[UUID]) -> list[tuple]:
        """Every book they read or that is held back, whoever wrote it: the search compares the authors as well."""
        assert user_id == READER and work_ids
        return [
            (
                key(book.title),
                book.title,
                list(book.authors),
                max((w for t, w, _ in self.read if t == book.title), default=None),
            )
            for book in self.books
            if key(book.title) in held or book.title in {title for title, _when, _rating in self.read}
        ]

    def places(self, _session: object, *, user_id: UUID, work_ids: Collection[UUID]) -> Mapping:
        self.asked.append("places")
        assert user_id == READER
        finished = {title for title, _when, _rating in self.read}
        links = [(book, book.series) for book in self.books if book.series]
        links += [(book, self.also_in[book.title]) for book in self.books if book.title in self.also_in]
        rows = [
            SeriesRow(
                series_id=key(series),
                series=series,
                main_books=None,
                order_matters=series not in self.unordered,
                work_id=key(book.title),
                title=book.title,
                position=Decimal(position),
                position_end=None,
                is_compilation=False,
                finished=book.title in finished,
            )
            for book, (series, position) in links
        ]
        return places(rows, work_ids)

    def links(self, _session: object, work_ids: Collection[UUID]) -> dict[UUID, list[LinkRow]]:
        """The series links of these books, as `series.display.read_links` returns them."""
        self.asked.append("links")
        found: dict[UUID, list[LinkRow]] = {work_id: [] for work_id in work_ids}
        for book in self.books:
            if key(book.title) not in found:
                continue
            for series, position in [
                *([book.series] if book.series else []),
                *filter(None, [self.also_in.get(book.title)]),
            ]:
                found[key(book.title)].append(
                    LinkRow(
                        key(book.title),
                        key(series),
                        series,
                        series_key(series),
                        (),
                        None,
                        Decimal(position),
                        None,
                        False,
                    )
                )
        return found

    def completions(self, _session: object, user_id: UUID, work_ids: list[UUID]) -> dict[UUID, date]:
        self.asked.append("completions")
        assert user_id == READER
        latest: dict[UUID, date] = {}
        for title, when in [*((title, when) for title, when, _ in self.read), *self.copies.items()]:
            latest[key(title)] = max(when, latest.get(key(title), when))
        return {work_id: latest[work_id] for work_id in work_ids if work_id in latest}

    def load(self, _session: object, work_ids: Collection[UUID]) -> dict[UUID, SimpleNamespace]:
        self.asked.append("load")
        return {
            key(book.title): SimpleNamespace(
                id=key(book.title),
                title=book.title,
                genres=list(book.genres),
                description=f"About {book.title}.",
                original_publication_year=book.year,
                contributors=[
                    *(SimpleNamespace(role="Author", author=SimpleNamespace(name=name)) for name in book.authors),
                    SimpleNamespace(role="Narrator", author=SimpleNamespace(name="Bo Reader")),
                ],
                moods=list(book.moods),
                tropes=[
                    SimpleNamespace(
                        trope=SimpleNamespace(name=name, status=TROPE_APPROVED),
                        trope_id=key(name),
                        relevance_score=0.9,
                        justification="It is one.",
                    )
                    for name in book.tropes
                ],
            )
            for book in self.books
            if key(book.title) in work_ids and book.title not in self.gone
        }


class _Session:
    """Answers the statements the harness marked; anything else is a statement no test expected."""

    def __init__(self, library: Library) -> None:
        self.library = library

    def execute(self, statement: tuple[str, Iterable[tuple]]) -> Iterable[tuple]:
        name, rows = statement
        self.library.asked.append(name)
        return rows


def _install(monkeypatch: pytest.MonkeyPatch, library: Library) -> None:
    """Let the made-up library answer the search's statements."""

    def excluded(_session: object, *, user_id: UUID) -> set[UUID]:
        library.asked.append("holds")
        assert user_id == READER
        return {key(title) for title in library.held}

    def history(user_id: UUID) -> tuple[str, list[tuple]]:
        assert user_id == READER
        return "history", [(key(title), when, rating) for title, when, rating in library.read]

    monkeypatch.setattr(search, "likeness_select", lambda *ids: ("likeness", library.likeness(*ids)))
    monkeypatch.setattr(search, "facts_select", lambda *ids: ("facts", library.facts(*ids)))
    monkeypatch.setattr(search, "asked_tropes_select", lambda *ids: ("asked", library.asked_tropes(*ids)))
    monkeypatch.setattr(search, "readers_books_select", lambda *ids: ("copies", library.readers_books(*ids)))
    monkeypatch.setattr(search, "history_select", history)
    monkeypatch.setattr(search.pitches, "excluded_work_ids", excluded)
    monkeypatch.setattr(search.pitches, "latest_completions", library.completions)
    monkeypatch.setattr(search, "read_places", library.places)
    monkeypatch.setattr(search, "read_links", library.links)
    monkeypatch.setattr(search, "_load", library.load)


def searcher(monkeypatch: pytest.MonkeyPatch) -> Callable[..., search.CatalogAnswer]:
    """``searcher(monkeypatch)(library, brainstorm, **options)`` searches a made-up library."""

    def run(library: Library, brainstorm: Brainstorm, **options) -> search.CatalogAnswer:
        _install(monkeypatch, library)
        options.setdefault("today", TODAY)
        return search.search_for_ideas(
            _Session(library), user_id=READER, brainstorm=brainstorm, names=library.names(), **options
        )

    return run


def checker(monkeypatch: pytest.MonkeyPatch) -> Callable[..., search.FoundBook | search.WhyNot | None]:
    """``checker(monkeypatch)(library, title, brainstorm, **options)`` holds one book that the web found for the
    first idea against the rules."""

    def run(library: Library, title: str, brainstorm: Brainstorm, **options) -> search.FoundBook | str | None:
        _install(monkeypatch, library)
        options.setdefault("names", library.names())
        return search.check_find(
            _Session(library),
            user_id=READER,
            work_id=key(title),
            idea=brainstorm.ideas[0],
            brainstorm=brainstorm,
            today=TODAY,
            **options,
        )

    return run


def idea(*tropes: str, kind: str = "heist novel", reach: str = "close") -> Idea:
    """An idea with these story elements."""
    return Idea(reach=reach, kind=kind, book_like="A kind of book.", why="They like it.", tropes=list(tropes))


def brainstorm(*ideas: Idea, asked_for=(), avoid=(), recent: bool = False) -> Brainstorm:
    """The Analyst's answer; ideas that are not given are ones the catalog knows nothing of."""
    unknown = [idea("nothing we hold", "nor this", f"nor that {n}") for n in range(3 - len(ideas))]
    return Brainstorm(asked_for=list(asked_for), avoid=list(avoid), recent=recent, ideas=[*ideas, *unknown])


def titles(books: Iterable[search.FoundBook]) -> list[str]:
    """The titles of found books."""
    return [book.title for book in books]
