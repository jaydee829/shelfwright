"""GH #300 / ADR-110: the owner's rulings on series, driven the way the operator runs them
(CLAUDE.md rule 6) against Postgres: a corrections file, `--corrections-only` dry run, the
reviewed report, and `--apply --report <it> --expect-report-sha256 <sha>`.

Seeded catalog (invented books), one shape per ruling the owner needs:

* "Oath of Ash (Ember Vow, #1)" and "Crown of Ash (Ember Vow, #2)": the sources did not
  agree and nothing was stored; `link` creates "Ember Vow Duet" (Hardcover 4521) for both;
* "Salt and Silver (The Glass Coast, #1)" on Hardcover's "A Tide of Lies" (8800): `name`;
* "Ashen Throne (Hollow Kings, #1)" on a label's own row "Hollow Kings", beside
  Hardcover's "Hollow Kings Duet" (7001) holding "Ashen Crown": `merge`;
* "The Falcon's Flight" and "The Falcon's Fall" on two Hardcover rows "The Falcon Trilogy"
  (4100 and 4199): `merge`;
* "A Short Thriller" on "QuickReads" (6100), with no position: `not_a_series`;
* "Night Harbour", another author's "Harbour Nights" (6200), and a reader's reading history:
  what every ruling must leave alone.

Every test compares works, authors, credits, editions, users, reading history, series (with
the rulings' columns) and links before and after. The last tests run the later paths that
must not undo a ruling (a links dry run, the live write path, the works merge) and the code
on the schema BEFORE migration f2a3b4c5d6e7 (rule 11)."""

from __future__ import annotations

import importlib.util
import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from sqlalchemy import insert, text

from agentic_librarian.db.models import Author, Edition, ReadingHistory, User, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.series import names, service
from alembic import command

pytestmark = pytest.mark.db_integration

_REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("clean_catalog", _REPO / "scripts" / "clean_catalog.py")
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)

WRITER, OTHER = "Rhea Calloway", "Tomas Brandvold"
WORKS = {
    "oath": ("Oath of Ash (Ember Vow, #1)", WRITER),
    "crown": ("Crown of Ash (Ember Vow, #2)", WRITER),
    "salt": ("Salt and Silver (The Glass Coast, #1)", WRITER),
    "throne": ("Ashen Throne (Hollow Kings, #1)", WRITER),
    "ashen_crown": ("Ashen Crown", WRITER),
    "flight": ("The Falcon's Flight", WRITER),
    "fall": ("The Falcon's Fall", WRITER),
    "thriller": ("A Short Thriller", WRITER),
    "harbour": ("Night Harbour", OTHER),
}


def _raw(series_id: int, name: str, position) -> dict:
    return {
        "series_id": series_id,
        "name": name,
        "position": position,
        "details": None if position is None else str(position),
        "compilation": False,
        "featured": False,
        "books_count": None,
        "primary_books_count": None,
        "is_completed": None,
    }


class FakeHardcover:
    """Answers like `HardcoverScout.search` (test_series_backfill_db.py's fake)."""

    catalog_record = True
    source_name = "HardcoverScout"

    def __init__(self, answers: dict) -> None:
        self.answers = answers
        self.asked: list[str] = []

    def _make_request(self, method, url, **kwargs):
        return {}

    def search(self, title, author, *, format):
        self._make_request("POST", "search")
        self.asked.append(title)
        given = self.answers.get(title)
        if given is None:
            return {}
        self._make_request("POST", "book")
        book_id, links = given
        return {
            "title": title.split(" (")[0],
            "contributors": [{"name": author, "role": "Author"}],
            "series_links": links,
            "hardcover_book_id": book_id,
            "direct_candidate": True,
        }


class NoOpenLibrary:
    catalog_record = True
    source_name = "OpenLibraryScout"

    def _fetch_json(self, method, url, **kwargs):
        return {}

    def search(self, title, author, *, format):
        return {}

    def work_subjects(self, work_key):
        return []


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    monkeypatch.setenv("DATABASE_URL", db_url)


