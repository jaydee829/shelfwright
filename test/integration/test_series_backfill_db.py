"""GH #300 links backfill, driven the way the operator runs it (CLAUDE.md rule 6): a dry run
through the command line writes the report and the checkpoint, and `--apply --report <that
file> --expect-report-sha256 <sha>` consumes it. Hardcover and Open Library are replaced by
fakes that answer each title as the scouts would (the scouts themselves replay recorded
answers in test_series_backfill_run.py); everything else is the real tool against Postgres.

Seeded catalog (well-known books, and made-up ones where a case needs an exact shape):

* "Unsouled (Cradle, #1)" and "Soulsmith": two volumes of one Hardcover series, one row;
* "Guards! Guards!": a book in a series and its sub-series, two links;
* "Blackflame (Cradle, #4)": the label disagrees with Hardcover (#3); Open Library says 3,
  so the label is outvoted and Hardcover's link is stored;
* "Midnight Riot (Rivers of London, #1)": the label names a series Hardcover does not list
  ("Peter Grant"); Open Library lists none, no two agree, nothing is stored;
* "A Web Serial (Tide Tales, #2)": Hardcover does not know it; linked from its label;
* "Piranesi": a record that lists no series; "An Unknown Chapbook": no record and no label;
* "An Anthology": no Author credit, never asked about.

Every test compares works, authors, credits, editions, series and work_series (every column
but `created_at`) before and after, so a row changed that the report did not name fails.
Each drift test asserts that the refusal names the operation that changed.

The last tests are the round trip with the works merge (`clean_catalog.py --merge-works`):
links this tool wrote are carried by a merge, and a wrong stored link that blocks a merge is
corrected through this tool's own report and apply, after which the merge goes through."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, text

from agentic_librarian.db.models import Author, Edition, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import report_store
from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.scouts.errors import SourceUnavailableError
from agentic_librarian.scouts.metadata_scout import APIScout
from agentic_librarian.series import service

pytestmark = pytest.mark.db_integration

_spec = importlib.util.spec_from_file_location(
    "clean_catalog", Path(__file__).resolve().parents[2] / "scripts" / "clean_catalog.py"
)
clean_catalog = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(clean_catalog)


def _raw(series_id: int, name: str, position, count=None) -> dict:
    return {
        "series_id": series_id,
        "name": name,
        "position": position,
        "details": None if position is None else str(position),
        "compilation": False,
        "featured": False,
        "books_count": count,
        "primary_books_count": count,
        "is_completed": None,
    }


CRADLE = "Cradle"
CITY_WATCH = "Discworld - Ankh-Morpork City Watch"
# key: (title, Author credits)
WORKS = {
    "unsouled": ("Unsouled (Cradle, #1)", ["Will Wight"]),
    "soulsmith": ("Soulsmith", ["Will Wight"]),
    "blackflame": ("Blackflame (Cradle, #4)", ["Will Wight"]),
    "guards": ("Guards! Guards!", ["Terry Pratchett"]),
    "rivers": ("Midnight Riot (Rivers of London, #1)", ["Ben Aaronovitch"]),
    "serial": ("A Web Serial (Tide Tales, #2)", ["Mara Ellison"]),
    "piranesi": ("Piranesi", ["Susanna Clarke"]),
    "chapbook": ("An Unknown Chapbook", ["Mara Ellison"]),
    "anthology": ("An Anthology", []),
}
ASKABLE = sum(1 for _title, authors in WORKS.values() if authors)
# Hardcover's answer per title: (book id, series links), or None for no record.
HARDCOVER = {
    "Unsouled (Cradle, #1)": (501, [_raw(2001, CRADLE, 1, 12)]),
    "Soulsmith": (502, [_raw(2001, CRADLE, 2, 12)]),
    "Blackflame (Cradle, #4)": (503, [_raw(2001, CRADLE, 3, 12)]),
    "Guards! Guards!": (446212, [_raw(1018, "Discworld", 8, 41), _raw(11094, CITY_WATCH, 1, 8)]),
    "Midnight Riot (Rivers of London, #1)": (601, [_raw(3001, "Peter Grant", 1, 9)]),
    "A Web Serial (Tide Tales, #2)": None,
    "Piranesi": (701, []),
    "An Unknown Chapbook": None,
}
# Open Library's `open_library_series` per title it is asked about.
OPEN_LIBRARY = {
    "Blackflame (Cradle, #4)": {
        "work_key": "/works/OL3W",
        "work": [{"name": "Cradle", "position": "3"}],
        "editions": [],
    },
    "Midnight Riot (Rivers of London, #1)": {"work_key": "/works/OL9W", "work": [], "editions": []},
}
OPEN_LIBRARY_SUBJECTS = {"/works/OL9W": ["Fiction", "London (England)"]}


class FakeHardcover:
    """Answers like `HardcoverScout.search`: two requests for a found title, one for no
    record, a record the guard accepts."""

    catalog_record = True
    source_name = "HardcoverScout"

    def __init__(self) -> None:
        self.answers = dict(HARDCOVER)
        self.asked: list[tuple[str, str, str]] = []

    def _make_request(self, method, url, **kwargs):
        return {}

    def search(self, title, author, *, format):
        self._make_request("POST", "search")
        self.asked.append((title, author, format))
        given = self.answers.get(title)
        if isinstance(given, Exception):
            raise given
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


class FakeOpenLibrary:
    """Answers like `OpenLibraryScout`: a search, and a work's subjects."""

    catalog_record = True
    source_name = "OpenLibraryScout"

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.subjects_asked: list[str] = []

    def _fetch_json(self, method, url, **kwargs):
        return {}

    def search(self, title, author, *, format):
        self._fetch_json("GET", "search")
        self.asked.append(title)
        record = OPEN_LIBRARY.get(title)
        if record is None:
            return {}
        return {
            "title": title.split(" (")[0],
            "contributors": [{"name": author, "role": "Author"}],
            "open_library_series": record,
            "direct_candidate": True,
        }

    def work_subjects(self, work_key):
        self._fetch_json("GET", work_key)
        self.subjects_asked.append(work_key)
        return OPEN_LIBRARY_SUBJECTS[work_key]


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    monkeypatch.setenv("DATABASE_URL", db_url)


