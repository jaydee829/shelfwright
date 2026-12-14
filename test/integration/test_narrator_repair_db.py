"""GH #193 / #236 narrator repair, driven the way the operator runs it: a dry run through the CLI
writes the report, the owner approves the listed disagreement in a file, a second dry run carries
the approval, and `--apply --report <that file> --require-report-sha256 <sha>` consumes it.

Hardcover is replaced by a fake that answers each title as the live service would (the scout's
own edition choice is unit-tested); everything else is the real tool against Postgres.

Seeded catalog (well-known audiobooks; narrator names as published):

* name variants: "Kobna Holdbrook-Smith" on two audiobooks and "Kobna Holdbrook Smith" on a
  third (with style tags), so the hyphenated row survives and takes the tags; "Jane
  Holdbrook-Smith" shares the last name and is left alone;
* backfill: Whispers Under Ground has no length (filled); Foxglove Summer has a length
  (kept, though Hardcover says otherwise); Assassin's Apprentice has no narrator (filled with a
  new row); Good Omens holds a model's guess, "Joe Eyre", where Hardcover credits Martin Jarvis
  (a replace, applied only once approved; Joe Eyre is then on nothing and retired);
* untouched: an audio drama Hardcover has no record of, and Good Omens' paperback.

Every test compares narrators, edition_narrators, editions, narrator style tags and scout
records before and after, so a row changed that the report did not name fails."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text

from agentic_librarian.db.models import Author, Edition, Narrator, Work, WorkContributor, edition_narrators
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import narrator_repair as nr
from agentic_librarian.etl import report_store
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity

pytestmark = pytest.mark.db_integration

VOICE = {"pacing": ["Measured"], "accent_dialect": ["Multiple Accents"]}

NARRATORS = {
    "kobna": "Kobna Holdbrook-Smith",
    "kobna_plain": "Kobna Holdbrook Smith",
    "jane": "Jane Holdbrook-Smith",
    "guess": "Joe Eyre",
}
# key: (title, author, format, isbn, audio_minutes, narrator keys)
EDITIONS = {
    "whispers": ("Whispers Under Ground", "Ben Aaronovitch", "audiobook", None, None, ["kobna_plain"]),
    "foxglove": ("Foxglove Summer", "Ben Aaronovitch", "audiobook", None, 600, ["kobna"]),
    "moon": ("Moon Over Soho", "Ben Aaronovitch", "audiobook", None, 650, ["kobna", "jane"]),
    "apprentice": ("Assassin's Apprentice", "Robin Hobb", "audiobook", None, None, []),
    "omens": ("Good Omens", "Neil Gaiman", "audiobook", "9781481525497", 752, ["guess"]),
    "omens_print": ("Good Omens", "Neil Gaiman", "paperback", "9780060853983", None, []),
    "drama": ("An Invented Audio Drama", "Andy Weir", "audiobook", None, None, ["jane"]),
}
# Hardcover's answer per title: (narrators, minutes), or None for no record.
HARDCOVER = {
    "Whispers Under Ground": (["Kobna Holdbrook-Smith"], 612),
    "Foxglove Summer": (["Kobna Holdbrook-Smith"], 700),
    "Moon Over Soho": (["Kobna Holdbrook-Smith"], 650),
    "Assassin's Apprentice": (["Paul Boehmer"], 1039),
    "Good Omens": (["Martin Jarvis"], 752),
    "An Invented Audio Drama": None,
}


class FakeHardcover:
    """Answers like HardcoverScout.search: two requests a title, a record the guard accepts."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str, str, str | None]] = []

    def _make_request(self, method, url, **kwargs):
        return {}

    def search(self, title, author, *, format, isbn=None):
        self._make_request("POST", "search")
        self._make_request("POST", "book")
        self.asked.append((title, author, format, isbn))
        answer = HARDCOVER.get(title)
        if answer is None:
            return {}
        names, minutes = answer
        return {
            "title": title,
            "contributors": [{"name": author, "role": "Author"}],
            "narrator_names": names,
            "audio_minutes": minutes,
            "isbn_13": isbn,
        }


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    monkeypatch.setenv("DATABASE_URL", db_url)


@pytest.fixture
def hardcover(monkeypatch) -> FakeHardcover:
    fake = FakeHardcover()
    monkeypatch.setattr(nr, "_hardcover_scout", lambda: fake)
    monkeypatch.setattr(nr, "DEFAULT_REQUEST_INTERVAL", 0.0)
    return fake


def _tag(session, narrator_id: UUID, tags: dict[str, list[str]]) -> None:
    evidence = ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3,
        verified=True,
        shortfall=None,
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1},
    )
    service.store_scout(session, Entity.NARRATOR, narrator_id, merge.combine(tags, {}, None, Entity.NARRATOR), evidence)