def _insert_series(connection, name: str, key: str, hardcover_id: int | None) -> UUID:
    series_id = uuid4()
    connection.execute(
        insert(service.SERIES).values(id=series_id, name=name, match_key=key, hardcover_series_id=hardcover_id)
    )
    return series_id


def _insert_link(connection, work_id: UUID, series_id: UUID, position, source: str = "hardcover") -> None:
    connection.execute(
        insert(service.WORK_SERIES).values(
            work_id=work_id,
            series_id=series_id,
            position=None if position is None else Decimal(str(position)),
            position_text=None if position is None else str(position),
            is_compilation=False,
            source=source,
        )
    )


def _seed(manager) -> tuple[dict[str, UUID], dict[str, UUID]]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        authors: dict[str, UUID] = {}
        for key, (title, name) in WORKS.items():
            work = Work(title=title)
            session.add(work)
            session.flush()
            ids[key] = work.id
            edition = Edition(work_id=work.id, format="ebook")
            session.add(edition)
            if name not in authors:
                author = Author(name=name)
                session.add(author)
                session.flush()
                authors[name] = author.id
            session.add(WorkContributor(work_id=work.id, author_id=authors[name], role="Author"))
            session.flush()
            if key == "harbour":
                reader = User(email="reader@example.test")
                session.add(reader)
                session.flush()
                session.add(ReadingHistory(edition_id=edition.id, user_id=reader.id, date_completed=date(2026, 3, 1)))
        session.flush()
    rows: dict[str, UUID] = {}
    with manager.engine.begin() as connection:
        rows["tide"] = _insert_series(connection, "A Tide of Lies", "tide of lies", 8800)
        rows["hollow_label"] = _insert_series(connection, "Hollow Kings", "hollow kings", None)
        rows["hollow_duet"] = _insert_series(connection, "Hollow Kings Duet", "hollow kings duet", 7001)
        rows["falcon"] = _insert_series(connection, "The Falcon Trilogy", "falcon", 4100)
        rows["falcon_twin"] = _insert_series(connection, "The Falcon Trilogy", "falcon", 4199)
        rows["quickreads"] = _insert_series(connection, "QuickReads", "quickreads", 6100)
        rows["harbour"] = _insert_series(connection, "Harbour Nights", "harbour nights", 6200)
        _insert_link(connection, ids["salt"], rows["tide"], 1)
        _insert_link(connection, ids["throne"], rows["hollow_label"], 1, "title_label")
        _insert_link(connection, ids["ashen_crown"], rows["hollow_duet"], 2)
        _insert_link(connection, ids["flight"], rows["falcon"], 1)
        _insert_link(connection, ids["fall"], rows["falcon_twin"], 2)
        _insert_link(connection, ids["thriller"], rows["quickreads"], None)
        _insert_link(connection, ids["harbour"], rows["harbour"], 1)
    return ids, rows


_TABLES = {
    "works": "SELECT id, title FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "editions": "SELECT id, work_id, format FROM editions",
    "users": "SELECT id, email FROM users",
    "reading_history": "SELECT id, edition_id, user_id, date_completed FROM reading_history",
    "series": (
        "SELECT id, name, match_key, alias_keys, hardcover_series_id, alias_hardcover_ids, "
        "owner_named_at IS NOT NULL, not_a_series_at IS NOT NULL, order_matters, order_decided_by, merged_series_ids "
        "FROM series"
    ),
    "work_series": (
        "SELECT work_id, series_id, position, position_end, position_text, is_compilation, source, agreed_with "
        "FROM work_series"
    ),
}


def _snapshot(manager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _links(manager) -> set[tuple]:
    with manager.engine.connect() as connection:
        return {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT w.title, s.name, ws.position, ws.source FROM work_series ws "
                    "JOIN works w ON w.id = ws.work_id JOIN series s ON s.id = ws.series_id"
                )
            )
        }