@pytest.fixture
def sources(monkeypatch) -> tuple[FakeHardcover, FakeOpenLibrary]:
    hardcover, second = FakeHardcover(), FakeOpenLibrary()
    monkeypatch.setattr(sb, "_hardcover_scout", lambda: hardcover)
    monkeypatch.setattr(sb, "_open_library_scout", lambda: second)
    return hardcover, second


def _seed(manager) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        authors: dict[str, UUID] = {}
        for key, (title, names) in WORKS.items():
            work = Work(title=title)
            session.add(work)
            session.flush()
            ids[key] = work.id
            session.add(Edition(work_id=work.id, format="ebook"))
            for name in names:
                if name not in authors:
                    author = Author(name=name)
                    session.add(author)
                    session.flush()
                    authors[name] = author.id
                session.add(WorkContributor(work_id=work.id, author_id=authors[name], role="Author"))
        session.flush()
    return ids


_TABLES = {
    "works": "SELECT id, title FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "editions": "SELECT id, work_id, format, isbn_13, page_count, audio_minutes FROM editions",
    "series": (
        "SELECT id, name, match_key, alias_keys, hardcover_series_id, main_books_count, order_matters, "
        "order_decided_by FROM series"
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
    """(work title, series name, position, end, text, compilation, source, who agreed)."""
    with manager.engine.connect() as connection:
        return {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT w.title, s.name, ws.position, ws.position_end, ws.position_text, ws.is_compilation, "
                    "ws.source, ws.agreed_with FROM work_series ws JOIN works w ON w.id = ws.work_id "
                    "JOIN series s ON s.id = ws.series_id"
                )
            )
        }


def _dry_run(tmp_path: Path, name: str = "report.json", *extra: str, expect: int = 0) -> tuple[Path, dict | None]:
    report = tmp_path / name
    arguments = ["--report", str(report), "--request-interval", "0", *extra]
    if "--corrections-only" not in extra and "--checkpoint" not in extra:
        arguments += ["--checkpoint", str(tmp_path / "answers.jsonl")]
    if "--corrections" not in extra:
        arguments += ["--no-corrections"]
    assert sb.main(arguments) == expect
    return report, (json.loads(report.read_text(encoding="utf-8")) if report.exists() else None)


def _sha(path: Path) -> str:
    return report_store.sha256(path.read_bytes())


def _apply(report: Path) -> int:
    return sb.main(["--apply", "--report", str(report), "--expect-report-sha256", _sha(report)])


def _hardcover_link(title: str, series: str, position: int) -> tuple:
    return (title, series, Decimal(position), None, str(position), False, "hardcover", None)


EXPECTED_LINKS = {
    _hardcover_link("Unsouled (Cradle, #1)", CRADLE, 1),
    _hardcover_link("Soulsmith", CRADLE, 2),
    # The label said #4; Hardcover and Open Library say #3.
    _hardcover_link("Blackflame (Cradle, #4)", CRADLE, 3),
    _hardcover_link("Guards! Guards!", "Discworld", 8),
    _hardcover_link("Guards! Guards!", CITY_WATCH, 1),
    ("A Web Serial (Tide Tales, #2)", "Tide Tales", Decimal(2), None, "2", False, "title_label", None),
}


