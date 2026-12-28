"""The reader profile's queries, inspected as Postgres SQL (GH #258; CLAUDE.md rule 4).

The app's models are Postgres-only, so nothing here executes: each statement is compiled with
the Postgres dialect and its text asserted, and ``load_inputs`` is driven with a session that
answers by statement. The statements run for real in ``test_reader_profile_db.py`` (CI).
"""

from __future__ import annotations

import dataclasses
import re
from datetime import date
from uuid import UUID

import pytest
from sqlalchemy.dialects import postgresql

from agentic_librarian.reader_profile import ranking, reads
from agentic_librarian.reader_profile.record import BookTags
from agentic_librarian.style_vocab.service import TagView
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.reader_profile_fakes import SCALE_FIELDS, TAG_FIELDS

READER = UUID("00000000-0000-4000-8000-0000000000a1")
W1, W2, W3 = (UUID(f"00000000-0000-4000-8000-00000000000{n}") for n in (1, 2, 3))


def _sql(statement) -> str:
    compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split())


def _selected(statement) -> str:
    return re.match(r"SELECT (.*?) FROM ", _sql(statement)).group(1)


ALL_STATEMENTS = {
    "history": reads.history_select(READER),
    "trope_links": reads.trope_links_select(READER),
    "catalog_counts": reads.catalog_trope_counts_select(["Found Family", "Heist"]),
    "catalog_books": reads.catalog_troped_books_select(),
    "genres": reads.genres_select(READER),
    "book_tropes": reads.book_tropes_select([W1, W2]),
    "book_genres": reads.book_genres_select([W1]),
}


def test_the_history_statement_reads_three_columns_of_this_readers_rows():
    statement = ALL_STATEMENTS["history"]
    assert _selected(statement) == "editions.work_id, reading_history.date_completed, reading_history.user_rating"
    sql = _sql(statement)
    assert "FROM reading_history JOIN editions ON editions.id = reading_history.edition_id" in sql
    assert sql.endswith(f"WHERE reading_history.user_id = '{READER}'")


def test_the_trope_statement_reads_approved_justified_links_of_this_readers_books():
    statement = ALL_STATEMENTS["trope_links"]
    assert _selected(statement) == "work_tropes.work_id, tropes.name"
    sql = _sql(statement)
    assert "JOIN tropes ON tropes.id = work_tropes.trope_id" in sql
    assert "work_tropes.justification IS NOT NULL" in sql
    assert "tropes.status = 'approved'" in sql
    assert (
        "work_tropes.work_id IN (SELECT editions.work_id FROM editions JOIN reading_history"
        f" ON reading_history.edition_id = editions.id WHERE reading_history.user_id = '{READER}')"
    ) in sql


def test_the_catalog_statements_count_each_book_once_over_approved_justified_links():
    counts = _sql(ALL_STATEMENTS["catalog_counts"])
    assert _selected(ALL_STATEMENTS["catalog_counts"]) == "tropes.name, count(distinct(work_tropes.work_id)) AS count_1"
    assert "tropes.name IN ('Found Family', 'Heist')" in counts
    assert counts.endswith("GROUP BY tropes.name")
    books = _sql(ALL_STATEMENTS["catalog_books"])
    assert _selected(ALL_STATEMENTS["catalog_books"]) == "count(distinct(work_tropes.work_id)) AS count_1"
    for sql in (counts, books):
        assert "work_tropes.justification IS NOT NULL" in sql and "tropes.status = 'approved'" in sql
        # The catalog side is every reader's books, never one reader's.
        assert "reading_history" not in sql and "user_id" not in sql


def test_the_genre_statement_reads_the_genres_of_this_readers_books():
    statement = ALL_STATEMENTS["genres"]
    assert _selected(statement) == "works.id, works.genres"
    assert f"reading_history.user_id = '{READER}'" in _sql(statement)


@pytest.mark.parametrize("name", list(ALL_STATEMENTS))
def test_no_statement_reads_a_title_an_author_a_note_or_a_description(name):
    sql = _sql(ALL_STATEMENTS[name]).lower()
    for private in ("title", "author", "user_notes", "description", "date_started", "contributor"):
        assert private not in sql, f"{name} names {private}"


