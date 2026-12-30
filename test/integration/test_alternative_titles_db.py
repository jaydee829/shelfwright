"""A book known under two titles is found under either (GH #373 slice 1, ADR-136), on Postgres. CI only.

The owner's list ("also <work_id> <title>  # why") goes through the rename tool's own command line the way the
operator runs it (CLAUDE.md rule 6): a dry run writes the report, an apply with its SHA-256 adds exactly those
titles, an undo takes exactly those away. Every test compares every table the change could touch before and after,
so a row changed that the report did not name fails (rule 1). After the apply: the fast pass, the deep pass's write
and a read logged under the other title all land on the stored work, and nothing else is written.

And the schema BEFORE migration b4c5d6e7f8a9 (rule 11): the lookup answers as before, and the rename tool's existing
operations dry-run, apply and undo as before. Real books, made-up readers."""

from __future__ import annotations

import importlib.util
import json
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from alembic.config import Config
from sqlalchemy import inspect, select, text

from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import Author, Edition, Series, Work, WorkContributor, WorkSeries
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import alternative_titles, two_phase
from agentic_librarian.etl import report_store
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.series import service
from agentic_librarian.series.names import series_key
from alembic import command

pytestmark = pytest.mark.db_integration

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("retitle_works_373", _REPO / "scripts" / "retitle_works.py")
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)
_clean_spec = importlib.util.spec_from_file_location("clean_catalog_373", _REPO / "scripts" / "clean_catalog.py")
clean_catalog = importlib.util.module_from_spec(_clean_spec)
_clean_spec.loader.exec_module(clean_catalog)

SANDERSON = "Brandon Sanderson"
PRE = "a3b4c5d6e7f8"  # the revision before the table of alternative titles
ALSO = ("The Final Empire", "Mistborn: The Final Empire")
# key: (title, author, [(series, position)])
BOOKS = {
    "mistborn": ("Mistborn", SANDERSON, [("Mistborn", 1)]),
    "well": ("The Well of Ascension", SANDERSON, [("Mistborn", 2)]),
    "elantris": ("Elantris", SANDERSON, []),
    "wing": ("Fourth Wing (The Empyrean, #1)", "Rebecca Yarros", [("The Empyrean", 1)]),
}
_TABLES = {
    "works": "SELECT id, title, description FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "editions": "SELECT id, work_id, format FROM editions",
    "series": "SELECT id, name, match_key FROM series",
    "work_series": "SELECT work_id, series_id, position, source FROM work_series",
    "reading_history": "SELECT id, edition_id, user_id, date_completed FROM reading_history",
    "suggestions": "SELECT id, user_id, work_id, status FROM suggestions",
    "to_read": "SELECT id, user_id, work_id, state FROM to_read",
    "import_rows": "SELECT id, raw_title, work_id FROM import_rows",
}
_ALTERNATIVES = (
    "SELECT work_id, title, title_key, source, reason, report_sha256, report_location FROM work_alternative_titles"
)


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(two_phase, "db_manager", m)
    yield m
    m.engine.dispose()