def test_dry_run_then_apply_writes_exactly_the_reported_links_and_nothing_else(manager, tmp_path, sources, capsys):
    hardcover, second = sources
    ids = _seed(manager)
    before = _snapshot(manager)
    assert before["series"] == set() and before["work_series"] == set()  # as prod is before the backfill

    report_path, report = _dry_run(tmp_path)

    assert _snapshot(manager) == before, "a dry run must change nothing"
    # Every work with an Author credit was asked about once, as an ebook; the anthology never.
    assert sorted(title for title, _author, _format in hardcover.asked) == sorted(HARDCOVER)
    assert {fmt for _title, _author, fmt in hardcover.asked} == {"ebook"}
    # Open Library: the two works whose label disagrees with Hardcover, and one work's subjects
    # (the label names a series nothing else speaks to).
    assert sorted(second.asked) == ["Blackflame (Cradle, #4)", "Midnight Riot (Rivers of London, #1)"]
    assert second.subjects_asked == ["/works/OL9W"]

    # --- the report says what will happen ---
    summary = report["summary"]
    assert summary["works_asked"] == ASKABLE
    assert summary["works_by_class"] == {
        **dict.fromkeys(sb.WORK_CLASSES, 0),
        sb.HARDCOVER_LINKS: 3,
        sb.DISPUTED: 2,
        sb.LABEL_ONLY: 1,
        sb.NO_SERIES_KNOWN: 1,
        sb.NOT_FOUND_NO_LABEL: 1,
        sb.NO_AUTHOR_CREDIT: 1,
    }
    assert summary["hardcover_answers"] == {"found": 6, "no_record": 2, "refused": 0, "ambiguous": 0, "failed": 0}
    assert summary["disputes_by_outcome"] == {"label_outvoted": 1, "no_two_agree": 1}
    assert summary["by_operation"] == {
        **dict.fromkeys(sb.OPERATIONS, 0),
        "create_series": 4,
        "link": 6,
    }
    assert summary["run"]["hardcover_requests"] == 2 * 6 + 2  # two a found work, one for no record
    assert summary["run"]["open_library_requests"] == 3
    assert {(s["name"], s["hardcover_series_id"], s["main_books_count"]) for s in report["series_created"]} == {
        (CRADLE, 2001, 12),
        ("Discworld", 1018, 41),
        (CITY_WATCH, 11094, 8),
        ("Tide Tales", None, None),
    }
    assert {w["title"] for w in report["works_linked"]} == {link[0] for link in EXPECTED_LINKS}
    blackflame = next(w for w in report["works_linked"] if w["work_id"] == str(ids["blackflame"]))
    assert blackflame["hardcover"] == {
        "status": "found",
        "book_id": 503,
        "record_title": "Blackflame",
        "asked_author": "Will Wight",
        "contributors": ["Will Wight"],
    }
    assert [(d["title"], d["kind"], d["outcome"]) for d in report["disputes"]] == sorted(
        [
            ("Blackflame (Cradle, #4)", "another_position", "label_outvoted"),
            ("Midnight Riot (Rivers of London, #1)", "another_series", "no_two_agree"),
        ],
        key=lambda item: str(ids["blackflame" if item[0].startswith("Blackflame") else "rivers"]),
    )
    only = report["report_only"]
    assert [e["title"] for e in only["no_two_agree"]] == ["Midnight Riot (Rivers of London, #1)"]
    assert only["not_settled"] == []
    assert {(e["title"], e["status"], e["label_used"]) for e in only["hardcover_not_found"]} == {
        ("A Web Serial (Tide Tales, #2)", "no_record", True),
        ("An Unknown Chapbook", "no_record", False),
    }
    assert only["no_author_credit"] == [{"work_id": str(ids["anthology"]), "title": "An Anthology"}]
    assert only["hardcover_failed"] == [] and only["stored_link_differs"] == []
    # No reader data: the report names works, authors, series and sources only.
    assert "reading_history" not in report_path.read_text(encoding="utf-8")

    # --- apply ---
    capsys.readouterr()
    assert _apply(report_path) == 0
    out = capsys.readouterr().out
    assert "  create_series: 4" in out and "  link: 6" in out
    after = _snapshot(manager)

    assert _links(manager) == EXPECTED_LINKS
    assert {row[1:] for row in after["series"]} == {
        (CRADLE, "cradle", (), 2001, 12, True, None),
        ("Discworld", "discworld", (), 1018, 41, True, None),
        (CITY_WATCH, "discworld ankh morpork city watch", (), 11094, 8, True, None),
        ("Tide Tales", "tide tales", (), None, None, True, None),
    }
    # The ids in the report are the ids in the database: what was reviewed is what exists.
    assert {str(row[0]) for row in after["series"]} == {s["series_id"] for s in report["series_created"]}
    assert {(str(row[0]), str(row[1])) for row in after["work_series"]} == {
        (token[1], token[2]) for token in report["operations"] if token[0] == "link"
    }
    # Nothing else moved: no work, author, credit or edition was touched.
    for table in ("works", "authors", "work_contributors", "editions"):
        assert after[table] == before[table], table
    # The counts the report promised are the counts in the database.
    with manager.engine.connect() as connection:
        linked = connection.execute(text("SELECT count(DISTINCT work_id) FROM work_series")).scalar()
        several = connection.execute(
            text("SELECT count(*) FROM (SELECT work_id FROM work_series GROUP BY work_id HAVING count(*) > 1) x")
        ).scalar()
    assert summary["after_apply"]["works_with_a_link"] == linked == 5
    assert summary["after_apply"]["works_in_more_than_one_series"] == several == 1
    assert summary["after_apply"]["links"] == len(after["work_series"]) == 6
    assert summary["after_apply"]["series_rows"] == len(after["series"]) == 4

    # Applying the same report again refuses: its plan no longer exists.
    assert _apply(report_path) == 1
    assert "the database has drifted from the report" in capsys.readouterr().out
    assert _snapshot(manager) == after

    # A new dry run from the same checkpoint asks nothing and plans nothing.
    hardcover.asked.clear()
    second.asked.clear()
    _again_path, again = _dry_run(tmp_path, "again.json")
    assert (hardcover.asked, second.asked) == ([], [])
    assert again["operations"] == []
    assert again["summary"]["run"]["answers_reused"] == ASKABLE
    assert _snapshot(manager) == after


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