def _rulings_file(tmp_path: Path, ids, rows) -> Path:
    lines = [
        "# The owner's rulings of 2026-12-25 (invented books)",
        f"link {ids['oath']} hardcover:4521 1 Ember Vow Duet",
        f"link {ids['crown']} hardcover:4521 2 Ember Vow Duet",
        "name hardcover:8800 The Glass Coast",
        "merge hardcover:4199 into hardcover:4100",
        "not_a_series hardcover:6100",
        f"merge {rows['hollow_label']} into hardcover:7001",
    ]
    path = tmp_path / "rulings.txt"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _dry_run(tmp_path: Path, name: str, *arguments: str, expect: int = 0) -> tuple[Path, dict | None]:
    report = tmp_path / name
    assert sb.main(["--report", str(report), *arguments]) == expect
    return report, (json.loads(report.read_text(encoding="utf-8")) if report.exists() else None)


def _apply(report: Path, sha: str | None = None) -> int:
    return sb.main(["--apply", "--report", str(report), "--expect-report-sha256", sha or _sha(report)])


def _sha(path: Path) -> str:
    return report_store.sha256(path.read_bytes())


EXPECTED_SERIES = {
    ("Ember Vow Duet", "ember vow duet", (), 4521, (), True, False),
    ("The Glass Coast", "glass coast", ("tide of lies",), 8800, (), True, False),
    ("Hollow Kings Duet", "hollow kings duet", ("hollow kings",), 7001, (), False, False),
    ("The Falcon Trilogy", "falcon", (), 4100, (4199,), False, False),
    ("QuickReads", "quickreads", (), 6100, (), False, True),
    ("Harbour Nights", "harbour nights", (), 6200, (), False, False),
}
EXPECTED_LINKS = {
    ("Oath of Ash (Ember Vow, #1)", "Ember Vow Duet", Decimal(1), "operator"),
    ("Crown of Ash (Ember Vow, #2)", "Ember Vow Duet", Decimal(2), "operator"),
    ("Salt and Silver (The Glass Coast, #1)", "The Glass Coast", Decimal(1), "hardcover"),
    ("Ashen Throne (Hollow Kings, #1)", "Hollow Kings Duet", Decimal(1), "title_label"),
    ("Ashen Crown", "Hollow Kings Duet", Decimal(2), "hardcover"),
    ("The Falcon's Flight", "The Falcon Trilogy", Decimal(1), "hardcover"),
    ("The Falcon's Fall", "The Falcon Trilogy", Decimal(2), "hardcover"),
    ("Night Harbour", "Harbour Nights", Decimal(1), "hardcover"),
}


def _series_shape(snapshot: dict) -> set[tuple]:
    """Each series row without its id, and without the order columns (asserted untouched)."""
    return {row[1:8] for row in snapshot["series"]}


def _apply_rulings(manager, tmp_path) -> tuple[dict, dict]:
    ids, rows = _seed(manager)
    path = _rulings_file(tmp_path, ids, rows)
    report, _payload = _dry_run(tmp_path, "rulings.json", "--corrections", str(path), "--corrections-only")
    assert _apply(report) == 0
    return ids, rows