@pytest.fixture
def pre_migration(db_url, monkeypatch):
    """The test database taken back to the revision BEFORE b4c5d6e7f8a9 (the table dropped), and returned to head
    whatever the test did. Absolute Alembic paths: a test may change the working directory."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, PRE)
    try:
        m = DatabaseManager(db_url)
        monkeypatch.setattr(two_phase, "db_manager", m)
        try:
            yield m
        finally:
            m.engine.dispose()
    finally:
        command.upgrade(cfg, "head")


def _add(manager, books=BOOKS) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        series: dict[str, UUID] = {}
        people: dict[str, UUID] = {}
        for key, (title, author, links) in books.items():
            work = Work(title=title)
            session.add(work)
            if author not in people:
                person = Author(name=author)
                session.add(person)
                session.flush()
                people[author] = person.id
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=people[author], role="Author"))
            session.add(Edition(work_id=work.id, format="ebook"))
            for name, position in links:
                if name not in series:
                    row = Series(name=name, match_key=series_key(name))
                    session.add(row)
                    session.flush()
                    series[name] = row.id
                session.add(
                    WorkSeries(
                        work_id=work.id,
                        series_id=series[name],
                        position=Decimal(position),
                        position_text=str(position),
                        source="hardcover",
                    )
                )
            ids[key] = work.id
    return ids


def _snapshot(manager, *, alternatives: bool = True) -> dict[str, set]:
    queries = {**_TABLES, **({"work_alternative_titles": _ALTERNATIVES} if alternatives else {})}
    with manager.engine.connect() as connection:
        return {table: {tuple(row) for row in connection.execute(text(sql))} for table, sql in queries.items()}


def _found(manager, title: str, author: str = SANDERSON) -> list[UUID]:
    with manager.get_session() as session:
        return two_phase.find_existing_works(session, title, author)


def _list(tmp_path, ids, lines=ALSO) -> Path:
    path = tmp_path / "also.txt"
    reasons = ("its title in the US and in most editions", "the title of the reissues")
    body = "".join(f"also {ids['mistborn']} {title}  # {why}\n" for title, why in zip(lines, reasons, strict=False))
    path.write_text(f"# Mistborn, 2026-12-30\n{body}", encoding="utf-8")
    return path


def _dry_run(tmp_path, name="report", *extra, expect=0) -> dict | None:
    path = tmp_path / f"{name}.json"
    assert script.main(["--report", str(path), *map(str, extra)]) == expect
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _consume(tmp_path, mode: str, name="report", sha: str | None = None) -> int:
    path = tmp_path / f"{name}.json"
    return script.main([mode, "--report", str(path), "--expect-report-sha256", sha or _sha(tmp_path, name)])


def _sha(tmp_path, name="report") -> str:
    return report_store.sha256((tmp_path / f"{name}.json").read_bytes())


class _Sources:
    """The book sources: a plain record for every title asked."""

    def __init__(self):
        self.asked: list[str] = []

    def enrich(self, title, author, format="ebook", **_more):
        self.asked.append(title)
        return {
            "title": title,
            "contributors": [{"name": author, "role": "Author"}],
            "genres": [],
            "moods": [],
            "source_priority": ["HardcoverScout"],
            "series_links": [],
        }


def _no_sources(monkeypatch):
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: pytest.fail("scouted a book the catalog has"))


# --- the operator's round trip ------------------------------------------------------------------------------------


def test_dry_run_apply_dry_run_undo_and_the_request_creates_again(manager, tmp_path, monkeypatch, capsys):
    ids = _add(manager)
    listed = _list(tmp_path, ids)
    before = _snapshot(manager)
    assert before["work_alternative_titles"] == set()
    assert _found(manager, "The Final Empire") == []  # today: a second work would be made

    # --- the dry run changes nothing and says all ---
    report = _dry_run(tmp_path, "report", "--corrections", listed)
    assert _snapshot(manager) == before, "a dry run must change nothing"
    assert report["summary"]["by_kind"] == {"drop_label": 1, "trim": 0, "set_title": 0, "also_titled": 2}
    assert report["summary"]["corrections"] == {"lines": 2, "already_in_force": 0, "not_planned": 0}
    assert {
        (c["work_id"], c["old_title"], c["new_title"]) for c in report["changes"] if c["kind"] == "also_titled"
    } == {(str(ids["mistborn"]), "Mistborn", title) for title in ALSO}
    readable = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert f"| Mistborn | The Final Empire | {SANDERSON} | its title in the US and in most editions |  |" in readable
    out = capsys.readouterr().out
    assert "[also_titled] 'Mistborn' also as 'The Final Empire'" in out

    # --- an apply needs the approved report ---
    assert script.main(["--apply", "--report", str(tmp_path / "report.json")]) == 1
    assert _consume(tmp_path, "--apply", sha="0" * 64) == 1
    assert _snapshot(manager) == before

    # --- the apply adds those two titles, and the one label of the plan goes; nothing else in any table ---
    assert _consume(tmp_path, "--apply") == 0
    after = _snapshot(manager)
    sha, where = _sha(tmp_path), str(tmp_path / "report.json")
    assert after["work_alternative_titles"] == {
        (ids["mistborn"], "The Final Empire", "final empire", "owner_list", "its title in the US and in most editions",
         sha, where),
        (ids["mistborn"], "Mistborn: The Final Empire", "mistborn the final empire", "owner_list",
         "the title of the reissues", sha, where),
    }  # fmt: skip
    for table in _TABLES:
        if table != "works":
            assert after[table] == before[table], table
    assert after["works"] == {
        (w, "Fourth Wing" if w == ids["wing"] else t, d) for w, t, d in before["works"]
    }  # the reviewed drop_label of the same report, and only it

    # --- every request under the other titles finds the stored book; another volume does not ---
    _no_sources(monkeypatch)
    for asked in (*ALSO, "The Final Empire (Mistborn, #1)", "the final empire", "Final Empire: A Novel"):
        assert two_phase.enrich_fast(asked, SANDERSON, "ebook") == (ids["mistborn"], False), asked
    assert _found(manager, "The Final Empire (Mistborn, #2)") == []
    assert _found(manager, "Mistborn: Secret History") == []
    assert _snapshot(manager) == after

    # --- applied twice, or planned again: nothing ---
    assert _consume(tmp_path, "--apply") == 1
    assert "drifted from the report" in capsys.readouterr().out
    again = _dry_run(tmp_path, "again", "--corrections", listed)
    assert again["operations"] == [] and again["summary"]["corrections"]["already_in_force"] == 2
    assert _snapshot(manager) == after

    # --- undone: the two rows go, the label comes back ---
    capsys.readouterr()
    assert _consume(tmp_path, "--undo") == 0
    assert _snapshot(manager) == before
    assert "ALTERNATIVE TITLES: 2 removed, 0 not found as this report's." in capsys.readouterr().out
    assert _consume(tmp_path, "--undo") == 0
    assert "2 not found as this report's" in capsys.readouterr().out
    assert _snapshot(manager) == before

    # --- and the same request makes a second work again, as before the apply ---
    sources = _Sources()
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: sources)
    new_id, created = two_phase.enrich_fast("The Final Empire", SANDERSON, "ebook")
    assert created is True and new_id != ids["mistborn"] and sources.asked == ["The Final Empire"]


# --- what lands where after the apply (rule 1: every side effect) ----------------------------------------------


def _applied(manager, tmp_path) -> dict[str, UUID]:
    ids = _add(manager)
    _dry_run(tmp_path, "report", "--corrections", _list(tmp_path, ids))
    assert _consume(tmp_path, "--apply") == 0
    return ids


def test_the_fast_pass_and_a_read_under_the_other_title_land_on_the_stored_work(manager, tmp_path, monkeypatch, capsys):
    ids = _applied(manager, tmp_path)
    _no_sources(monkeypatch)
    monkeypatch.setattr(two_phase, "_run_scouts", lambda *a, **k: pytest.fail("ran the scouts"))
    before = _snapshot(manager)
    capsys.readouterr()

    work_id, created = two_phase.enrich_fast("The Final Empire", SANDERSON, "ebook")
    with as_user(DEFAULT_USER_ID):
        event = two_phase.add_read_event(work_id, completed=date(2026, 3, 1), rating=5, notes=None, fmt="ebook")

    assert (work_id, created) == (ids["mistborn"], False)
    assert event["title"] == "Mistborn" and event["already_logged"] is False
    after = _snapshot(manager)
    # No work, no credit, no author, no edition, no series or link written; the titles as they were.
    for table in ("works", "authors", "work_contributors", "editions", "series", "work_series"):
        assert after[table] == before[table], table
    assert after["work_alternative_titles"] == before["work_alternative_titles"]
    # The one read, on the stored work's ebook.
    (edition_id,) = [e for e, w, fmt in after["editions"] if w == ids["mistborn"] and fmt == "ebook"]
    assert after["reading_history"] - before["reading_history"] == {
        (row[0], edition_id, DEFAULT_USER_ID, date(2026, 3, 1)) for row in after["reading_history"]
    }
    # One line for the match, naming the work and the title asked, nothing about the reader.
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert lines == [
        {
            "severity": "INFO",
            "message": "alternative_title_match",
            "work_id": str(ids["mistborn"]),
            "title_asked": "The Final Empire",
        }
    ]


def test_the_deep_passs_write_under_the_other_title_lands_on_the_stored_work(manager, tmp_path):
    """`persist._find_work` inherits through the lookup: a pass that came back with "The Final Empire"."""
    ids = _applied(manager, tmp_path)
    before = _snapshot(manager)
    row = {
        "Title": "The Final Empire", "Author_1": SANDERSON, "format": "ebook", "genres": [], "moods": [],
        "date_completed": None, "write_fallback_tropes": False, "description": "Found by the deep pass.",
    }  # fmt: skip
    with manager.get_session() as session:
        work = persist_enriched_work(session, row, TropeManager(session=session))
        session.flush()
        assert work.id == ids["mistborn"]

    after = _snapshot(manager)
    assert after["works"] == {
        (w, t, "Found by the deep pass." if w == ids["mistborn"] else d) for w, t, d in before["works"]
    }  # its title stays "Mistborn"
    for table in (*_TABLES, "work_alternative_titles"):
        if table != "works":
            assert after[table] == before[table], table


def test_other_works_titled_counts_the_title_on_postgres(manager, tmp_path):
    ids = _applied(manager, tmp_path)
    with manager.get_session() as session:
        assert two_phase.other_works_titled(session, ids["elantris"], "The Final Empire") == [ids["mistborn"]]
        assert two_phase.other_works_titled(session, ids["mistborn"], "The Final Empire") == []


# --- refusals of the apply -----------------------------------------------------------------------------------------


def test_apply_refuses_when_another_work_of_the_author_takes_the_title_between_the_dry_run_and_the_apply(
    manager, tmp_path, monkeypatch, capsys
):
    """A request for "The Final Empire" in between makes a second work (the title is not added yet): the apply's
    plan made again refuses the title, so the whole report is refused."""
    ids = _add(manager)
    _dry_run(tmp_path, "report", "--corrections", _list(tmp_path, ids))
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _Sources())
    _new_id, created = two_phase.enrich_fast("The Final Empire", SANDERSON, "ebook")
    assert created is True
    now = _snapshot(manager)
    capsys.readouterr()

    assert _consume(tmp_path, "--apply") == 1

    out = capsys.readouterr().out
    assert "REFUSED: the database has drifted from the report" in out and "The Final Empire" in out
    assert _snapshot(manager) == now


def test_an_edited_report_is_refused_whatever_its_pin(manager, tmp_path, capsys):
    ids = _add(manager)
    _dry_run(tmp_path, "report", "--corrections", _list(tmp_path, ids))
    reviewed = _sha(tmp_path)
    path = tmp_path / "report.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["inputs"]["also"][0][1] = "The Lord Ruler"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    before = _snapshot(manager)

    assert _consume(tmp_path, "--apply", sha=reviewed) == 1  # the approved pin: the bytes differ
    assert "REFUSED" in capsys.readouterr().out
    assert _consume(tmp_path, "--apply") == 1  # its own new pin: the report's hash does not match
    assert "the report was edited after it was written" in capsys.readouterr().out
    assert _snapshot(manager) == before


def test_apply_waits_for_a_book_being_added_under_the_title_and_refuses_in_time(manager, tmp_path, capsys):
    """The apply takes the creation lock a request under "The Final Empire (Mistborn, #1)" holds: while that
    creation is in flight the apply waits (here until its lock timeout), and changes nothing."""
    ids = _add(manager)
    _dry_run(tmp_path, "report", "--corrections", _list(tmp_path, ids))
    before = _snapshot(manager)
    held = set(two_phase._creation_lock_keys("The Final Empire (Mistborn, #1)", SANDERSON))
    shared = sorted(held & set(alternative_titles.creation_lock_keys(ALSO, [SANDERSON])))
    assert shared

    with manager.engine.connect() as creator:
        creator.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": shared[0]})
        started = time.monotonic()
        assert _consume(tmp_path, "--apply") == 1
        waited = time.monotonic() - started
        creator.rollback()

    assert "could not take the locks in time" in capsys.readouterr().out
    assert waited >= 5  # it waited for the creation (lock_timeout 10s), it did not go around it
    assert _snapshot(manager) == before
    assert _consume(tmp_path, "--apply") == 0  # the creation gone, the same report applies


def test_two_reports_written_in_the_same_second_do_not_overwrite_each_other(manager, tmp_path, capsys):
    ids = _add(manager)
    listed = _list(tmp_path, ids)
    first = _dry_run(tmp_path, "report", "--corrections", listed)
    written = (tmp_path / "report.json").read_bytes()
    second = _dry_run(tmp_path, "other", "--corrections", listed)
    assert first["operations"] == second["operations"]
    assert (tmp_path / "report.json").read_bytes() == written and (tmp_path / "other.json").exists()
    # The same name again, at once: refused, and the reviewed bytes are untouched.
    assert _dry_run(tmp_path, "report", "--corrections", listed, expect=1) == first
    assert "already exists" in capsys.readouterr().out
    assert (tmp_path / "report.json").read_bytes() == written


# --- the works merge until slice 3 ----------------------------------------------------------------------------------


def _merge_pair(manager) -> tuple[UUID, UUID]:
    """Two copies of one book sharing an ISBN: an applyable works_same_isbn cluster; the older-enriched one survives."""
    with manager.get_session() as session:
        author = Author(name=SANDERSON)
        survivor = Work(title="Mistborn", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = Work(title="Mistborn")
        session.add_all([author, survivor, loser])
        session.flush()
        session.add_all(
            [
                WorkContributor(work_id=survivor.id, author_id=author.id, role="Author"),
                WorkContributor(work_id=loser.id, author_id=author.id, role="Author"),
                Edition(work_id=survivor.id, isbn_13="9780765311788", format="ebook"),
                Edition(work_id=loser.id, isbn_13="9780765311788", format="audiobook"),
            ]
        )
        session.flush()
        return survivor.id, loser.id


def _hold(manager, work_id: UUID, title: str = "The Final Empire") -> None:
    """The row an applied owner's list leaves (state production can hold once the list is applied)."""
    with manager.get_session() as session:
        session.execute(
            alternative_titles.insert_statement(
                [alternative_titles.NewTitle(work_id, title, alternative_titles.title_key(title), "why", "c" * 64, "r")]
            )
        )