def _a_book_was_added_in_the_series(connection, ids) -> None:
    """The write path stored Hardcover's Cradle for a book added after the dry run."""
    _insert_series(connection, CRADLE, "cradle", 2001)


def _the_same_link_was_written(connection, ids) -> None:
    series_id = _insert_series(connection, "Discworld", "discworld", 1018)
    _insert_link(connection, ids["guards"], series_id, 8)


def _a_label_row_appeared(connection, ids) -> None:
    """An import stored the same author's "(Cradle, #9)" as an id-less row: the reviewed
    creation is now an adoption."""
    work_id = uuid4()
    connection.execute(insert(Work.__table__).values(id=work_id, title="Wintersteel (Cradle, #9)"))
    (author_id,) = connection.execute(
        text("SELECT author_id FROM work_contributors WHERE work_id = :w"), {"w": ids["unsouled"]}
    ).one()
    connection.execute(insert(WorkContributor.__table__).values(work_id=work_id, author_id=author_id, role="Author"))
    series_id = _insert_series(connection, "Cradle", "cradle", None)
    _insert_link(connection, work_id, series_id, 9, "title_label")


def _a_work_was_retitled(connection, ids) -> None:
    connection.execute(text("UPDATE works SET title = 'Soulsmith (Cradle, #2)' WHERE id = :w"), {"w": ids["soulsmith"]})


def _a_work_was_deleted(connection, ids) -> None:
    for table in ("work_contributors", "editions"):
        connection.execute(text(f"DELETE FROM {table} WHERE work_id = :w"), {"w": ids["soulsmith"]})
    connection.execute(text("DELETE FROM works WHERE id = :w"), {"w": ids["soulsmith"]})


def _a_credit_was_added(connection, ids) -> None:
    author_id = uuid4()
    connection.execute(insert(Author.__table__).values(id=author_id, name="A Second Author"))
    connection.execute(
        insert(WorkContributor.__table__).values(work_id=ids["guards"], author_id=author_id, role="Author")
    )


@pytest.mark.parametrize(
    ("change", "gone", "added"),
    [
        (_a_book_was_added_in_the_series, "create_series", "link"),
        (_the_same_link_was_written, "create_series", None),
        (_a_label_row_appeared, "create_series", "adopt_series"),
        (_a_work_was_retitled, "link", None),
        (_a_work_was_deleted, "link", None),
        (_a_credit_was_added, "link", None),
    ],
    ids=[
        "the_series_row_now_exists",
        "the_link_was_written",
        "a_creation_became_an_adoption",
        "a_work_retitled",
        "a_work_deleted",
        "an_author_credit_added",
    ],
)
def test_apply_refuses_any_drift_naming_it_and_changes_nothing(manager, tmp_path, sources, capsys, change, gone, added):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    with manager.engine.begin() as connection:
        change(connection, ids)
    drifted = _snapshot(manager)
    capsys.readouterr()

    assert _apply(report_path) == 1

    out = capsys.readouterr().out
    assert "the database has drifted from the report" in out
    assert f"in the report, no longer planned: ['{gone}'" in out
    if added:
        assert f"now planned, not in the report: ['{added}'" in out
    assert _snapshot(manager) == drifted


