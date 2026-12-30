"""Run the real catalog search without a database, keeping every statement it issues (GH #334).

`search_internal_database` opens a session, issues its statements and ranks what comes back.
Here the session is a real SQLAlchemy one whose statements never reach a driver: a
`do_orm_execute` hook compiles each for Postgres, records its text and parameters, and answers
from a small made-up catalog (`FakeCatalog`). So a unit test can compare the SQL of two searches
byte for byte, and can check the Python ranking on rows Postgres would have scored. The SQL
itself runs only in CI (`test_genre_search_db.py`, `test_internal_retrieval.py`).
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from uuid import UUID

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine.result import IteratorResult, SimpleResultMetaData
from sqlalchemy.orm import Session
from sqlalchemy.sql.compiler import FROM_LINTING, WARN_LINTING

from agentic_librarian.mcp import server
from agentic_librarian.pitches import service as pitches
from agentic_librarian.scouts.trope_manager import TropeManager

READER = UUID("00000000-0000-4000-8000-0000000000a1")

# Three numbers stand in for an embedding; the pgvector type is never bound here.
VECTORS: dict[str, list[float]] = {}


def work_id(n: int) -> UUID:
    """A made-up work id; ids order by ``n``."""
    return UUID(f"00000000-0000-4000-8000-{n:012d}")


def trope_id(n: int) -> UUID:
    """A made-up trope id."""
    return UUID(f"10000000-0000-4000-8000-{n:012d}")


def tag_id(n: int) -> UUID:
    """A made-up style-tag id."""
    return UUID(f"20000000-0000-4000-8000-{n:012d}")


@dataclass(frozen=True)
class Statement:
    """One statement as Postgres would be sent it.

    Attributes:
        sql: The text compiled for Postgres.
        params: Its bound values, made JSON-able: ids as text (lists of them sorted, since they
            come from sets), and the one time value as a fixed word.
    """

    sql: str
    params: dict


@dataclass
class FakeCatalog:
    """What the made-up database answers.

    Attributes:
        trope_scores: ``(work, score)`` rows of the trope statement of a search without genres.
        genre_scores: ``(work, score, raw score)`` rows of the trope statement with genres.
        carries: ``(work, folded genre)`` rows of the genre pre-query, for keys that were asked.
        last_read: ``(work, latest finish date)`` rows of the reader's history.
        on_list: Works on the reader's To Read list.
        style: ``(work, tag number, provenance)`` for the tagged works. Tag 1 is "Dry", tag 2
            "Fast-Paced", tag 3 "Wry".
        distances: For each exclusion text, ``(work, distance)`` rows.
    """

    trope_scores: Sequence[tuple[UUID, float]] = ()
    genre_scores: Sequence[tuple[UUID, float, float]] = ()
    carries: Sequence[tuple[UUID, str]] = ()
    last_read: Sequence[tuple[UUID, date]] = ()
    on_list: Sequence[UUID] = ()
    style: Sequence[tuple[UUID, int, str]] = ()
    distances: dict[str, Sequence[tuple[UUID, float]]] = field(default_factory=dict)

    def nearest(self) -> list[int]:
        """The tropes the nearest-tropes query names."""
        return [1, 2, 3]

    def trope_rows(self, _bound: Bound) -> list[tuple[UUID, float]]:
        """What the trope statement without genres returns."""
        return list(self.trope_scores)

    def genre_rows(self, _bound: Bound) -> list[tuple[UUID, float, float]]:
        """What the trope statement with genres returns."""
        return list(self.genre_scores)

    def exclusion_rows(self, text: str) -> list[tuple[UUID, float]]:
        """How close each work comes to one exclusion."""
        return list(self.distances.get(text, ()))


@dataclass(frozen=True)
class Bound:
    """The ids and the limit a trope statement was sent with.

    Attributes:
        near: The nearest tropes.
        wanted: The works that carry a wanted genre; empty without genres.
        held: The works that may not be returned.
        limit: How many rows it may return; None for all of them.
    """

    near: frozenset[str]
    wanted: frozenset[str]
    held: frozenset[str]
    limit: int | None


@dataclass
class LinkedCatalog(FakeCatalog):
    """A catalog given by its trope links, scored as the two trope statements score it.

    The rule is written out a second time here, in Python, so a search can be checked on many
    generated catalogs without a database. `test_genre_search_db.py` checks the SQL itself.

    Attributes:
        links: For each work, ``(trope number, relevance)`` per link.
        to_target: Each trope's distance from the search's target.
        to_exclusion: For each exclusion text, each trope's distance from it.
        near_count: How many tropes the nearest-tropes query returns.
    """

    links: Mapping[UUID, Sequence[tuple[int, float]]] = field(default_factory=dict)
    to_target: Mapping[int, float] = field(default_factory=dict)
    to_exclusion: Mapping[str, Mapping[int, float]] = field(default_factory=dict)
    near_count: int = 3

    def nearest(self) -> list[int]:
        return sorted(self.to_target, key=lambda n: (self.to_target[n], n))[: self.near_count]

    def _scores(self, bound: Bound) -> Iterator[tuple[UUID, dict[int, float]]]:
        for work, links in self.links.items():
            if str(work) not in bound.held:
                yield work, {n: self.to_target[n] * (2.0 - relevance) for n, relevance in links}

    def trope_rows(self, bound: Bound) -> list[tuple[UUID, float]]:
        rows = [
            (work, min(near))
            for work, scores in self._scores(bound)
            if (near := [s for n, s in scores.items() if str(trope_id(n)) in bound.near])
        ]
        return sorted(rows, key=lambda row: (row[1], str(row[0])))[: bound.limit]

    def genre_rows(self, bound: Bound) -> list[tuple[UUID, float, float]]:
        rows = []
        for work, scores in self._scores(bound):
            near = [s for n, s in scores.items() if str(trope_id(n)) in bound.near]
            if str(work) in bound.wanted:
                best = min(scores.values())
                rows.append((work, best * server.GENRE_FACTOR, min(near) if near else best))
            elif near:
                rows.append((work, min(near), min(near)))
        return sorted(rows, key=lambda row: (row[1], str(row[0])))[: bound.limit]

    def exclusion_rows(self, text: str) -> list[tuple[UUID, float]]:
        to = self.to_exclusion.get(text, {})
        return [(work, min(to[n] for n, _ in links)) for work, links in self.links.items() if to and links]


TAGS = {1: ("tone", "Dry", "dry"), 2: ("pacing", "Fast-Paced", "fast paced"), 3: ("tone", "Wry", "wry")}


def _plain(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return "<now minus the cooldown>"
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [_plain(v) for v in value]
        return sorted(items) if items and all(isinstance(v, str) for v in items) else items
    return value


def compiled(statement: object) -> Statement:
    """``statement`` compiled for Postgres, failing on a FROM list that joins nothing.

    The engine runs that check only when it executes, so it is switched on here: SQLAlchemy
    reports a cartesian product as a warning, which this suite treats as an error.
    """
    dialect = postgresql.dialect()
    text = dialect.statement_compiler(dialect, statement, linting=FROM_LINTING | WARN_LINTING)
    return Statement(str(text), {name: _plain(value) for name, value in text.params.items()})


def _ids_in(statement: Statement, pattern: str) -> frozenset[str]:
    found = re.search(pattern + r" \(__\[POSTCOMPILE_(\w+)\]\)", statement.sql)
    return frozenset(statement.params[found[1]]) if found else frozenset()


def _bound(statement: Statement) -> Bound:
    limit = re.search(r"LIMIT %\((\w+)\)s", statement.sql)
    return Bound(
        near=_ids_in(statement, r"work_tropes\.trope_id IN"),
        wanted=_ids_in(statement, r"work_tropes\.work_id IN"),
        held=_ids_in(statement, r"work_tropes\.work_id NOT IN"),
        limit=statement.params[limit[1]] if limit else None,
    )


def _result(keys: Sequence[str], rows: Sequence[tuple]) -> IteratorResult:
    return IteratorResult(SimpleResultMetaData(list(keys)), iter(rows))


class SearchHarness:
    """The recorded statements of the searches a test runs, and what answers them."""

    def __init__(self, catalog: FakeCatalog) -> None:
        self.catalog = catalog
        self.statements: list[Statement] = []
        self.embedded_with_sessions_open: list[int] = []
        self.open_sessions = 0
        self._engine = create_engine("postgresql+psycopg2://nobody@localhost/none")

    def embed(self, _model: str, text: str) -> list[float]:
        """The fake embedder: a stable vector per text."""
        self.embedded_with_sessions_open.append(self.open_sessions)
        return VECTORS.setdefault(text, [float(len(VECTORS) + 1), 0.5, 0.25])

    @contextmanager
    def get_session(self) -> Iterator[Session]:
        """A session whose statements are recorded and answered, never sent."""
        session = Session(self._engine)
        event.listen(session, "do_orm_execute", self._answer)
        self.open_sessions += 1
        try:
            yield session
        finally:
            self.open_sessions -= 1
            session.close()

    def _answer(self, state: object) -> IteratorResult:
        statement = compiled(state.statement)
        self.statements.append(statement)
        return self._rows(statement)

    def _rows(self, statement: Statement) -> IteratorResult:
        sql, catalog = statement.sql, self.catalog
        if "FROM to_read" in sql:
            return _result(["work_id"], [(w,) for w in catalog.on_list])
        if "FROM suggestions" in sql:
            return _result(["work_id", "turn_id", "id"] if "turn_id" in sql else ["work_id"], [])
        if "unnest" in sql:
            asked = next(v for v in statement.params.values() if isinstance(v, list))
            return _result(["id", "key"], [row for row in catalog.carries if row[1] in asked])
        if "reading_history" in sql:
            return _result(["work_id", "last_read"], list(catalog.last_read))
        if "raw_score" in sql:
            return _result(["work_id", "score", "raw_score"], catalog.genre_rows(_bound(statement)))
        if "FROM work_tropes" in sql and "LIMIT" in sql:
            return _result(["work_id", "score"], catalog.trope_rows(_bound(statement)))
        if "FROM work_tropes" in sql:
            text = next(t for t, v in VECTORS.items() if v in statement.params.values())
            asked = _ids_in(statement, r"work_tropes\.work_id IN")
            return _result(
                ["work_id", "distance"], [row for row in catalog.exclusion_rows(text) if str(row[0]) in asked]
            )
        if "FROM tropes" in sql:
            return _result(["id"], [(trope_id(n),) for n in catalog.nearest()])
        if "FROM works" in sql:
            wanted = next(v for v in statement.params.values() if isinstance(v, list))
            keys = ["id", "title", "contributors", "genres", "moods", "description", "tropes"]
            rows = [(UUID(w), f"Book {int(w[-12:])}", [], ["History"], [], "About it.", []) for w in wanted]
            return _result(keys, rows)
        return self._style_rows(statement)

    def _style_rows(self, statement: Statement) -> IteratorResult:
        sql, tagged = statement.sql, self.catalog.style
        if "author_style_tags" in sql:
            return _result(["work_id", "vocabulary_id", "field"], [])
        if "FROM work_style_tags" in sql:
            asked = {v for values in statement.params.values() if isinstance(values, list) for v in values}
            works = {v for v in asked if v.startswith("00000000")}
            rows = [
                (w, tag_id(n), TAGS[n][0], provenance)
                for w, n, provenance in tagged
                if str(tag_id(n)) in asked and (not works or str(w) in works)
            ]
            return _result(["work_id", "vocabulary_id", "field", "provenance"], rows)
        if "match_key" in sql:
            rows = [(tag_id(n), field_name, name, key) for n, (field_name, name, key) in TAGS.items()]
            return _result(["id", "field", "name", "match_key"], rows)
        if "EXISTS" in sql:
            return _result(["exists"], [(bool(tagged),)])
        raise AssertionError(f"a statement the harness does not know: {sql}")


def install(monkeypatch: pytest.MonkeyPatch, catalog: FakeCatalog) -> SearchHarness:
    """Point the search tools at ``catalog`` for this test.

    Args:
        monkeypatch: The test's monkeypatch.
        catalog: What the made-up database answers.

    Returns:
        The harness, whose ``statements`` fill as searches run.
    """
    harness = SearchHarness(catalog)
    VECTORS.clear()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-never-used")
    monkeypatch.setattr(server, "db_manager", harness)
    monkeypatch.setattr(server, "get_cached_embedding", harness.embed)
    monkeypatch.setattr(TropeManager, "_get_embedding", lambda self, text: harness.embed("", text))
    # Filling in the vocabulary's own tag embeddings is not part of a search's ranking.
    monkeypatch.setattr(server, "_warm_tag_embeddings", lambda: None)
    return harness


def pin_today(monkeypatch: pytest.MonkeyPatch, day: date) -> None:
    """Make ``day`` the date the re-read rule judges on, as ``Clock`` does for the turn's date.

    The search calls ``reread_eligibility`` without a ``today``, so it reads the real clock. A
    module's own "today" read at import is a day behind it once a run crosses midnight UTC
    (bugs.md, 2026-12-30): pin both to one fixed day instead.

    Args:
        monkeypatch: The test's monkeypatch.
        day: The day the rule takes for today.
    """

    class Clock(date):
        @classmethod
        def today(cls) -> date:
            return day

    monkeypatch.setattr(pitches, "date", Clock)