def test_the_operator_round_trip_applies_every_ruling_exactly_and_touches_nothing_else(manager, tmp_path, capsys):
    ids, rows = _seed(manager)
    before = _snapshot(manager)
    path = _rulings_file(tmp_path, ids, rows)

    report_path, report = _dry_run(tmp_path, "rulings.json", "--corrections", str(path), "--corrections-only")

    assert _snapshot(manager) == before, "a dry run must change nothing"
    assert report["summary"]["by_operation"] == {
        **dict.fromkeys(sb.OPERATIONS, 0),
        "create_ruled_series": 1,
        "add_operator_link": 2,
        "name_series": 1,
        "merge_move_link": 2,
        "merge_series": 2,
        "unlink_not_a_series": 1,
        "not_a_series": 1,
    }
    assert report["summary"]["rulings"] == 6
    assert [entry["operation"] for entry in report["rulings"]] == [
        "add_operator_link",
        "add_operator_link",
        "name_series",
        "merge_series",
        "merge_series",
        "not_a_series",
    ]
    removed = report["rulings"][-1]["links_removed"]
    assert [(e["work_id"], e["position"], e["source"]) for e in removed] == [(str(ids["thriller"]), None, "hardcover")]
    assert "reader@example.test" not in report_path.read_text(encoding="utf-8")

    capsys.readouterr()
    assert _apply(report_path) == 0
    out = capsys.readouterr().out
    assert "  merge_series: 2" in out and "  create_ruled_series: 1" in out
    after = _snapshot(manager)

    assert _series_shape(after) == EXPECTED_SERIES
    assert _links(manager) == EXPECTED_LINKS
    # The merged rows are gone and no row is left without its reviewed meaning.
    assert {row[0] for row in after["series"]} >= {rows["tide"], rows["hollow_duet"], rows["falcon"], rows["harbour"]}
    assert not {row[0] for row in after["series"]} & {rows["hollow_label"], rows["falcon_twin"]}
    # The order columns were not touched.
    assert {(row[8], row[9]) for row in after["series"]} == {(True, None)}
    for table in ("works", "authors", "work_contributors", "editions", "users", "reading_history"):
        assert after[table] == before[table], table
    # Another author's series and its link: untouched.
    harbour = (ids["harbour"], rows["harbour"], Decimal(1), None, "1", False, "hardcover", None)
    assert harbour in after["work_series"] and harbour in before["work_series"]

    # The same report again refuses: its plan no longer exists.
    assert _apply(report_path) == 1
    assert "the database has drifted from the report" in capsys.readouterr().out
    assert _snapshot(manager) == after

    # The same file again, merge lines by row id included: every ruling is in force (a merged
    # row's id is kept by its survivor) and nothing is planned. The file is kept and passed.
    _path, again = _dry_run(tmp_path, "again.json", "--corrections", str(path), "--corrections-only")
    assert again["operations"] == []
    assert [entry["operation"] for entry in again["rulings"]] == [
        "already_in_force",
        "already_in_force",
        "already_in_force",
        "merge_in_force",
        "merge_in_force",
        "already_in_force",
    ]
    assert _snapshot(manager) == after
    merged = {row[0]: set(row[10]) for row in after["series"]}
    assert merged[rows["falcon"]] == {rows["falcon_twin"]} and merged[rows["hollow_duet"]] == {rows["hollow_label"]}


def _comparable(catalog: sb.Catalog) -> tuple[dict, dict, dict]:
    """A catalog as the plan and the database can both hold it: rows without their created
    time and the authors the plan derives, links as sets (the database returns no order)."""
    rows = {str(r.id): replace(r, author_keys=frozenset(), created_at=None) for r in catalog.series}
    links = {work_id: frozenset(held) for work_id, held in catalog.links.items() if held}
    return dict(catalog.works), rows, links


def test_the_real_apply_leaves_exactly_the_catalog_the_plan_promised(manager, tmp_path):
    """The settle harness (test_series_rulings_settle.py) takes the plan's own `after` catalog
    as what the apply does. Here the real apply runs on Postgres a plan with a created row,
    a rename, two merges, a dismissal and a removal, and the catalog read back equals that
    `after` field by field (created time aside); a second dry run plans nothing."""
    ids, rows = _seed(manager)
    path = _rulings_file(tmp_path, ids, rows)
    removal = f"remove {ids['harbour']} {rows['harbour']}"
    path.write_text(path.read_text(encoding="utf-8") + removal + "\n", encoding="utf-8")
    with manager.get_session() as session:
        before = sb.load_catalog(session)
    corrections, rulings = sb.parse_operator_file(path.read_text(encoding="utf-8"))
    planned = sb.plan_backfill(before, sb.PlanInputs((), corrections, sb.CORRECTIONS_ONLY, rulings))
    kinds = {token[0] for token in planned.operations()}
    assert {"create_ruled_series", "name_series", "merge_series", "not_a_series", "remove_link"} <= kinds

    report_path, report = _dry_run(tmp_path, "promised.json", "--corrections", str(path), "--corrections-only")
    assert report["operations"] == [list(token) for token in planned.operations()]
    assert _apply(report_path) == 0
    with manager.get_session() as session:
        applied = sb.load_catalog(session)

    assert _comparable(applied) == _comparable(planned.after)
    _again_path, again = _dry_run(tmp_path, "promised-again.json", "--corrections", str(path), "--corrections-only")
    assert again["operations"] == []