def test_a_series_renamed_after_the_review_refuses_the_apply(manager, tmp_path, sources, capsys):
    """The series row a reviewed link points at is part of the link's token."""
    ids = _seed(manager)
    with manager.engine.begin() as connection:
        discworld = _insert_series(connection, "Discworld", "discworld", 1018)
    report_path, report = _dry_run(tmp_path)
    token = ["link", str(ids["guards"]), str(discworld), "1018|discworld|Discworld", "8|-|8|single|hardcover|-"]
    assert token in report["operations"]
    with manager.engine.begin() as connection:
        connection.execute(text("UPDATE series SET name = 'The Discworld Novels' WHERE id = :s"), {"s": discworld})
    drifted = _snapshot(manager)
    capsys.readouterr()

    assert _apply(report_path) == 1

    out = capsys.readouterr().out
    assert f"in the report, no longer planned: {token}" in out
    assert "1018|discworld|The Discworld Novels" in out
    assert _snapshot(manager) == drifted


def test_the_apply_makes_no_request_to_any_source(manager, tmp_path, sources, monkeypatch):
    """The apply writes what the reviewed report says. It is given scouts that raise when
    built and request seams that raise when used."""
    _seed(manager)
    report_path, _report = _dry_run(tmp_path)

    def no_scout():
        raise AssertionError("the apply built a scout")

    def no_request(self, *args, **kwargs):
        raise AssertionError("the apply sent a request")

    monkeypatch.setattr(sb, "_hardcover_scout", no_scout)
    monkeypatch.setattr(sb, "_open_library_scout", no_scout)
    monkeypatch.setattr(APIScout, "_make_request", no_request)
    monkeypatch.setattr(APIScout, "_send", no_request)

    assert _apply(report_path) == 0
    assert _links(manager) == EXPECTED_LINKS


def test_a_failure_in_the_middle_of_the_apply_leaves_nothing_written(manager, tmp_path, sources, monkeypatch):
    """The apply is one transaction. Here it dies after the series rows went in and before
    the links: none of those rows may be left, and the same report still applies afterwards."""
    _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    before = _snapshot(manager)
    inserted: list[int] = []
    real_series, real_links = service.create_series_bulk_statement, service.add_links_bulk_statement

    def series_statement(creations):
        inserted.append(len(creations))
        return real_series(creations)

    def dies(links):
        raise RuntimeError("the connection dropped")

    monkeypatch.setattr(service, "create_series_bulk_statement", series_statement)
    monkeypatch.setattr(service, "add_links_bulk_statement", dies)

    with pytest.raises(RuntimeError, match="the connection dropped"):
        _apply(report_path)

    assert inserted == [4]  # the four series rows were sent to the database first
    assert _snapshot(manager) == before

    monkeypatch.setattr(service, "add_links_bulk_statement", real_links)
    assert _apply(report_path) == 0
    assert _links(manager) == EXPECTED_LINKS


def test_apply_needs_the_approved_reports_exact_bytes(manager, tmp_path, sources):
    _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    before = _snapshot(manager)

    assert sb.main(["--apply", "--report", str(report_path)]) == 1  # no pin
    assert sb.main(["--apply", "--report", str(report_path), "--expect-report-sha256", "0" * 64]) == 1

    edited = json.loads(report_path.read_text(encoding="utf-8"))
    edited["inputs"]["answers"][0]["hardcover"]["detail"] = "edited"
    edited_path = tmp_path / "edited.json"
    edited_path.write_text(json.dumps(edited), encoding="utf-8")
    assert _apply(edited_path) == 1

    assert _snapshot(manager) == before


def test_a_second_dry_run_never_overwrites_a_report(manager, tmp_path, sources, capsys):
    _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    reviewed = report_path.read_bytes()

    _dry_run(tmp_path, expect=1)

    assert "already exists" in capsys.readouterr().out
    assert report_path.read_bytes() == reviewed