def test_the_works_merge_refuses_a_loser_that_holds_an_alternative_title(
    manager, tmp_path, monkeypatch, capsys, db_url
):
    """Its dry run and its apply refuse, naming the work and the title, and change nothing: before, the delete failed
    on the foreign key with a raw IntegrityError."""
    _survivor, loser = _merge_pair(manager)
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)

    # A report reviewed before the title was added ...
    assert clean_catalog.main(["--merge-works"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    _hold(manager, loser)
    before = _snapshot(manager)
    capsys.readouterr()

    # ... is refused at the apply,
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(report)]) == 1
    out = capsys.readouterr().out
    assert "REFUSING" in out and str(loser) in out and "'The Final Empire'" in out and "IntegrityError" not in out
    assert _snapshot(manager) == before

    # and a new dry run refuses too, writing no report to approve.
    report.unlink()
    assert clean_catalog.main(["--merge-works"]) == 1
    out = capsys.readouterr().out
    assert "REFUSING the works merge" in out and str(loser) in out
    assert list((tmp_path / "data" / "reports").glob("works-merge-*.txt")) == []
    assert _snapshot(manager) == before


# --- before the migration (rule 11) -------------------------------------------------------------------------------


def test_the_fixture_really_is_the_pre_migration_schema(pre_migration):
    with pre_migration.engine.connect() as connection:
        found = inspect(connection)
        assert not found.has_table("work_alternative_titles")
        assert found.has_table("works") and found.has_table("work_series")
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar() == PRE
    with pre_migration.get_session() as session:
        assert alternative_titles.readable(session) is False
        assert service.links_can_be_read(session) is True


