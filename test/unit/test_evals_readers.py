"""Template readers and per-case reader copies.

The models are Postgres-only, so these tests stub the database reads and inspect what
would be written; the statements themselves are compiled with the Postgres dialect. The
round trip against a real database is test/integration/test_evals_readers_db.py.
"""

from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Date, DateTime
from sqlalchemy.dialects import postgresql

from agentic_librarian.db.models import ReadingHistory, Suggestions, ToRead, User
from agentic_librarian.evals import readers
from agentic_librarian.evals.personas import Persona, template_email
from agentic_librarian.evals.readers import (
    SHIFTED_COLUMNS,
    UNRESOLVED_LIMIT,
    ResolvedBook,
    UnresolvedHistoryError,
    clone_statements,
    edition_statement,
    seed_template_reader,
)

SEEDED_ON = date(2026, 12, 15)


class _FakeSession:
    """Records writes. Every read the seeding does is stubbed, so any execute is a write."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.executed: list[Any] = []
        self.flushes = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    def add_all(self, objs: list[Any]) -> None:
        self.added.extend(objs)

    def execute(self, statement: Any, params: Any = None) -> None:
        self.executed.append((statement, params))

    def flush(self) -> None:
        self.flushes += 1


def _persona(n: int, **extra: Any) -> Persona:
    history = [
        {"title": f"Book {i}", "author": f"Author {i}", "rating": (i % 5) + 1, "days_ago": i * 10, "format": "ebook"}
        for i in range(n)
    ]
    return Persona.model_validate(
        {"key": "cosy", "description": "d", "likes": ["x"], "dislikes": [], "history": history, **extra}
    )


@pytest.fixture()
def catalog(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], ResolvedBook]:
    """A stub catalog: resolve_book answers from this dict; anything absent does not resolve."""
    books: dict[tuple[str, str], ResolvedBook] = {}

    def resolve(session: Any, title: str, author: str, fmt: str | None = None) -> ResolvedBook | None:
        return books.get((title, author))

    monkeypatch.setattr(readers, "resolve_book", resolve)
    monkeypatch.setattr(readers, "_check_eval_session", lambda session: None)
    monkeypatch.setattr(readers, "read_seeded_on", lambda session: None)
    monkeypatch.setattr(readers, "_user_exists", lambda session, email: False)
    return books


def _stock(books: dict[tuple[str, str], ResolvedBook], persona: Persona, *, missing: set[int]) -> None:
    for i, entry in enumerate(persona.history):
        if i not in missing:
            books[(entry.title, entry.author)] = ResolvedBook(work_id=uuid4(), edition_id=uuid4(), candidates=1)


def _history_rows(session: _FakeSession) -> list[ReadingHistory]:
    return [obj for obj in session.added if isinstance(obj, ReadingHistory)]


def test_unresolved_limit_is_five_percent() -> None:
    assert UNRESOLVED_LIMIT == 0.05


def test_history_dates_are_relative(catalog: dict) -> None:
    persona = Persona.model_validate(
        {
            "key": "cosy",
            "description": "d",
            "likes": [],
            "dislikes": [],
            "history": [{"title": "Dune", "author": "Frank Herbert", "days_ago": 800}],
        }
    )
    _stock(catalog, persona, missing=set())
    session = _FakeSession()

    seed_template_reader(session, persona, seeded_on=SEEDED_ON)

    (row,) = _history_rows(session)
    assert row.date_completed == date(2024, 10, 6)
    assert (SEEDED_ON - row.date_completed).days == 800


def test_seeding_fails_loudly_on_unresolved_history(catalog: dict) -> None:
    persona = _persona(20)
    _stock(catalog, persona, missing={3, 17})
    session = _FakeSession()

    with pytest.raises(UnresolvedHistoryError) as caught:
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)

    assert caught.value.unresolved == [("Book 3", "Author 3"), ("Book 17", "Author 17")]
    assert "Book 3" in str(caught.value) and "Book 17" in str(caught.value)
    assert session.added == []
    assert session.executed == []
    assert session.flushes == 0


def test_seeding_one_unresolved_in_twenty_seeds_the_rest_and_reports_it(catalog: dict) -> None:
    persona = _persona(20)
    _stock(catalog, persona, missing={7})
    session = _FakeSession()

    report = seed_template_reader(session, persona, seeded_on=SEEDED_ON)

    assert report.resolved == 19
    assert report.unresolved == [("Book 7", "Author 7")]
    users = [obj for obj in session.added if isinstance(obj, User)]
    assert len(users) == 1
    user = users[0]
    assert user.id == report.user_id
    assert user.email == template_email("cosy")
    assert user.firebase_uid is None
    rows = _history_rows(session)
    assert len(rows) == 19
    expected = [entry for i, entry in enumerate(persona.history) if i != 7]
    for row, entry in zip(rows, expected, strict=True):
        book = catalog[(entry.title, entry.author)]
        assert row.user_id == report.user_id
        assert row.edition_id == book.edition_id
        assert row.user_rating == entry.rating
        assert row.date_completed == date.fromordinal(SEEDED_ON.toordinal() - entry.days_ago)
        assert row.date_started is None
        assert row.user_notes is None
    # Nothing else is written: no To Read rows, no pitches, and exactly one manifest write.
    assert len(session.added) == 20
    assert len(session.executed) == 1
    compiled = session.executed[0][0].compile(dialect=postgresql.dialect())
    assert str(compiled) == (
        "INSERT INTO eval_manifest (key, value) VALUES (%(key)s, %(value)s::JSONB) ON CONFLICT (key) DO NOTHING"
    )
    assert compiled.params == {"key": "seeded_on", "value": "2026-12-15"}


def test_seeding_writes_to_read_and_dismissed_books(catalog: dict) -> None:
    persona = _persona(
        2,
        to_read=[{"title": "Saved", "author": "S"}],
        dismissed=[{"title": "Nope", "author": "N"}],
    )
    _stock(catalog, persona, missing=set())
    saved = catalog[("Saved", "S")] = ResolvedBook(work_id=uuid4(), edition_id=None, candidates=1)
    nope = catalog[("Nope", "N")] = ResolvedBook(work_id=uuid4(), edition_id=None, candidates=2)
    session = _FakeSession()

    report = seed_template_reader(session, persona, seeded_on=SEEDED_ON)

    (entry,) = [obj for obj in session.added if isinstance(obj, ToRead)]
    assert (entry.user_id, entry.work_id, entry.state, entry.source) == (
        report.user_id,
        saved.work_id,
        "saved",
        "reader",
    )
    assert entry.suggestion_id is None
    (pitch,) = [obj for obj in session.added if isinstance(obj, Suggestions)]
    assert (pitch.user_id, pitch.work_id, pitch.status) == (report.user_id, nope.work_id, "Dismissed")
    seeded_at = datetime(2026, 12, 15, tzinfo=readers.UTC)
    assert entry.created_at == entry.updated_at == seeded_at
    assert pitch.suggested_at == pitch.verdict_at == seeded_at
    assert report.ambiguous == [("Nope", "N")]


def test_an_unresolved_to_read_or_dismissed_book_fails_seeding(catalog: dict) -> None:
    persona = _persona(20, dismissed=[{"title": "Gone", "author": "G"}])
    _stock(catalog, persona, missing=set())
    session = _FakeSession()

    with pytest.raises(UnresolvedHistoryError) as caught:
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)

    assert caught.value.unresolved == [("Gone", "G")]
    assert session.added == [] and session.executed == []


def test_a_history_book_with_no_edition_is_unresolved(catalog: dict) -> None:
    persona = _persona(1)
    catalog[("Book 0", "Author 0")] = ResolvedBook(work_id=uuid4(), edition_id=None, candidates=1)
    session = _FakeSession()

    with pytest.raises(UnresolvedHistoryError):
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)
    assert session.added == []


def test_seeding_refuses_an_existing_template_reader(catalog: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    persona = _persona(1)
    _stock(catalog, persona, missing=set())
    monkeypatch.setattr(readers, "_user_exists", lambda session, email: True)
    session = _FakeSession()

    with pytest.raises(ValueError, match="already"):
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)
    assert session.added == [] and session.executed == []


def test_seeding_refuses_a_different_seed_date(catalog: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    # Every case's shift is today - seeded_on, so two personas seeded on different days
    # would have their dates moved by the wrong amount.
    persona = _persona(1)
    _stock(catalog, persona, missing=set())
    monkeypatch.setattr(readers, "read_seeded_on", lambda session: date(2026, 12, 1))
    session = _FakeSession()

    with pytest.raises(ValueError, match="2026-12-01"):
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)
    assert session.added == [] and session.executed == []


def test_two_entries_landing_on_the_same_edition_and_day_fail_seeding(catalog: dict) -> None:
    persona = Persona.model_validate(
        {
            "key": "cosy",
            "description": "d",
            "likes": [],
            "dislikes": [],
            "history": [
                {"title": "Dune", "author": "Frank Herbert", "days_ago": 5},
                {"title": "Dune (Dune 1)", "author": "Frank Herbert", "days_ago": 5},
            ],
        }
    )
    same = ResolvedBook(work_id=uuid4(), edition_id=uuid4(), candidates=1)
    catalog[("Dune", "Frank Herbert")] = same
    catalog[("Dune (Dune 1)", "Frank Herbert")] = same
    session = _FakeSession()

    with pytest.raises(ValueError, match="Dune"):
        seed_template_reader(session, persona, seeded_on=SEEDED_ON)
    assert session.added == []


class _Reads:
    """A session that answers the ranking with the trope counts given and the edition lookup."""

    def __init__(self, tropes: dict[UUID, int], edition: UUID) -> None:
        self._tropes, self._edition = tropes, edition
        self.statements: list[str] = []
        self.ranked: list[list[UUID]] = []

    def execute(self, statement: Any) -> Any:
        compiled = statement.compile(dialect=postgresql.dialect(), compile_kwargs={"render_postcompile": True})
        sql = " ".join(str(statement.compile(dialect=postgresql.dialect())).split())
        self.statements.append(sql)
        if sql.startswith("SELECT editions.id"):
            edition = self._edition
            return type("R", (), {"scalar": lambda self: edition})()
        asked = [value for value in compiled.params.values() if isinstance(value, UUID)]
        self.ranked.append(asked)
        rows = sorted(((w, self._tropes[w]) for w in asked), key=lambda row: (-row[1], str(row[0])))
        return type("R", (), {"all": lambda self: rows})()


def _matches(monkeypatch, *found: tuple[UUID, bool]) -> dict[str, Any]:
    asked: dict[str, Any] = {}

    def find(session: Any, title: str, author: str, *, role: str | None = None) -> list[Any]:
        asked.update(title=title, author=author, role=role)
        return [readers.two_phase.WorkMatch(work_id, as_asked) for work_id, as_asked in found]

    monkeypatch.setattr(readers.two_phase, "find_work_matches", find)
    return asked


def test_resolve_book_finds_a_work_stored_with_its_series_label(monkeypatch) -> None:
    """PR #295 review: seeding resolved a persona's book by case and whitespace only, so
    "Emberwing" never found a catalog work stored as "Emberwing (The Cindermarch, #1)" although
    the Librarian's own tools now do. The match is the app's (`two_phase.find_work_matches`,
    held to a contributor credited as Author); among several, most tropes wins."""
    labelled, other_label, edition = uuid4(), uuid4(), uuid4()
    asked = _matches(monkeypatch, (other_label, False), (labelled, False))
    session = _Reads({labelled: 7, other_label: 2}, edition)

    book = readers.resolve_book(session, "Emberwing", "Jamie S.A. Carrow", "ebook")  # type: ignore[arg-type]

    assert book == ResolvedBook(work_id=labelled, edition_id=edition, candidates=2)
    assert asked == {"title": "Emberwing", "author": "Jamie S.A. Carrow", "role": "Author"}
    ranking, edition_lookup = session.statements
    assert ranking == (
        "SELECT works.id, count(DISTINCT work_tropes.trope_id) AS count_1 FROM works"
        " LEFT OUTER JOIN work_tropes ON work_tropes.work_id = works.id"
        " WHERE works.id IN (__[POSTCOMPILE_id_1])"
        " GROUP BY works.id ORDER BY count(DISTINCT work_tropes.trope_id) DESC, works.id"
    )
    assert edition_lookup.startswith("SELECT editions.id")


def test_resolve_book_keeps_the_work_the_old_rule_found_over_a_duplicate_with_more_tropes(monkeypatch) -> None:
    """PR #295 re-review: the wider match must not move a persona's book. "Emberwing" resolved
    to the bare work before; a labelled duplicate with more tropes is now a candidate too, and
    ranking all of them by tropes would re-seed the reader's history onto another work. Works
    spelled as asked are ranked among themselves only, exactly as before."""
    bare, bare_twin, labelled, edition = uuid4(), uuid4(), uuid4(), uuid4()
    _matches(monkeypatch, (bare, True), (labelled, False), (bare_twin, True))
    session = _Reads({bare: 1, bare_twin: 3, labelled: 9}, edition)

    book = readers.resolve_book(session, "Emberwing", "Jamie S.A. Carrow", "ebook")  # type: ignore[arg-type]

    # Most tropes among the two the old rule matched; the labelled work is not ranked at all.
    assert book == ResolvedBook(work_id=bare_twin, edition_id=edition, candidates=3)
    assert [sorted(ids, key=str) for ids in session.ranked] == [sorted([bare, bare_twin], key=str)]


def test_resolve_book_reads_nothing_more_for_a_book_the_catalog_lacks(monkeypatch) -> None:
    _matches(monkeypatch)

    class _NoReads:
        def execute(self, statement: Any) -> Any:
            raise AssertionError("no query is needed for a book that matched nothing")

    assert readers.resolve_book(_NoReads(), "No Such Book", "Nobody", "ebook") is None  # type: ignore[arg-type]


def test_the_edition_of_a_read_is_that_formats_else_any() -> None:
    editions = edition_statement(uuid4(), "audiobook")

    edition_sql = str(editions.compile(dialect=postgresql.dialect()))
    assert edition_sql.startswith("SELECT editions.id")
    assert "WHERE editions.work_id = %(work_id_1)s" in edition_sql
    assert "ORDER BY CASE WHEN (editions.format = %(format_1)s)" in edition_sql
    assert editions.is_select


def test_shifted_columns_are_every_date_and_timestamp_of_the_copied_tables() -> None:
    # A new date column on any of these tables fails here until someone decides whether a
    # clone moves it.
    assert SHIFTED_COLUMNS == {
        "reading_history": ("date_started", "date_completed", "rating_skipped_at"),
        "suggestions": ("suggested_at", "verdict_at"),
        "to_read": ("started_at", "resolved_at", "created_at", "updated_at"),
    }
    for model in (ReadingHistory, Suggestions, ToRead):
        table = model.__table__
        dated = tuple(c.name for c in table.columns if isinstance(c.type, (Date, DateTime)))
        assert dated == SHIFTED_COLUMNS[table.name], table.name


def test_clone_shifts_every_date() -> None:
    template, new = uuid4(), uuid4()
    statements = clone_statements(template, new)

    compiled = {table: str(stmt.compile(dialect=postgresql.dialect())) for table, stmt in statements}
    # Parents before children: to_read points at the clone's suggestions.
    assert [table for table, _ in statements] == ["reading_history", "suggestions", "to_read"]
    # Moved by shift_days, never past the run's clock, NULL kept NULL.
    expected = {
        "reading_history.date_started": "least(reading_history.date_started + %(shift_days)s, %(today)s)",
        "reading_history.date_completed": "least(reading_history.date_completed + %(shift_days)s, %(today)s)",
    }
    for table, columns in (("suggestions", ("suggested_at", "verdict_at")), ("to_read", SHIFTED_COLUMNS["to_read"])):
        for column in columns:
            expected[f"{table}.{column}"] = f"least({table}.{column} + make_interval(0, 0, 0, %(shift_days)s), %(now)s)"
    for qualified, fragment in expected.items():
        table, column = qualified.split(".")
        sql = compiled[table]
        assert f"CASE WHEN ({qualified} IS NULL) THEN NULL ELSE {fragment} END AS {column}" in sql, qualified
    for table, sql in compiled.items():
        assert sql.startswith(f"INSERT INTO {table} ("), table
        assert sql.endswith(f"WHERE {table}.user_id = %(template_user_id)s::UUID"), table
        # Nothing else is shifted, and nothing shifted is missed.
        assert sql.count("%(shift_days)s") == len(SHIFTED_COLUMNS[table]), table


def _model_columns(table: str) -> list[str]:
    model = {"reading_history": ReadingHistory, "suggestions": Suggestions, "to_read": ToRead}[table]
    return [column.name for column in model.__table__.columns]


def test_clone_copies_every_column_and_remaps_ids() -> None:
    template, new = uuid4(), uuid4()
    statements = clone_statements(template, new)
    for table, stmt in statements:
        compiled = stmt.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        insert_columns = sql[sql.index("(") + 1 : sql.index(")")].split(", ")
        assert insert_columns == _model_columns(table), table
        assert compiled.params["template_user_id"] == template
        assert compiled.params["new_user_id"] == new
        assert "%(new_user_id)s::UUID AS user_id" in sql, table
        # A new id for every row; the suggestion ids are derived from the old id and the new
        # user, so to_read.suggestion_id can be remapped to the clone's own pitch.
        assert f"CAST(md5(CAST({table}.id AS VARCHAR) || CAST(%(new_user_id)s::UUID AS VARCHAR)) AS UUID) AS id" in sql
        for column in _model_columns(table):
            if column not in {"id", "user_id", "suggestion_id", *SHIFTED_COLUMNS[table]}:
                assert f"{table}.{column} AS {column}" in sql, (table, column)
    to_read = str(statements[2][1].compile(dialect=postgresql.dialect()))
    assert (
        "CASE WHEN (to_read.suggestion_id IS NULL) THEN NULL ELSE "
        "CAST(md5(CAST(to_read.suggestion_id AS VARCHAR) || CAST(%(new_user_id)s::UUID AS VARCHAR)) AS UUID) "
        "END AS suggestion_id"
    ) in to_read


def test_clone_refuses_a_negative_shift_and_a_bad_label(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readers, "_check_eval_session", lambda session: None)
    session = _FakeSession()

    with pytest.raises(ValueError, match="shift_days"):
        readers.clone_reader(session, uuid4(), shift_days=-1, label="ok")
    with pytest.raises(ValueError, match="label"):
        readers.clone_reader(session, uuid4(), shift_days=0, label="Bad Label")
    assert session.executed == [] and session.added == []


def test_clone_email_names_the_label() -> None:
    email = readers.clone_email("smoke_1")

    assert email.startswith("eval-case+smoke_1-")
    assert email.endswith("@example.invalid")
    assert len(UUID(email.removeprefix("eval-case+smoke_1-").removesuffix("@example.invalid")).hex) == 32


def test_the_real_reader_copy_shifts_exactly_the_shifted_columns() -> None:
    """_write_reader moves every SHIFTED_COLUMNS column of each row it writes, and no other."""
    from datetime import UTC, datetime, timedelta
    from datetime import date as date_type

    from agentic_librarian.evals import readers

    work, edition, pitch = uuid4(), uuid4(), uuid4()
    when, day = datetime(2026, 1, 1, 9, tzinfo=UTC), date_type(2026, 1, 1)
    rows = {
        "suggestions": [
            {
                "id": pitch,
                "work_id": work,
                "suggested_at": when,
                "justification": "j",
                "status": "Dismissed",
                "because_tropes": None,
                "because_title": None,
                "verdict_at": when,
                "turn_position": None,
            }
        ],
        "to_read": [
            {
                "work_id": work,
                "source": "reader",
                "state": "saved",
                "suggestion_id": pitch,
                "format": None,
                "started_at": when,
                "resolved_at": when,
                "created_at": when,
                "updated_at": when,
            }
        ],
        "reading_history": [{"edition_id": edition, "date_started": day, "date_completed": day, "user_rating": 4}],
    }

    class _Session:
        def __init__(self) -> None:
            self.added: list[object] = []

        def execute(self, statement: object, params: object = None) -> object:
            ids = [work] if "works" in str(statement) else [edition]
            return type("R", (), {"scalars": lambda self: type("S", (), {"all": lambda self: ids})()})()

        def add(self, row: object) -> None:
            self.added.append(row)

        def flush(self) -> None:
            pass

    session = _Session()
    readers._write_reader(session, "reader_a", rows, timedelta(days=3), None)  # type: ignore[arg-type]

    by_table = {type(row).__table__.name: row for row in session.added if type(row).__name__ != "User"}
    for table, columns in SHIFTED_COLUMNS.items():
        row = by_table[table]
        for column in columns:
            if (table, column) == ("reading_history", "rating_skipped_at"):
                # Never read from prod (GH #334), so the copy has no skip to move.
                assert getattr(row, column) is None
                continue
            original = rows[table][0][column]
            assert getattr(row, column) == original + timedelta(days=3), (table, column)


def test_resolve_book_ranks_a_work_found_by_its_stored_title_before_one_found_by_an_alternative_title(
    monkeypatch,
) -> None:
    """GH #373: when no work is spelled as asked, a work found only through an alternative title must not take the
    persona's book from one found by its stored title, however many tropes it has."""
    stored, by_alternative, edition = uuid4(), uuid4(), uuid4()

    def find(session: Any, title: str, author: str, *, role: str | None = None) -> list[Any]:
        return [
            readers.two_phase.WorkMatch(stored, False),
            readers.two_phase.WorkMatch(by_alternative, False, by_alternative=True),
        ]

    monkeypatch.setattr(readers.two_phase, "find_work_matches", find)
    session = _Reads({stored: 1, by_alternative: 9}, edition)

    book = readers.resolve_book(session, "The Final Empire", "Brandon Sanderson", "ebook")  # type: ignore[arg-type]

    assert book == ResolvedBook(work_id=stored, edition_id=edition, candidates=2)
    assert session.ranked == [[stored]]


def test_resolve_book_takes_an_alternative_title_match_when_it_is_all_there_is(monkeypatch) -> None:
    only, edition = uuid4(), uuid4()

    def find(session: Any, title: str, author: str, *, role: str | None = None) -> list[Any]:
        return [readers.two_phase.WorkMatch(only, False, by_alternative=True)]

    monkeypatch.setattr(readers.two_phase, "find_work_matches", find)
    book = readers.resolve_book(_Reads({only: 0}, edition), "The Final Empire", "Brandon Sanderson", "ebook")  # type: ignore[arg-type]
    assert book == ResolvedBook(work_id=only, edition_id=edition, candidates=1)