def test_a_hardcover_outage_writes_no_report_and_a_failed_work_is_never_linked_from_its_label(
    manager, tmp_path, sources, capsys
):
    hardcover, _second = sources
    ids = _seed(manager)
    before = _snapshot(manager)
    down = SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")
    working = dict(hardcover.answers)
    hardcover.answers = dict.fromkeys(working, down)

    report_path, report = _dry_run(tmp_path, expect=1)

    out = capsys.readouterr().out
    assert "the dry run stopped: Hardcover failed for 3 works in a row" in out
    assert "No report was written." in out
    assert report is None
    assert len(hardcover.asked) == 3

    # One work still fails. Told to plan without it, nothing is planned for that work: not its
    # label either, though the label alone would have linked it.
    hardcover.answers = {**working, "Unsouled (Cradle, #1)": down}
    hardcover.asked.clear()
    report_path, report = _dry_run(tmp_path, "partial.json", expect=1)
    assert "Hardcover failed for 1 of 8 works; no report was written." in capsys.readouterr().out
    assert len(hardcover.asked) == ASKABLE  # the three that failed before were asked about again

    hardcover.asked.clear()
    report_path, report = _dry_run(tmp_path, "partial.json", "--allow-failed", "1")
    assert [title for title, _a, _f in hardcover.asked] == ["Unsouled (Cradle, #1)"]  # only the failed one
    assert [e["work_id"] for e in report["report_only"]["hardcover_failed"]] == [str(ids["unsouled"])]
    assert all(str(ids["unsouled"]) not in token for token in report["operations"])
    assert _snapshot(manager) == before

    assert _apply(report_path) == 0
    assert _links(manager) == {link for link in EXPECTED_LINKS if link[0] != "Unsouled (Cradle, #1)"}

    # Hardcover is back: the next dry run asks about that one work and links it to the row
    # the first apply created.
    hardcover.answers = working
    hardcover.asked.clear()
    report_path, report = _dry_run(tmp_path, "rest.json")
    assert [title for title, _a, _f in hardcover.asked] == ["Unsouled (Cradle, #1)"]
    assert [token[0] for token in report["operations"]] == ["link"]
    assert _apply(report_path) == 0
    assert _links(manager) == EXPECTED_LINKS


def test_a_later_answer_upgrades_a_label_link_and_adopts_its_row(manager, tmp_path, sources):
    """A work linked from its label while Hardcover did not know it; Hardcover knows it now.
    The id-less row takes Hardcover's id and name and the label link becomes Hardcover's."""
    hardcover, _second = sources
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    assert _apply(report_path) == 0
    before = _snapshot(manager)
    (serial_link,) = [row for row in before["work_series"] if row[0] == ids["serial"]]

    hardcover.answers["A Web Serial (Tide Tales, #2)"] = (801, [_raw(8001, "The Tide Tales", 2, 5)])
    report_path, report = _dry_run(tmp_path, "later.json", "--checkpoint", str(tmp_path / "later.jsonl"))

    assert [token[0] for token in report["operations"]] == ["adopt_series", "upgrade_link"]
    assert _apply(report_path) == 0
    after = _snapshot(manager)
    assert after["series"] - before["series"] == {
        (serial_link[1], "The Tide Tales", "tide tales", (), 8001, 5, True, None)
    }
    assert after["work_series"] - before["work_series"] == {
        (ids["serial"], serial_link[1], Decimal(2), None, "2", False, "hardcover", None)
    }
    assert len(after["work_series"]) == len(before["work_series"])
    assert len(after["series"]) == len(before["series"])


# --- with the works merge -------------------------------------------------------------------------------

_ISBN = "9781039452275"


@pytest.fixture
def merge_reports(db_url, monkeypatch, tmp_path):
    """clean_catalog.main pointed at the test database, writing its reports under tmp_path
    (test_works_merge_series_db.py's fixture: the test database is on localhost, which the
    apply refuses as not prod; that one check is replaced)."""
    monkeypatch.setattr(clean_catalog, "resolve_database_url", lambda: db_url)
    monkeypatch.setattr(clean_catalog, "is_prod_url", lambda url: True)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "data" / "reports"


def _seed_two_copies(manager) -> dict[str, UUID]:
    """Two copies of one made-up book that share an ISBN in two formats: an applyable
    works_same_isbn cluster; the enriched copy survives."""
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
        return {"survivor": survivor.id, "loser": loser.id}


def _merge_dry_run(reports: Path, capsys) -> tuple[str, str]:
    """Run `--merge-works`; returns the report path as printed for the apply, and its text."""
    before = set(reports.glob("works-merge-*.txt")) if reports.exists() else set()
    assert clean_catalog.main(["--merge-works"]) == 0
    out = capsys.readouterr().out
    (report,) = set(reports.glob("works-merge-*.txt")) - before
    (apply_line,) = [line for line in out.splitlines() if line.startswith("apply with: ")]
    return apply_line.removeprefix("apply with: --merge-works-apply --yes --report "), report.read_text(
        encoding="utf-8"
    )


def _summary(plan: str, name: str) -> int:
    lines = plan.splitlines()
    for line in lines[lines.index("summary:") + 1 :]:
        parts = line.split()
        if len(parts) == 2 and parts[0] == name:
            return int(parts[1])
    raise AssertionError(f"no {name} in the summary")