def test_the_lookup_answers_as_today_without_the_table(pre_migration, monkeypatch, capsys):
    ids = _add(pre_migration)
    _no_sources(monkeypatch)
    assert two_phase.enrich_fast("Mistborn", SANDERSON, "ebook") == (ids["mistborn"], False)
    assert two_phase.enrich_fast("mistborn (Mistborn, #1)", SANDERSON, "ebook") == (ids["mistborn"], False)
    assert _found(pre_migration, "Mistborn (Mistborn, #2)") == []
    assert _found(pre_migration, "The Final Empire") == []
    assert _found(pre_migration, "Fourth Wing", "Rebecca Yarros") == [ids["wing"]]
    with pre_migration.get_session() as session:
        assert two_phase.other_works_titled(session, ids["elantris"], "Mistborn") == [ids["mistborn"]]
    # A new book is still made, and nothing names a table that is not there.
    sources = _Sources()
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: sources)
    new_id, created = two_phase.enrich_fast("Warbreaker", SANDERSON, "ebook")
    assert created is True and new_id not in ids.values()
    assert "alternative_title_match" not in capsys.readouterr().out


def test_the_works_merge_plans_and_applies_without_the_table(pre_migration, tmp_path, monkeypatch, capsys, db_url):
    survivor, loser = _merge_pair(pre_migration)
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    assert clean_catalog.main(["--merge-works"]) == 0
    (report,) = (tmp_path / "data" / "reports").glob("works-merge-*.txt")
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", str(report)]) == 0
    assert "REFUSING" not in capsys.readouterr().out
    with pre_migration.get_session() as session:
        assert session.get(Work, loser) is None and session.get(Work, survivor) is not None