def test_the_style_fields_are_the_vocabularys_scales_and_its_cloud_fields():
    scale_fields, tag_fields = reads.style_fields()
    assert scale_fields == SCALE_FIELDS
    assert tag_fields == TAG_FIELDS
    # The kind-of-humor field is a pick-several field the style cloud leaves out; so does this.
    humor_style = SEED_VOCABULARY.get(Entity.WORK, "humor_style")
    assert humor_style is not None and not humor_style.is_scale and "humor_style" not in tag_fields


class _Result:
    def __init__(self, rows: list) -> None:
        self._rows = rows

    def all(self) -> list:
        return self._rows

    def scalar(self) -> object:
        return self._rows[0][0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _AnsweringSession:
    """Answers each of the profile's statements by what it selects, and keeps what was asked."""

    def __init__(self, answers: dict[str, list]) -> None:
        self._answers = answers
        self.asked: list[str] = []

    def execute(self, statement) -> _Result:
        selected = _selected(statement)
        self.asked.append(selected)
        return _Result(self._answers[selected])


HISTORY = "editions.work_id, reading_history.date_completed, reading_history.user_rating"
LINKS = "work_tropes.work_id, tropes.name"
CATALOG_COUNTS = "tropes.name, count(distinct(work_tropes.work_id)) AS count_1"
CATALOG_BOOKS = "count(distinct(work_tropes.work_id)) AS count_1"
GENRES = "works.id, works.genres"


def test_load_inputs_hands_the_rows_to_the_pure_functions(monkeypatch):
    session = _AnsweringSession(
        {
            HISTORY: [(W1, date(2026, 1, 1), 5), (W1, date(2020, 1, 1), 2), (W2, date(2025, 1, 1), None)],
            LINKS: [(W1, "Heist"), (W2, "Heist"), (W2, "Found Family")],
            CATALOG_COUNTS: [("Heist", 4), ("Found Family", 30)],
            CATALOG_BOOKS: [(99,)],
            GENRES: [(W1, ["Mystery"]), (W2, None)],
        }
    )
    asked_for: list = []

    def work_style_tags(given_session, work_ids):
        asked_for.append((given_session, sorted(work_ids, key=str)))
        return {
            W1: {"pacing": [TagView("Measured", "evidence", 1)], "tone": [TagView("Atmospheric", "memory")]},
            W2: {},
        }

    monkeypatch.setattr(reads.style_reads, "work_style_tags", work_style_tags)

    inputs = reads.load_inputs(session, READER)

    assert inputs == ranking.ProfileInputs(
        reads=[(W1, date(2026, 1, 1), 5), (W1, date(2020, 1, 1), 2), (W2, date(2025, 1, 1), None)],
        trope_links=[(W1, "Heist"), (W2, "Heist"), (W2, "Found Family")],
        catalog=ranking.Catalog({"Heist": 4, "Found Family": 30}, 99),
        genres_by_book={W1: ["Mystery"], W2: None},
        style_by_book={W1: {"pacing": ["Measured"], "tone": ["Atmospheric"]}, W2: {}},
        scale_fields=SCALE_FIELDS,
        tag_fields=TAG_FIELDS,
    )
    assert session.asked == [HISTORY, LINKS, CATALOG_COUNTS, CATALOG_BOOKS, GENRES]
    assert asked_for == [(session, [W1, W2])]
    # The profile these inputs give: one book rated 5 at its latest read, one unrated.
    profile = ranking.build_profile(inputs)
    assert (profile["books_read"], profile["books_rated"]) == (2, 1)
    assert profile["tropes"][0] == {"trope": "Heist", "books": 2, "liked": 1, "rated_low": 0}


def test_the_catalog_counts_can_be_left_out_and_nothing_else_changes(monkeypatch):
    """A book's record (GH #334) does not rank, so it does not pay for the two catalog counts."""
    answers = {
        HISTORY: [(W1, date(2026, 1, 1), 5)],
        LINKS: [(W1, "Heist")],
        CATALOG_COUNTS: [("Heist", 4)],
        CATALOG_BOOKS: [(99,)],
        GENRES: [(W1, ["Mystery"])],
    }
    monkeypatch.setattr(reads.style_reads, "work_style_tags", lambda _session, _ids: {})
    with_counts, without = _AnsweringSession(answers), _AnsweringSession(answers)

    full = reads.load_inputs(with_counts, READER)
    light = reads.load_inputs(without, READER, catalog_counts=False)

    assert without.asked == [HISTORY, LINKS, GENRES]
    assert light == dataclasses.replace(full, catalog=ranking.Catalog({}, 0))
    assert full.catalog == ranking.Catalog({"Heist": 4}, 99)


def test_a_reader_with_no_history_is_one_statement_and_nothing_else(monkeypatch):
    session = _AnsweringSession({HISTORY: []})
    monkeypatch.setattr(
        reads.style_reads, "work_style_tags", lambda *a: pytest.fail("no style read for a reader with no books")
    )

    inputs = reads.load_inputs(session, READER)

    assert session.asked == [HISTORY]
    assert ranking.build_profile(inputs) == {
        "books_read": 0,
        "books_rated": 0,
        "basis": "thin",
        "tropes": [],
        "genres": [],
        "style": {"books_tagged": 0, "usual": {}, "tags": []},
    }


def test_a_reader_with_no_trope_on_any_book_skips_the_catalog_counts(monkeypatch):
    session = _AnsweringSession({HISTORY: [(W3, date(2026, 1, 1), 4)], LINKS: [], GENRES: [(W3, ["Essays"])]})
    monkeypatch.setattr(reads.style_reads, "work_style_tags", lambda *a: {})

    inputs = reads.load_inputs(session, READER)

    assert session.asked == [HISTORY, LINKS, GENRES]
    assert inputs.catalog == ranking.Catalog({}, 0)
    assert ranking.build_profile(inputs)["genres"] == [{"genre": "Essays", "books": 1}]


def test_the_catalog_names_are_asked_for_in_a_fixed_order():
    sql = _sql(reads.catalog_trope_counts_select({"Zeta", "Alpha", "Mid"}))
    assert "tropes.name IN ('Alpha', 'Mid', 'Zeta')" in sql


# --- what the books the reader may be offered carry (GH #334) -----------------------------------------


def test_a_candidates_tropes_are_read_by_the_rule_the_readers_are():
    """Approved and justified links only, for exactly the works asked about, and no reader."""
    sql, genres = _sql(ALL_STATEMENTS["book_tropes"]), _sql(ALL_STATEMENTS["book_genres"])
    assert _selected(ALL_STATEMENTS["book_tropes"]) == LINKS
    assert f"work_tropes.work_id IN ('{W1}', '{W2}')" in sql
    assert "work_tropes.justification IS NOT NULL" in sql and "tropes.status = 'approved'" in sql
    assert _selected(ALL_STATEMENTS["book_genres"]) == GENRES and genres.endswith(f"WHERE works.id IN ('{W1}')")
    for text in (sql, genres):
        assert "reading_history" not in text and "user_id" not in text


def test_load_book_tags_gives_each_work_its_genres_tropes_and_listed_style_tags(monkeypatch):
    session = _AnsweringSession(
        {GENRES: [(W1, ["Fantasy", "War"]), (W2, None)], LINKS: [(W1, "Heist"), (W1, "Found Family"), (W2, "Heist")]}
    )
    asked_styles = []

    def work_style_tags(given_session, work_ids):
        asked_styles.append((given_session, set(work_ids)))
        # W2 is not style-tagged. A scale and the kind of humor are no tags of the profile's list.
        fields = {"pacing": ["Brisk"], "tone": ["Dark", "Gritty"], "humor_style": ["Dry"], "perspective": ["Dual POV"]}
        return {W1: {name: [TagView(tag, "evidence") for tag in tags] for name, tags in fields.items()}}

    monkeypatch.setattr(reads.style_reads, "work_style_tags", work_style_tags)

    tags = reads.load_book_tags(session, [W1, W2, W3, W1])

    assert tags == {
        W1: BookTags(
            genres=["Fantasy", "War"], tropes=["Heist", "Found Family"], styles=["Dual POV", "Dark", "Gritty"]
        ),
        W2: BookTags(genres=[], tropes=["Heist"], styles=[]),
        W3: BookTags(genres=[], tropes=[], styles=[]),
    }
    assert session.asked == [GENRES, LINKS]
    assert asked_styles == [(session, {W1, W2, W3})]


def test_load_book_tags_of_nothing_asks_nothing():
    session = _AnsweringSession({})
    assert reads.load_book_tags(session, []) == {}
    assert session.asked == []