def _link_written_to_the_merged_row(connection, ids, rows) -> None:
    _insert_link(connection, ids["oath"], rows["falcon_twin"], 3)


def _named_row_renamed(connection, ids, rows) -> None:
    connection.execute(text("UPDATE series SET name = 'Tide of Lies' WHERE id = :s"), {"s": rows["tide"]})


def _link_written_to_the_dismissed_row(connection, ids, rows) -> None:
    _insert_link(connection, ids["harbour"], rows["quickreads"], None)


def _ruled_series_stored_meanwhile(connection, ids, rows) -> None:
    _insert_series(connection, "Ember Vow Duet", "ember vow duet", 4521)


@pytest.mark.parametrize(
    ("change", "gone"),
    [
        (_link_written_to_the_merged_row, None),
        (_named_row_renamed, "name_series"),
        (_link_written_to_the_dismissed_row, None),
        (_ruled_series_stored_meanwhile, "create_ruled_series"),
    ],
    ids=["a_link_to_the_merged_row", "the_named_row_renamed", "a_link_to_the_dismissed_row", "the_row_now_exists"],
)
def test_the_apply_refuses_drift_naming_it_and_changes_nothing(manager, tmp_path, capsys, change, gone):
    ids, rows = _seed(manager)
    path = _rulings_file(tmp_path, ids, rows)
    report_path, _report = _dry_run(tmp_path, "rulings.json", "--corrections", str(path), "--corrections-only")
    with manager.engine.begin() as connection:
        change(connection, ids, rows)
    drifted = _snapshot(manager)
    capsys.readouterr()

    assert _apply(report_path) == 1

    out = capsys.readouterr().out
    assert "the database has drifted from the report" in out
    if gone:
        assert f"in the report, no longer planned: ['{gone}'" in out
    assert _snapshot(manager) == drifted


def test_the_apply_needs_the_approved_reports_exact_bytes(manager, tmp_path):
    ids, rows = _seed(manager)
    path = _rulings_file(tmp_path, ids, rows)
    report_path, _report = _dry_run(tmp_path, "rulings.json", "--corrections", str(path), "--corrections-only")
    before = _snapshot(manager)

    assert _apply(report_path, "0" * 64) == 1
    assert sb.main(["--apply", "--report", str(report_path)]) == 1
    edited = json.loads(report_path.read_text(encoding="utf-8"))
    edited["inputs"]["rulings"][0][4] = "Ember Vow"
    edited_path = tmp_path / "edited.json"
    edited_path.write_text(json.dumps(edited), encoding="utf-8")
    assert _apply(edited_path) == 1

    assert _snapshot(manager) == before


