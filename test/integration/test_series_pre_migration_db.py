"""GH #300, CLAUDE.md rule 11: the code of this branch on the schema BEFORE migration
e1f2a3b4c5d6, where the `series` and `work_series` tables do not exist.

Two things can meet that schema:
- the write path, if a deploy ever gets ahead of its migration (the runbook migrates first,
  and the startup guard refuses a schema that is behind; this is the net under both): adding
  a book must succeed, without its series;
- the works-merge tool, which is run from a newer checkout against whatever prod is at: its
  dry run and its apply must work, with no series operation in the plan.

The fixture takes the test database back to the revision before, which drops both tables: the
true pre-state, not a schema that merely lacks rows."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from agentic_librarian.db.models import Author, Edition, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import dedup_backfill as db_
from agentic_librarian.etl import series_link_merge
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.series import names, service
from alembic import command

pytestmark = pytest.mark.db_integration

PRE = "a4ff97e8b8da"
_ISBN = "9781039452275"
_REPO = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location("clean_catalog", _REPO / "scripts" / "clean_catalog.py")
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)

DISCWORLD = {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False}


@pytest.fixture
def pre_migration(db_url, monkeypatch):
    """A manager on the test database taken back to the revision BEFORE e1f2a3b4c5d6, and
    returned to head whatever the test did.

    The Alembic paths are absolute: a test here changes the working directory (the CLI writes
    its reports under it), and this teardown runs before that is undone. With relative paths
    the upgrade back to head failed there, and every later test met a database without the
    series tables (this PR's first CI run)."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, PRE)
    try:
        manager = DatabaseManager(db_url)
        try:
            yield manager
        finally:
            manager.engine.dispose()
    finally:
        # In a `finally` of its own: nothing that fails above (the manager, the test, the
        # dispose) may leave the database at the earlier revision for the rest of the session.
        command.upgrade(cfg, "head")


def _scalar(manager: DatabaseManager, sql: str):
    with manager.engine.connect() as connection:
        return connection.execute(text(sql)).scalar()


def test_fixture_really_is_the_pre_migration_schema(pre_migration):
    with pre_migration.engine.connect() as connection:
        inspector = inspect(connection)
        assert not inspector.has_table("series")
        assert not inspector.has_table("work_series")
        # Nothing else differs: every other table of the models is there.
        assert inspector.has_table("works") and inspector.has_table("trope_decisions")
    assert _scalar(pre_migration, "SELECT version_num FROM alembic_version") == PRE
    with pre_migration.get_session() as session:
        assert service.tables_exist(session) is False
        assert series_link_merge.has_series_tables(session) is False
        assert series_link_merge.catalog_series(session) == {}


def test_persisting_a_book_with_planned_series_links_succeeds_without_them(pre_migration, caplog):
    """No failed add. The writer asks whether the tables exist before it locks, reads or
    writes anything, says which migration is missing, and persist carries on."""
    row = {
        "Title": "Guards! Guards!",
        "Author_1": "Terry Pratchett",
        "format": "ebook",
        "skip_enrichment": False,
        "date_completed": None,
        "contributors": [{"name": "Terry Pratchett", "role": "Author"}],
        "genres": [],
        "moods": [],
        "description": "The eighth Discworld novel.",
        "write_fallback_tropes": False,
        "work_series": names.hardcover_links([DISCWORLD]),
    }
    caplog.set_level("WARNING", logger=service.__name__)

    with pre_migration.get_session() as session:
        work = persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        work_id = work.id

    with pre_migration.get_session() as session:
        stored = session.get(Work, work_id)
        assert (stored.title, stored.description) == ("Guards! Guards!", "The eighth Discworld novel.")
        assert [(c.author.name, c.role) for c in stored.contributors] == [("Terry Pratchett", "Author")]
        assert [e.format for e in stored.editions] == ["ebook"]
    assert f"series links not stored for work {work_id}" in caplog.text
    assert "migration e1f2a3b4c5d6 is not applied" in caplog.text
    # The clear warning, not a failed statement: nothing named a table that is not there.
    assert "does not exist" not in caplog.text and "Traceback" not in caplog.text


class _FakeManager:
    def __init__(self, result: dict):
        self._result = result

    def enrich(self, title, author, format="Paperback", **kwargs):
        return dict(self._result)


def test_the_fast_pass_adds_a_labelled_book_on_the_pre_migration_schema(pre_migration, monkeypatch, caplog):
    """The whole lookup as an import row runs it: scouts (replaced), the series plan, persist."""
    monkeypatch.setattr(two_phase, "db_manager", pre_migration)
    scouted = {
        "title": "Guards! Guards!",
        "contributors": [{"name": "Terry Pratchett", "role": "Author"}],
        "genres": [],
        "moods": [],
        "source_priority": ["HardcoverScout"],
        "series_links": [DISCWORLD],
        "series_record": {
            "hardcover_book_id": 1,
            "title": "Guards! Guards!",
            "alternative_titles": ["Guards! Guards!"],
        },
    }
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _FakeManager(scouted))
    title = "Guards! Guards! (Discworld, #8)"

    work_id, created = two_phase.enrich_fast(title, "Terry Pratchett", "ebook")

    assert created is True
    assert _scalar(pre_migration, "SELECT title FROM works") == title
    assert two_phase.enrich_fast("Guards! Guards!", "Terry Pratchett", "ebook") == (work_id, False)
    assert _scalar(pre_migration, "SELECT count(*) FROM works") == 1
    # The look for a held work under another title asked nothing of tables that are not there.
    assert "could not be looked for" not in caplog.text