def test_links_this_tool_wrote_are_carried_by_a_works_merge(manager, tmp_path, sources, merge_reports, capsys):
    """Both copies resolve to one Hardcover book, so both get the same link; the report lists
    them as one book twice, and the merge then keeps one link."""
    hardcover, _second = sources
    ids = _seed_two_copies(manager)
    hardcover.answers = {"The Salt Clock": (9100, [_raw(9001, "Lanternfall", 8, 12)])}

    report_path, report = _dry_run(tmp_path)

    assert [sorted(w["work_id"] for w in entry["works"]) for entry in report["report_only"]["same_hardcover_book"]] == [
        sorted(str(ids[key]) for key in ("survivor", "loser"))
    ]
    assert [(e["series"], e["position"]) for e in report["report_only"]["same_position_candidates"]] == [
        ("Lanternfall", "8")
    ]
    assert _apply(report_path) == 0
    assert len(_snapshot(manager)["work_series"]) == 2
    capsys.readouterr()

    printed_path, plan = _merge_dry_run(merge_reports, capsys)
    assert _summary(plan, "works_same_isbn") == 1
    assert _summary(plan, "works_conflict_blocked") == 0
    assert any("drop;" in line and "keeps its own" in line for line in plan.splitlines())
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0

    after = _snapshot(manager)
    assert after["works"] == {(ids["survivor"], "The Salt Clock")}
    assert {row[0] for row in after["work_series"]} == {ids["survivor"]}
    assert _links(manager) == {_hardcover_link("The Salt Clock", "Lanternfall", 8)}


def test_a_wrong_link_that_blocks_a_merge_is_corrected_through_the_report_and_the_merge_goes_through(
    manager, tmp_path, sources, merge_reports, capsys
):
    """The loser already holds a link at #9 (stored before, and wrong); the backfill links
    the survivor at #8 and only REPORTS the loser's difference. The works merge then refuses
    the pair: two volumes are two books. The operator corrects the one link through this
    tool's own dry run and apply, and the merge goes through with the operator's link kept."""
    hardcover, _second = sources
    ids = _seed_two_copies(manager)
    hardcover.answers = {"The Salt Clock": (9100, [_raw(9001, "Lanternfall", 8, 12)])}
    with manager.engine.begin() as connection:
        lanternfall = _insert_series(connection, "Lanternfall", "lanternfall", 9001)
        _insert_link(connection, ids["loser"], lanternfall, 9)

    report_path, report = _dry_run(tmp_path)
    assert [
        (e["work_id"], e["stored"]["position"], e["sources_say"]["position"])
        for e in report["report_only"]["stored_link_differs"]
    ] == [(str(ids["loser"]), "9", "8")]
    assert report["operations"] == [
        ["link", str(ids["survivor"]), str(lanternfall), "9001|lanternfall|Lanternfall", "8|-|8|single|hardcover|-"]
    ]
    assert _apply(report_path) == 0
    capsys.readouterr()

    # The merge is blocked, whatever the operator promotes.
    _path, plan = _merge_dry_run(merge_reports, capsys)
    assert _summary(plan, "works_conflict_blocked") == 1
    assert _summary(plan, "works_same_isbn") == 0

    # The correction: reviewed like any other change.
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(
        f"# The Salt Clock is book 8 (the publisher's own list)\nset {ids['loser']} {lanternfall} 8\n", encoding="utf-8"
    )
    before = _snapshot(manager)
    correction_path, correction = _dry_run(
        tmp_path, "correction.json", "--corrections", str(corrections), "--corrections-only"
    )
    assert _snapshot(manager) == before
    assert hardcover.asked == [("The Salt Clock", "Mara Ellison", "ebook")] * 2  # the backfill's own; none since
    assert correction["operations"] == [
        [
            "correct_link",
            str(ids["loser"]),
            str(lanternfall),
            "9001|lanternfall|Lanternfall",
            "9|-|9|single|hardcover|-",
            "8|-|8|single|operator|-",
            "The Salt Clock|Mara Ellison",
        ]
    ]
    assert correction["corrections"][0]["before"]["position"] == "9"
    assert _apply(correction_path) == 0
    after = _snapshot(manager)
    assert after["work_series"] - before["work_series"] == {
        (ids["loser"], lanternfall, Decimal(8), None, "8", False, "operator", None)
    }
    assert len(after["work_series"]) == len(before["work_series"]) == 2
    assert {t: after[t] for t in after if t != "work_series"} == {t: before[t] for t in before if t != "work_series"}
    # The same report again: the link is no longer what was reviewed.
    assert _apply(correction_path) == 1
    capsys.readouterr()

    # Now the merge goes through, and the operator's link is the one that stays.
    printed_path, plan = _merge_dry_run(merge_reports, capsys)
    assert _summary(plan, "works_conflict_blocked") == 0
    assert _summary(plan, "works_same_isbn") == 1
    assert clean_catalog.main(["--merge-works-apply", "--yes", "--report", printed_path]) == 0
    merged = _snapshot(manager)
    assert merged["works"] == {(ids["survivor"], "The Salt Clock")}
    assert merged["work_series"] == {(ids["survivor"], lanternfall, Decimal(8), None, "8", False, "operator", None)}

    # A later backfill, given the same corrections file, leaves the operator's link alone.
    report_path, report = _dry_run(tmp_path, "later.json", "--corrections", str(corrections), expect=1)
    assert report is None  # the corrected work is gone: the file names a work that no longer exists
    assert "no such work" in capsys.readouterr().out
    report_path, report = _dry_run(tmp_path, "later.json")
    assert report["operations"] == []
    assert _snapshot(manager) == merged