def test_a_later_links_dry_run_respects_every_ruling(manager, tmp_path, monkeypatch):
    ids, _rows = _apply_rulings(manager, tmp_path)
    with manager.get_session() as session:
        author_id = session.query(Author.id).filter_by(name=WRITER).scalar()
        third = Work(title="The Falcon's End")
        session.add(third)
        session.flush()
        session.add(WorkContributor(work_id=third.id, author_id=author_id, role="Author"))
        third_id = third.id
    hardcover = FakeHardcover(
        {
            # Hardcover still disagrees with the owner on the Ember books, and has no record of
            # the label-only ones: neither may bring a second row or move the owner's links.
            "Crown of Ash (Ember Vow, #2)": (501, [_raw(4521, "Ember Vow Duet", 3)]),
            "Salt and Silver (The Glass Coast, #1)": (502, [_raw(8800, "A Tide of Lies", 1)]),
            "The Falcon's End": (503, [_raw(4199, "The Falcon Trilogy", 3)]),
            "A Short Thriller": (504, [_raw(6100, "QuickReads", None)]),
        }
    )
    monkeypatch.setattr(sb, "_hardcover_scout", lambda: hardcover)
    monkeypatch.setattr(sb, "_open_library_scout", NoOpenLibrary)
    before = _snapshot(manager)

    # Run WITHOUT the corrections file: every ruling the apply wrote is in the database, and a
    # link ruling's stand-in for its book's label is read from the owner's stored link.
    report_path, report = _dry_run(
        tmp_path,
        "links.json",
        "--no-corrections",
        "--checkpoint",
        str(tmp_path / "answers.jsonl"),
        "--request-interval",
        "0",
    )

    # One operation: the third Falcon book, filed under the merged id, joins the survivor.
    assert [token[:2] for token in report["operations"]] == [["link", str(third_id)]]
    assert {e["series"] for e in report["report_only"]["held_back_not_a_series"]} == {"QuickReads"}
    assert {e["label"] for e in report["report_only"]["suppressed_by_correction"]} == {"Ember Vow"}
    assert report["series_created"] == []
    assert _apply(report_path) == 0
    after = _snapshot(manager)
    assert _series_shape(after) == EXPECTED_SERIES
    assert _links(manager) == EXPECTED_LINKS | {("The Falcon's End", "The Falcon Trilogy", Decimal(3), "hardcover")}
    assert len(after["work_series"]) == len(before["work_series"]) + 1


def test_the_live_write_path_respects_every_ruling(manager, tmp_path):
    """A book added after the rulings, whose sources name a merged Hardcover id, the dismissed
    series by its Hardcover id, a label of the dismissed row's name, and the named series under
    Hardcover's old name. The dismissed row has a Hardcover id, so it holds back by that id only:
    the label makes an id-less row of its own (the review of PR #329)."""
    _ids, rows = _apply_rulings(manager, tmp_path)
    with manager.get_session() as session:
        author_id = session.query(Author.id).filter_by(name=WRITER).scalar()
        work = Work(title="A Late Arrival")
        session.add(work)
        session.flush()
        session.add(WorkContributor(work_id=work.id, author_id=author_id, role="Author"))
        session.flush()
        result = service.write_work_links(
            session,
            work.id,
            [
                *names.hardcover_links(
                    [
                        _raw(4199, "The Falcon Trilogy", 4),
                        _raw(6100, "QuickReads", 2),
                        _raw(8800, "A Tide of Lies", 2),
                    ]
                ),
                *names.label_links("A Late Arrival (QuickReads, #2)"),
            ],
        )
        work_id = work.id

    assert (result.series_created, result.series_adopted, result.links_added) == (1, 0, 3)
    after = _snapshot(manager)
    assert _series_shape(after) == EXPECTED_SERIES | {("QuickReads", "quickreads", (), None, (), False, False)}
    (label_row,) = [row[0] for row in after["series"] if row[1] == "QuickReads" and row[4] is None]
    assert {(row[1], row[2]) for row in after["work_series"] if row[0] == work_id} == {
        (rows["falcon"], Decimal(4)),
        (rows["tide"], Decimal(2)),
        (label_row, Decimal(2)),
    }


_ISBN = "9781039452275"


@pytest.fixture
def merge_reports(db_url, monkeypatch, tmp_path):
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "data" / "reports"