def test_the_rename_tools_operations_dry_run_apply_and_undo_without_the_table(pre_migration, tmp_path, capsys):
    ids = _add(pre_migration)
    before = _snapshot(pre_migration, alternatives=False)
    titles = tmp_path / "titles.txt"
    titles.write_text(f"title {ids['elantris']} Elantris: Tenth Anniversary Edition  # a test of the old lines\n")

    report = _dry_run(tmp_path, "report", "--corrections", titles)
    assert report["summary"]["by_kind"] == {"drop_label": 1, "trim": 0, "set_title": 1, "also_titled": 0}
    assert "also" not in report["inputs"]
    assert _consume(tmp_path, "--apply") == 0
    with pre_migration.engine.connect() as connection:
        now = dict(connection.execute(select(Work.id, Work.title)).all())
    assert (now[ids["wing"]], now[ids["elantris"]]) == ("Fourth Wing", "Elantris: Tenth Anniversary Edition")
    assert _consume(tmp_path, "--undo") == 0
    assert _snapshot(pre_migration, alternatives=False) == before

    # An "also" line needs the table, and says which migration.
    capsys.readouterr()
    assert _dry_run(tmp_path, "also", "--corrections", _list(tmp_path, ids), expect=1) is None
    assert alternative_titles.MIGRATION in capsys.readouterr().out
    assert not (tmp_path / "also.md").exists()


def test_the_database_is_back_at_head_after_the_tests_above(db_url):
    m = DatabaseManager(db_url)
    try:
        with m.get_session() as session:
            assert alternative_titles.readable(session) is True
    finally:
        m.engine.dispose()