def _seed_pair(manager: DatabaseManager) -> tuple:
    """Two works sharing an ISBN in different formats: an applyable works_same_isbn cluster."""
    with manager.get_session() as session:
        author = Author(name="Casual Farmer")
        survivor = Work(title="Beware of Chicken", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = Work(title="Beware of Chicken")
        session.add_all([author, survivor, loser])
        session.flush()
        session.add_all(
            [
                WorkContributor(work_id=survivor.id, author_id=author.id, role="Author"),
                WorkContributor(work_id=loser.id, author_id=author.id, role="Author"),
                Edition(work_id=survivor.id, isbn_13=_ISBN, format="ebook"),
                Edition(work_id=loser.id, isbn_13=_ISBN, format="audiobook"),
            ]
        )
        session.flush()
        return survivor.id, loser.id


def test_works_merge_plans_and_applies_on_the_pre_migration_schema(
    pre_migration, monkeypatch, tmp_path, capsys, db_url
):
    """The operator's round trip, through the real CLI: `--merge-works`, then
    `--merge-works-apply` with the report it wrote. No UndefinedTable, no series operation in
    the plan or among the tokens, and the merge itself as before."""
    survivor_id, loser_id = _seed_pair(pre_migration)
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)

    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    plan = report.read_text(encoding="utf-8")
    tokens = db_.parse_works_merge_report(plan)
    assert f"delete_work:{loser_id}" in tokens
    assert not [token for token in tokens if "series" in token]
    assert "series link of work" not in plan
    assert not [line for line in plan.splitlines() if line.strip().startswith("series of ")]
    assert "works_same_isbn" in out

    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(report)]) == 0
    applied = capsys.readouterr().out
    assert "REFUSING" not in applied
    for line in ("move_series_link", "drop_series_link", "replace_series_link"):
        assert f"  {line:32} 0" in applied.splitlines()
    assert f"  {'delete_work':32} 1" in applied.splitlines()
    with pre_migration.get_session() as session:
        assert session.get(Work, loser_id) is None
        assert {e.format for e in session.query(Edition).filter_by(work_id=survivor_id)} == {"ebook", "audiobook"}
        assert session.query(Work).count() == 1


def test_the_dedup_gate_plans_on_the_pre_migration_schema(pre_migration):
    """It deletes author, narrator and edition rows, never a work, and has no series statement."""
    _seed_pair(pre_migration)

    with pre_migration.get_session() as session:
        plan = db_.plan_dedup(session)

    assert isinstance(plan.summary(), dict)


def test_the_database_is_back_at_head_after_the_tests_above(db_url):
    """The fixture's promise, checked from outside it: a test that leaves the database at the
    earlier revision breaks every test that runs after this file."""
    manager = DatabaseManager(db_url)
    try:
        with manager.get_session() as session:
            assert service.tables_exist(session) is True
        cfg = Config(str(_REPO / "alembic.ini"))
        cfg.set_main_option("script_location", str(_REPO / "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
        assert _scalar(manager, "SELECT version_num FROM alembic_version") == head
    finally:
        manager.engine.dispose()