def test_a_works_merge_keeps_the_owners_link_and_the_ruled_series(manager, tmp_path, merge_reports, capsys):
    """Two copies of one book: the loser holds the owner's link (a `link` ruling that created
    the row), the survivor Hardcover's at the same place. The merge keeps the owner's."""
    with manager.get_session() as session:
        author = Author(name="Mara Ellison")
        survivor = Work(title="The Salt Clock", deep_enriched_at=datetime(2026, 6, 12, tzinfo=UTC))
        loser = Work(title="The Salt Clock")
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
        survivor_id, loser_id = survivor.id, loser.id
    rulings = tmp_path / "rulings.txt"
    rulings.write_text(f"link {loser_id} hardcover:9001 8 Lanternfall\n", encoding="utf-8")
    report_path, _r = _dry_run(tmp_path, "r.json", "--corrections", str(rulings), "--corrections-only")
    assert _apply(report_path) == 0
    (lanternfall,) = [row[0] for row in _snapshot(manager)["series"]]
    with manager.engine.begin() as connection:
        _insert_link(connection, survivor_id, lanternfall, 8)
    capsys.readouterr()

    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (apply_line,) = [line for line in out.splitlines() if line.startswith("apply with: ")]
    printed = apply_line.removeprefix("apply with: --merge-works-apply --yes --report ")
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed]) == 0

    after = _snapshot(manager)
    assert after["works"] == {(survivor_id, "The Salt Clock")}
    assert after["work_series"] == {(survivor_id, lanternfall, Decimal(8), None, "8", False, "operator", None)}
    assert _series_shape(after) == {("Lanternfall", "lanternfall", (), 9001, (), True, False)}


# --- rule 11: the code of this branch on the schema before f2a3b4c5d6e7 ------------------------------


@pytest.fixture
def before_rulings(db_url, monkeypatch):
    """The test database taken back to e1f2a3b4c5d6 (the series tables without the rulings
    columns), and returned to head whatever the test did. Absolute Alembic paths: a test here
    changes the working directory (test_series_pre_migration_db.py's lesson)."""
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    cfg = Config(str(_REPO / "alembic.ini"))
    cfg.set_main_option("script_location", str(_REPO / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, service.MIGRATION)
    try:
        m = DatabaseManager(db_url)
        try:
            yield m
        finally:
            m.engine.dispose()
    finally:
        command.upgrade(cfg, "head")


def test_before_the_rulings_migration_the_writer_skips_the_backfill_refuses_and_the_works_merge_runs(
    before_rulings, tmp_path, merge_reports, capsys, caplog
):
    manager = before_rulings
    with manager.engine.connect() as connection:
        columns = {row[0] for row in connection.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'series'"
        ))}  # fmt: skip
    assert not columns & set(service.RULING_COLUMNS) and "match_key" in columns
    with manager.get_session() as session:
        assert service.tables_exist(session) and not service.ruling_columns_exist(session)

    # The live write path: the book is kept, its series is not stored, and the warning says why.
    caplog.set_level("WARNING", logger=service.__name__)
    with manager.get_session() as session:
        work = Work(title="Guards of Ash")
        session.add(work)
        session.flush()
        result = service.write_work_links(session, work.id, names.hardcover_links([_raw(1018, "Discworld", 8)]))
    assert result.skipped == service.COLUMNS_MISSING
    assert "f2a3b4c5d6e7" in caplog.text

    # The backfill refuses, naming the migration.
    capsys.readouterr()
    rulings = tmp_path / "rulings.txt"
    rulings.write_text("not_a_series hardcover:6100\n", encoding="utf-8")
    _path, report = _dry_run(tmp_path, "r.json", "--corrections", str(rulings), "--corrections-only", expect=1)
    assert report is None and "f2a3b4c5d6e7" in capsys.readouterr().out

    # The works merge plans and applies, carrying a series link (it reads no ruling column).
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
        survivor_id, loser_id = survivor.id, loser.id
    with manager.engine.begin() as connection:
        series_id = uuid4()
        connection.execute(
            text("INSERT INTO series (id, name, match_key, hardcover_series_id) VALUES (:i, 'Chicken', 'chicken', 77)"),
            {"i": series_id},
        )
        _insert_link(connection, loser_id, series_id, 1)
    capsys.readouterr()
    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (apply_line,) = [line for line in out.splitlines() if line.startswith("apply with: ")]
    printed = apply_line.removeprefix("apply with: --merge-works-apply --yes --report ")
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed]) == 0
    with manager.engine.connect() as connection:
        assert connection.execute(text("SELECT work_id FROM work_series")).scalars().all() == [survivor_id]
        assert connection.execute(text("SELECT count(*) FROM works WHERE id = :w"), {"w": loser_id}).scalar() == 0