def test_a_link_changed_after_a_correction_was_reviewed_refuses_the_apply(manager, tmp_path, sources, capsys):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    assert _apply(report_path) == 0
    (cradle,) = [row[0] for row in _snapshot(manager)["series"] if row[1] == CRADLE]
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(f"set {ids['soulsmith']} {cradle} 3\nremove {ids['guards']} {cradle}\n", encoding="utf-8")
    # Guards! Guards! has no link to Cradle: the removal plans nothing and is listed as in force.
    correction_path, correction = _dry_run(tmp_path, "c.json", "--corrections", str(corrections), "--corrections-only")
    assert [entry["operation"] for entry in correction["corrections"]] == ["correct_link", "removal_in_force"]
    assert len(correction["operations"]) == 1

    with manager.engine.begin() as connection:
        connection.execute(
            text("UPDATE work_series SET position = 5, position_text = '5' WHERE work_id = :w"), {"w": ids["soulsmith"]}
        )
    drifted = _snapshot(manager)
    capsys.readouterr()

    assert _apply(correction_path) == 1

    out = capsys.readouterr().out
    assert "in the report, no longer planned: ['correct_link'" in out
    assert "5|-|5|single|hardcover|-" in out  # the link as it is now
    assert _snapshot(manager) == drifted


def test_a_work_retitled_after_a_correction_was_reviewed_refuses_the_apply(manager, tmp_path, sources, capsys):
    """A corrections-only report records no answer, so the correction's own token carries the
    work as the owner read about it (PR #319 review)."""
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    assert _apply(report_path) == 0
    (cradle,) = [row[0] for row in _snapshot(manager)["series"] if row[1] == CRADLE]
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(f"set {ids['soulsmith']} {cradle} 3\n", encoding="utf-8")
    correction_path, correction = _dry_run(tmp_path, "c.json", "--corrections", str(corrections), "--corrections-only")
    assert correction["corrections"][0]["title"] == "Soulsmith"
    assert correction["corrections"][0]["authors"] == ["Will Wight"]
    assert correction["operations"][0][-1] == "Soulsmith|Will Wight"

    with manager.engine.begin() as connection:
        connection.execute(text("UPDATE works SET title = 'Ghostwater' WHERE id = :w"), {"w": ids["soulsmith"]})
    drifted = _snapshot(manager)
    capsys.readouterr()

    assert _apply(correction_path) == 1

    out = capsys.readouterr().out
    assert "in the report, no longer planned: ['correct_link'" in out
    assert "now planned, not in the report: ['correct_link'" in out
    assert "Ghostwater|Will Wight" in out
    assert _snapshot(manager) == drifted


def test_a_removed_link_is_deleted_and_stays_away_while_the_file_names_it(manager, tmp_path, sources):
    ids = _seed(manager)
    report_path, _report = _dry_run(tmp_path)
    assert _apply(report_path) == 0
    snapshot = _snapshot(manager)
    (city_watch,) = [row[0] for row in snapshot["series"] if row[1] == CITY_WATCH]
    corrections = tmp_path / "corrections.txt"
    corrections.write_text(f"remove {ids['guards']} {city_watch}\n", encoding="utf-8")

    path, report = _dry_run(tmp_path, "remove.json", "--corrections", str(corrections), "--corrections-only")
    assert [token[0] for token in report["operations"]] == ["remove_link"]
    assert _apply(path) == 0
    after = _snapshot(manager)
    assert snapshot["work_series"] - after["work_series"] == {
        (ids["guards"], city_watch, Decimal(1), None, "1", False, "hardcover", None)
    }
    assert after["work_series"] <= snapshot["work_series"]
    assert after["series"] == snapshot["series"]  # the series row stays

    # The next backfill with the file does not write it again; without the file it would.
    _path, with_file = _dry_run(tmp_path, "with.json", "--corrections", str(corrections))
    assert with_file["operations"] == []
    assert [e["series"] for e in with_file["report_only"]["suppressed_by_correction"]] == [CITY_WATCH]
    _path, without_file = _dry_run(tmp_path, "without.json")
    assert [token[:3] for token in without_file["operations"]] == [["link", str(ids["guards"]), str(city_watch)]]