def _seed(manager) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        for key, name in NARRATORS.items():
            row = Narrator(name=name)
            session.add(row)
            session.flush()
            ids[key] = row.id
        authors: dict[str, UUID] = {}
        works: dict[str, UUID] = {}
        for key, (title, author, fmt, isbn, minutes, narrators) in EDITIONS.items():
            if author not in authors:
                row = Author(name=author)
                session.add(row)
                session.flush()
                authors[author] = row.id
            if title not in works:
                work = Work(title=title)
                session.add(work)
                session.flush()
                works[title] = work.id
                session.add(WorkContributor(work_id=work.id, author_id=authors[author], role="Author"))
            edition = Edition(work_id=works[title], format=fmt, isbn_13=isbn, audio_minutes=minutes)
            session.add(edition)
            session.flush()
            ids[f"edition:{key}"] = edition.id
            for narrator in narrators:
                session.execute(edition_narrators.insert().values(edition_id=edition.id, narrator_id=ids[narrator]))
        session.flush()
    with manager.get_session() as session:
        _tag(session, ids["kobna_plain"], VOICE)
    return ids


def _snapshot(engine) -> dict[str, set]:
    with engine.connect() as connection:

        def rows(sql: str) -> set:
            return {tuple(row) for row in connection.execute(text(sql))}

        return {
            "narrators": rows("SELECT id, name FROM narrators"),
            "links": rows("SELECT edition_id, narrator_id FROM edition_narrators"),
            "editions": rows("SELECT id, work_id, format, isbn_13, page_count, audio_minutes FROM editions"),
            "tags": rows("SELECT narrator_id, vocabulary_id FROM narrator_style_tags"),
            "records": rows(
                "SELECT narrator_id, outcome, attempts FROM style_scout_records WHERE narrator_id IS NOT NULL"
            ),
            "works": rows("SELECT id, title FROM works"),
        }


def _credited(engine) -> dict[str, set[str]]:
    """Edition key (title/format) -> narrator names."""
    with engine.connect() as connection:
        out: dict[str, set[str]] = {}
        for title, fmt, name in connection.execute(
            text(
                "SELECT w.title, e.format, n.name FROM edition_narrators en "
                "JOIN editions e ON e.id = en.edition_id JOIN works w ON w.id = e.work_id "
                "JOIN narrators n ON n.id = en.narrator_id"
            )
        ):
            out.setdefault(f"{title}/{fmt}", set()).add(name)
        return out


def _dry_run(report: Path, *extra: str) -> dict:
    assert nr.main(["--report", str(report), *extra]) == 0
    return json.loads(report.read_text(encoding="utf-8"))


def _sha(path: Path) -> str:
    return report_store.sha256(path.read_bytes())


def _approved_plan(tmp_path: Path, ids: dict[str, UUID]) -> tuple[Path, dict]:
    """The owner's path: review the first report, approve the listed replace, plan again."""
    first = _dry_run(tmp_path / "audit.json")
    [listed] = first["report_only"]["disagreements_not_approved"]
    assert listed["edition_id"] == str(ids["edition:omens"])
    approve = tmp_path / "approve.txt"
    approve.write_text(f"# checked against the publisher's page\n{listed['approve_line']}\n", encoding="utf-8")
    report = tmp_path / "plan.json"
    return report, _dry_run(report, "--approve", str(approve))


def test_dry_run_then_apply_merges_and_backfills_and_nothing_else(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    before = _snapshot(engine)

    report_path, report = _approved_plan(tmp_path, ids)
    assert _snapshot(engine) == before, "a dry run must change nothing"

    # Hardcover was asked about every audiobook edition, never the paperback, with the ISBN held.
    asked = sorted(hardcover.asked)
    assert ("Good Omens", "Neil Gaiman", "audiobook", "9781481525497") in asked
    assert len(asked) == 2 * 6  # two dry runs, six audiobook editions
    assert report["summary"]["hardcover_requests"] == 12  # this run: two requests per title

    # --- the report says what will happen ---
    summary = report["summary"]
    assert {k: summary[k] for k in ("merge_groups", "narrators_merged", "narrators_created", "narrators_retired")} == {
        "merge_groups": 1,
        "narrators_merged": 1,
        "narrators_created": 2,
        "narrators_retired": 1,
    }
    assert summary["editions_filled"] == 1
    assert summary["editions_changed_with_approval"] == 1
    assert summary["audio_minutes_filled"] == 2
    assert summary["hardcover_answers"] == {"found": 5, "no_record": 1, "refused": 0, "failed": 0}
    [group] = report["merges"]
    assert group["survivor"]["name"] == "Kobna Holdbrook-Smith"
    assert [(m["name"], m["basis"]) for m in group["merged"]] == [("Kobna Holdbrook Smith", "person_key")]
    assert report["inputs"]["approve"] == [[str(ids["edition:omens"]), "replace"]]
    assert report["style_archive"] == {"scouted_style_tags": [], "scout_records": []}  # a move deletes nothing

    # --- apply ---
    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", _sha(report_path)]) == 0
    after = _snapshot(engine)

    names = {name for _id, name in after["narrators"]}
    assert names == {"Kobna Holdbrook-Smith", "Jane Holdbrook-Smith", "Paul Boehmer", "Martin Jarvis"}
    survivors = {row for row in before["narrators"] if row[0] in (ids["kobna"], ids["jane"])}
    assert survivors <= after["narrators"], "kept rows keep their id and name"
    assert _credited(engine) == {
        "Whispers Under Ground/audiobook": {"Kobna Holdbrook-Smith"},
        "Foxglove Summer/audiobook": {"Kobna Holdbrook-Smith"},
        "Moon Over Soho/audiobook": {"Kobna Holdbrook-Smith", "Jane Holdbrook-Smith"},
        "Assassin's Apprentice/audiobook": {"Paul Boehmer"},
        "Good Omens/audiobook": {"Martin Jarvis"},
        "An Invented Audio Drama/audiobook": {"Jane Holdbrook-Smith"},
    }
    # Lengths: filled where unknown only; ISBNs, formats and pages never touched.
    minutes = {row[0]: row[5] for row in after["editions"]}
    expected_minutes = {ids[f"edition:{k}"]: EDITIONS[k][4] for k in EDITIONS}
    expected_minutes[ids["edition:whispers"]] = 612
    expected_minutes[ids["edition:apprentice"]] = 1039
    assert minutes == expected_minutes
    assert {row[:5] for row in after["editions"]} == {row[:5] for row in before["editions"]}
    # The merged row's tags and scout record now belong to the survivor.
    assert after["tags"] == {(ids["kobna"], vocabulary) for _n, vocabulary in before["tags"]}
    assert after["records"] == {(ids["kobna"], outcome, attempts) for _n, outcome, attempts in before["records"]}
    assert after["works"] == before["works"]

    # Applying the same report again refuses: its plan no longer exists.
    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", _sha(report_path)]) == 1
    assert _snapshot(engine) == after


@pytest.mark.parametrize(
    "change",
    [
        # Live enrichment credits a narrator on the edition the report fills: fill -> add.
        "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:apprentice, :jane)",
        # The survivor gains the merged row's edition: the planned repoint becomes a drop.
        "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:whispers, :kobna)",
        # A length is stored before the apply: the fill is no longer planned.
        "UPDATE editions SET audio_minutes = 610 WHERE id = :whispers",
        # The guessed narrator gains another edition: it is no longer retired.
        "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:drama, :guess)",
    ],
    ids=["fill_became_add", "repoint_became_drop", "length_stored", "orphan_relinked"],
)
def test_apply_refuses_any_drift_and_changes_nothing(manager, tmp_path, hardcover, change):
    engine = manager.engine
    ids = _seed(manager)
    report_path, _report = _approved_plan(tmp_path, ids)
    values = {
        "apprentice": ids["edition:apprentice"],
        "whispers": ids["edition:whispers"],
        "drama": ids["edition:drama"],
        "jane": ids["jane"],
        "kobna": ids["kobna"],
        "guess": ids["guess"],
    }
    with engine.begin() as connection:
        connection.execute(text(change), {name: value for name, value in values.items() if f":{name}" in change})
    drifted = _snapshot(engine)

    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", _sha(report_path)]) == 1

    assert _snapshot(engine) == drifted


def test_a_scout_stored_on_the_survivor_after_the_dry_run_is_drift(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    report_path, _report = _approved_plan(tmp_path, ids)
    with manager.get_session() as session:
        _tag(session, ids["kobna"], {"pacing": ["Brisk"]})
    drifted = _snapshot(engine)

    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", _sha(report_path)]) == 1
    assert _snapshot(engine) == drifted


def test_apply_needs_the_approved_reports_exact_bytes(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    report_path, _report = _approved_plan(tmp_path, ids)
    before = _snapshot(engine)

    assert nr.main(["--apply", "--report", str(report_path)]) == 1  # no pin
    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", "0" * 64]) == 1

    edited = json.loads(report_path.read_text(encoding="utf-8"))
    edited["inputs"]["approve"] = []
    edited_path = tmp_path / "edited.json"
    edited_path.write_text(json.dumps(edited), encoding="utf-8")
    assert nr.main(["--apply", "--report", str(edited_path), "--require-report-sha256", _sha(edited_path)]) == 1

    assert _snapshot(engine) == before


def test_an_unapproved_replace_is_never_applied(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    report_path = tmp_path / "audit.json"
    _dry_run(report_path)

    assert nr.main(["--apply", "--report", str(report_path), "--require-report-sha256", _sha(report_path)]) == 0

    credited = _credited(engine)
    assert credited["Good Omens/audiobook"] == {"Joe Eyre"}
    assert credited["Assassin's Apprentice/audiobook"] == {"Paul Boehmer"}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM narrators WHERE name = 'Martin Jarvis'")).scalar() == 0
        assert (
            connection.execute(text("SELECT count(*) FROM narrators WHERE id = :g"), {"g": ids["guess"]}).scalar() == 1
        )
