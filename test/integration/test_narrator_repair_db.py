"""GH #193 / #236 narrator repair, driven the way the operator runs it: a dry run through the CLI
writes the report, the owner approves the listed disagreement (its approve_line, digest
included) in a file, a second dry run carries the approval, and `--apply --report <that file>
--require-report-sha256 <sha>` consumes it.

Hardcover is replaced by a fake that answers each title as the live scout would, provenance
included (the scout's own edition choice is unit-tested); everything else is the real tool
against Postgres.

Seeded catalog (well-known audiobooks; narrator names as published):

* same words, other punctuation: "Kobna Holdbrook-Smith" on two audiobooks and "Kobna
  Holdbrook Smith" on a third (with style tags): the hyphenated row survives and takes the
  tags. "STEVEN  PACEY" (all caps, two spaces) on two Abercrombie audiobooks and "Steven
  Pacey" on a third, both with tags. Every seeded state must be one prod can hold: a pair that
  differs only by case cannot exist (`uq_narrators_name_lower`), but this one can, and it is
  what makes the planner rename. The all-caps row survives, takes the well-formed name and
  keeps its own tags;
  the merged row's tags and record are deleted and copied into the report's archive.
* a tied spelling pair on one audiobook: "Stephen Briggs" / "Stephan Briggs" on Mort, merged
  only with the operator's `--survivor`;
* "Jane Holdbrook-Smith" shares the last name and is left alone;
* backfill: Whispers Under Ground has no length (filled); Foxglove Summer has one (kept, though
  Hardcover says otherwise); Assassin's Apprentice has no narrator (filled with a new row); Good
  Omens holds a model's guess, "Joe Eyre", where Hardcover credits Martin Jarvis (a replace,
  applied only once approved; Joe Eyre is then on nothing and retired);
* untouched: an audio drama Hardcover has no record of, and Good Omens' paperback.

Every test compares narrators, edition_narrators, editions, narrator style tags (with
provenance and scouted_at) and scout records (with their ids) before and after, so a row
changed that the report did not name fails. Each drift test asserts the refusal names the
operation that changed, so it fails if the apply stops comparing the plans."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text

from agentic_librarian.db.legacy_styles import LegacyStyleRowsError
from agentic_librarian.db.models import Author, Edition, Narrator, Work, WorkContributor, edition_narrators
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import narrator_repair as nr
from agentic_librarian.etl import report_store
from agentic_librarian.scouts.metadata_scout import SELECTED_EDITION
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity
from test.integration.legacy_style_tables import live_legacy_style_tables

pytestmark = pytest.mark.db_integration

VOICE = {"pacing": ["Measured"], "accent_dialect": ["Multiple Accents"]}
OTHER_VOICE = {"pacing": ["Brisk"]}

NARRATORS = {
    "kobna": "Kobna Holdbrook-Smith",
    "kobna_plain": "Kobna Holdbrook Smith",
    "jane": "Jane Holdbrook-Smith",
    "guess": "Joe Eyre",
    "pacey_caps": "STEVEN  PACEY",  # all caps, two spaces: lower(name) differs from "Steven Pacey"
    "pacey": "Steven Pacey",
    "briggs": "Stephen Briggs",
    "briggs_typo": "Stephan Briggs",
}
TAGGED = {"kobna_plain": VOICE, "pacey_caps": OTHER_VOICE, "pacey": VOICE}
# key: (title, author, format, isbn, audio_minutes, narrator keys)
EDITIONS = {
    "whispers": ("Whispers Under Ground", "Ben Aaronovitch", "audiobook", None, None, ["kobna_plain"]),
    "foxglove": ("Foxglove Summer", "Ben Aaronovitch", "audiobook", None, 600, ["kobna"]),
    "moon": ("Moon Over Soho", "Ben Aaronovitch", "audiobook", None, 650, ["kobna", "jane"]),
    "apprentice": ("Assassin's Apprentice", "Robin Hobb", "audiobook", None, None, []),
    "omens": ("Good Omens", "Neil Gaiman", "audiobook", "9781481525497", 752, ["guess"]),
    "omens_print": ("Good Omens", "Neil Gaiman", "paperback", "9780060853983", None, []),
    "drama": ("An Invented Audio Drama", "Andy Weir", "audiobook", None, None, ["jane"]),
    "blade": ("The Blade Itself", "Joe Abercrombie", "audiobook", None, 1300, ["pacey_caps"]),
    "hanged": ("Before They Are Hanged", "Joe Abercrombie", "audiobook", None, 1400, ["pacey_caps"]),
    "kings": ("Last Argument of Kings", "Joe Abercrombie", "audiobook", None, 1500, ["pacey"]),
    "mort": ("Mort", "Terry Pratchett", "audiobook", None, 420, ["briggs", "briggs_typo"]),
}
AUDIOBOOKS = sum(1 for e in EDITIONS.values() if e[2] == "audiobook")
# Hardcover's answer per title: (narrators, minutes), or None for no record.
HARDCOVER = {
    "Whispers Under Ground": (["Kobna Holdbrook-Smith"], 612),
    "Foxglove Summer": (["Kobna Holdbrook-Smith"], 700),
    "Moon Over Soho": (["Kobna Holdbrook-Smith"], 650),
    "Assassin's Apprentice": (["Paul Boehmer"], 1039),
    "Good Omens": (["Martin Jarvis"], 752),
    "An Invented Audio Drama": None,
    "The Blade Itself": (["Steven Pacey"], 1300),
    "Before They Are Hanged": (["Steven Pacey"], 1400),
    "Last Argument of Kings": (["Steven Pacey"], 1500),
    "Mort": (["Stephen Briggs"], 420),
}


class FakeHardcover:
    """Answers like HardcoverScout.search: two requests a title, a record the guard accepts,
    the narrators the selected edition's own (this edition when an ISBN is asked)."""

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
            "narrators_from": SELECTED_EDITION,
            "selected_edition_isbn": isbn,
            "selected_by_isbn": isbn is not None,
            "selected_is_production": False,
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


@pytest.fixture
def legacy(db_url):
    with live_legacy_style_tables(db_url) as tables:
        yield tables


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
    for key, tags in TAGGED.items():  # one store per transaction (the service's rule)
        with manager.get_session() as session:
            _tag(session, ids[key], tags)
    return ids


def _rows(connection) -> dict[str, set]:
    def rows(sql: str) -> set:
        return {tuple(row) for row in connection.execute(text(sql))}

    return {
        "narrators": rows("SELECT id, name FROM narrators"),
        "links": rows("SELECT edition_id, narrator_id FROM edition_narrators"),
        "editions": rows("SELECT id, work_id, format, isbn_13, page_count, audio_minutes FROM editions"),
        "tags": rows("SELECT narrator_id, vocabulary_id, provenance, scouted_at FROM narrator_style_tags"),
        "records": rows(
            "SELECT id, narrator_id, outcome, attempts, scouted_at FROM style_scout_records "
            "WHERE narrator_id IS NOT NULL"
        ),
        "works": rows("SELECT id, title FROM works"),
    }


def _snapshot(engine) -> dict[str, set]:
    with engine.connect() as connection:
        return _rows(connection)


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


def _apply(report: Path) -> int:
    return nr.main(["--apply", "--report", str(report), "--require-report-sha256", _sha(report)])


def _approved_plan(tmp_path: Path, ids: dict[str, UUID], *extra: str) -> tuple[Path, dict]:
    """The owner's path: review the first report, approve the listed replace, plan again."""
    survivor = ("--survivor", str(ids["briggs"]))
    first = _dry_run(tmp_path / "audit.json", *survivor, *extra)
    [listed] = first["report_only"]["disagreements_not_approved"]
    assert listed["edition_id"] == str(ids["edition:omens"])
    assert listed["approve_line"].startswith(f"{ids['edition:omens']} replace ")
    approve = tmp_path / "approve.txt"
    approve.write_text(f"# checked against the publisher's page\n{listed['approve_line']}\n", encoding="utf-8")
    report = tmp_path / "plan.json"
    return report, _dry_run(report, "--approve", str(approve), *survivor, *extra)


def test_dry_run_then_apply_merges_and_backfills_and_nothing_else(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    before = _snapshot(engine)

    report_path, report = _approved_plan(tmp_path, ids)
    assert _snapshot(engine) == before, "a dry run must change nothing"

    # Hardcover was asked about every audiobook edition, never the paperback, with the ISBN held.
    assert ("Good Omens", "Neil Gaiman", "audiobook", "9781481525497") in hardcover.asked
    assert len(hardcover.asked) == 2 * AUDIOBOOKS  # two dry runs
    assert report["summary"]["hardcover_requests"] == 2 * AUDIOBOOKS  # this run: two requests a title

    # --- the report says what will happen ---
    summary = report["summary"]
    assert {k: summary[k] for k in ("merge_groups", "narrators_merged", "narrators_created", "narrators_retired")} == {
        "merge_groups": 3,
        "narrators_merged": 3,
        "narrators_created": 2,
        "narrators_retired": 1,
    }
    assert summary["editions_filled"] == 1
    assert summary["editions_changed_with_approval"] == 1
    assert summary["audio_minutes_filled"] == 2
    assert summary["hardcover_answers"] == {
        "found": AUDIOBOOKS - 1,
        "no_record": 1,
        "refused": 0,
        "failed": 0,
        "no_author": 0,
    }
    merged = {
        (g["survivor"]["name"], m["name"], m["basis"], m["class"], g["survivor"]["chosen_by"])
        for g in report["merges"]
        for m in g["merged"]
    }
    assert merged == {
        ("Kobna Holdbrook-Smith", "Kobna Holdbrook Smith", "punctuation", "punctuation", "links"),
        ("STEVEN  PACEY", "Steven Pacey", "punctuation", "punctuation", "links"),
        ("Stephen Briggs", "Stephan Briggs", "spelling", "near_duplicate", "operator"),
    }
    assert report["inputs"]["survivors"] == [str(ids["briggs"])]
    assert [a[:2] for a in report["inputs"]["approve"]] == [[str(ids["edition:omens"]), "replace"]]
    assert [token for token in report["operations"] if token[0] == nr.RENAME_NARRATOR] == [
        [nr.RENAME_NARRATOR, str(ids["pacey_caps"]), "STEVEN  PACEY", "Steven Pacey"]
    ]
    # The style rows the apply deletes (Steven Pacey's, dropped: the survivor has its own) are
    # copied into the report in full; the moved ones (Kobna Holdbrook Smith's) are not.
    archive = report["style_archive"]
    pacey = str(ids["pacey"])
    assert {r["narrator_id"] for r in archive["scouted_style_tags"]} == {pacey}
    assert len(archive["scouted_style_tags"]) == sum(1 for row in before["tags"] if row[0] == ids["pacey"])
    assert all(
        r["provenance"] and r["scouted_at"] and r["narrator_name"] == "Steven Pacey"
        for r in archive["scouted_style_tags"]
    )
    [record] = archive["scout_records"]
    assert (record["narrator_id"], record["research_note"], record["search_queries"]) == (
        pacey,
        "An invented note.",
        ["invented query"],
    )

    # --- apply ---
    assert _apply(report_path) == 0
    after = _snapshot(engine)

    gone = {ids[k] for k in ("kobna_plain", "pacey", "briggs_typo", "guess")}
    kept = {row for row in before["narrators"] if row[0] not in gone and row[0] != ids["pacey_caps"]}
    assert after["narrators"] == kept | {(ids["pacey_caps"], "Steven Pacey")} | {
        row for row in after["narrators"] if row[1] in ("Paul Boehmer", "Martin Jarvis")
    }
    assert {name for _id, name in after["narrators"]} == {
        "Kobna Holdbrook-Smith",
        "Jane Holdbrook-Smith",
        "Steven Pacey",
        "Stephen Briggs",
        "Paul Boehmer",
        "Martin Jarvis",
    }
    assert _credited(engine) == {
        "Whispers Under Ground/audiobook": {"Kobna Holdbrook-Smith"},
        "Foxglove Summer/audiobook": {"Kobna Holdbrook-Smith"},
        "Moon Over Soho/audiobook": {"Kobna Holdbrook-Smith", "Jane Holdbrook-Smith"},
        "Assassin's Apprentice/audiobook": {"Paul Boehmer"},
        "Good Omens/audiobook": {"Martin Jarvis"},
        "An Invented Audio Drama/audiobook": {"Jane Holdbrook-Smith"},
        "The Blade Itself/audiobook": {"Steven Pacey"},
        "Before They Are Hanged/audiobook": {"Steven Pacey"},
        "Last Argument of Kings/audiobook": {"Steven Pacey"},
        "Mort/audiobook": {"Stephen Briggs"},
    }
    # Lengths: filled where unknown only; ISBNs, formats and pages never touched.
    expected_minutes = {ids[f"edition:{k}"]: EDITIONS[k][4] for k in EDITIONS}
    expected_minutes[ids["edition:whispers"]] = 612
    expected_minutes[ids["edition:apprentice"]] = 1039
    assert {row[0]: row[5] for row in after["editions"]} == expected_minutes
    assert {row[:5] for row in after["editions"]} == {row[:5] for row in before["editions"]}
    # Style rows: Kobna Holdbrook Smith's tags and record moved, unchanged but for the owner;
    # Steven Pacey's deleted; the survivors' own untouched.
    owner = {ids["kobna_plain"]: ids["kobna"]}
    assert after["tags"] == {
        (owner.get(n, n), vocabulary, provenance, scouted_at)
        for n, vocabulary, provenance, scouted_at in before["tags"]
        if n != ids["pacey"]
    }
    assert after["records"] == {
        (record_id, owner.get(n, n), outcome, attempts, scouted_at)
        for record_id, n, outcome, attempts, scouted_at in before["records"]
        if n != ids["pacey"]
    }
    assert after["works"] == before["works"]

    # Applying the same report again refuses: its plan no longer exists.
    assert _apply(report_path) == 1
    assert _snapshot(engine) == after


def _token(*parts) -> str:
    return str([str(p) for p in parts])


@pytest.mark.parametrize(
    ("change", "added", "gone"),
    [
        # Live enrichment credits a narrator on the edition the report fills: no longer a fill.
        (
            "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:apprentice, :jane)",
            [],
            [("add_narrator", "edition:apprentice", "new:paul boehmer", "fill")],
        ),
        # The survivor gains the merged row's edition: the planned repoint becomes a drop.
        (
            "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:whispers, :kobna)",
            [("drop_link", "edition:whispers", "kobna_plain", "kobna")],
            [("repoint_link", "edition:whispers", "kobna_plain", "kobna")],
        ),
        # A length is stored before the apply: the fill is no longer planned.
        (
            "UPDATE editions SET audio_minutes = 610 WHERE id = :whispers",
            [],
            [("set_audio_minutes", "edition:whispers", "612")],
        ),
        # The guessed narrator gains another edition: it is no longer retired.
        (
            "INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:drama, :guess)",
            [],
            [("retire_orphan", "guess")],
        ),
    ],
    ids=["fill_no_longer_a_fill", "repoint_became_drop", "length_stored", "orphan_relinked"],
)
def test_apply_refuses_any_drift_naming_it_and_changes_nothing(
    manager, tmp_path, hardcover, capsys, change, added, gone
):
    engine = manager.engine
    ids = _seed(manager)
    report_path, _report = _approved_plan(tmp_path, ids)
    values = {
        key: ids[name]
        for key, name in (
            ("apprentice", "edition:apprentice"),
            ("whispers", "edition:whispers"),
            ("drama", "edition:drama"),
            ("jane", "jane"),
            ("kobna", "kobna"),
            ("guess", "guess"),
        )
    }
    with engine.begin() as connection:
        connection.execute(text(change), {name: value for name, value in values.items() if f":{name}" in change})
    drifted = _snapshot(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    out = capsys.readouterr().out
    assert "the database has drifted from the report" in out

    def resolved(token):
        return _token(*(str(ids[p]) if p in ids else p for p in token))

    for token in added:
        assert f"now planned, not in the report: {resolved(token)}" in out
    for token in gone:
        assert f"in the report, no longer planned: {resolved(token)}" in out
    assert _snapshot(engine) == drifted


def test_a_scout_stored_on_the_survivor_after_the_dry_run_is_drift(manager, tmp_path, hardcover, capsys):
    engine = manager.engine
    ids = _seed(manager)
    report_path, _report = _approved_plan(tmp_path, ids)
    with manager.get_session() as session:
        _tag(session, ids["kobna"], OTHER_VOICE)
    drifted = _snapshot(engine)
    capsys.readouterr()

    assert _apply(report_path) == 1

    out = capsys.readouterr().out
    # The move became a drop: the survivor now has tags of its own.
    assert f"in the report, no longer planned: {_token('move_style_tags', ids['kobna_plain'], ids['kobna'])}" in out
    assert f"now planned, not in the report: {_token('drop_style_tags', ids['kobna_plain'], ids['kobna'])}" in out
    assert f"now planned, not in the report: ['style_rows', '{ids['kobna']}'" in out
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
    assert _apply(edited_path) == 1

    assert _snapshot(engine) == before


def test_an_unapproved_replace_and_an_undecided_spelling_pair_are_never_applied(manager, tmp_path, hardcover):
    engine = manager.engine
    _seed(manager)
    report_path = tmp_path / "audit.json"
    report = _dry_run(report_path)  # no --approve, no --survivor
    assert len(report["report_only"]["merge_needs_decision"]) == 1

    assert _apply(report_path) == 0

    credited = _credited(engine)
    assert credited["Good Omens/audiobook"] == {"Joe Eyre"}
    assert credited["Mort/audiobook"] == {"Stephen Briggs", "Stephan Briggs"}
    assert credited["Assassin's Apprentice/audiobook"] == {"Paul Boehmer"}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM narrators WHERE name = 'Martin Jarvis'")).scalar() == 0


def test_an_excluded_narrator_is_left_alone_through_the_cli(manager, tmp_path, hardcover):
    engine = manager.engine
    ids = _seed(manager)
    exclude = tmp_path / "exclude.txt"
    exclude.write_text(f"{ids['kobna_plain']}  # checked: keep apart for now\n", encoding="utf-8")
    before = _snapshot(engine)

    report_path, report = _approved_plan(tmp_path, ids, "--exclude-narrators", str(exclude))
    assert report["inputs"]["exclude_narrators"] == [str(ids["kobna_plain"])]
    assert {m["name"] for g in report["merges"] for m in g["merged"]} == {"Steven Pacey", "Stephan Briggs"}
    assert all(str(ids["kobna_plain"]) not in token for token in report["operations"])

    assert _apply(report_path) == 0

    after = _snapshot(engine)
    plain = ids["kobna_plain"]
    assert (plain, "Kobna Holdbrook Smith") in after["narrators"]
    assert {link for link in after["links"] if link[1] == plain} == {
        link for link in before["links"] if link[1] == plain
    }
    assert {row for row in after["tags"] if row[0] == plain} == {row for row in before["tags"] if row[0] == plain}
    assert {row for row in after["records"] if row[1] == plain} == {row for row in before["records"] if row[1] == plain}


@pytest.mark.parametrize(("doomed", "operation"), [("pacey", nr.MERGE_NARRATOR), ("guess", nr.RETIRE_ORPHAN)])
def test_apply_refuses_before_any_write_when_a_deleted_narrator_has_a_live_legacy_style_row(
    manager, tmp_path, hardcover, legacy, doomed, operation
):
    ids = _seed(manager)
    with manager.get_session() as session:
        legacy.add(session, "narrator_styles", ids[doomed])
    report_path, report = _approved_plan(tmp_path, ids)
    # The plan deletes the narrator anyway: the tool never reads the legacy tables.
    assert any(op[0] == operation and op[1] == str(ids[doomed]) for op in report["operations"])
    before = _snapshot(manager.engine) | legacy.rows()

    parsed = nr.parse_report(report_path.read_text(encoding="utf-8"))
    with manager.get_session() as session:
        with pytest.raises(LegacyStyleRowsError, match="narrator_styles: 1"):
            nr.apply_report(session, parsed)
        # Same transaction, before the rollback: nothing was written.
        assert _rows(session) | legacy.rows(session) == before
        session.rollback()
    assert _snapshot(manager.engine) | legacy.rows() == before


def test_a_hardcover_outage_makes_the_dry_run_refuse_loudly(manager, tmp_path, hardcover, capsys, monkeypatch):
    from agentic_librarian.scouts.errors import SourceUnavailableError

    _seed(manager)

    def down(title, author, *, format, isbn=None):
        hardcover._make_request("POST", "search")
        raise SourceUnavailableError("Hardcover did not answer (request failed, timed out or was refused)")

    monkeypatch.setattr(hardcover, "search", down)
    report = tmp_path / "audit.json"

    assert nr.main(["--report", str(report)]) == 1
    out = capsys.readouterr().out
    assert f"Hardcover failed for {AUDIOBOOKS} of {AUDIOBOOKS} editions" in out
    assert "no report was written" in out
    assert not report.exists()

    # Told to plan anyway, the report lists every failure and backfills nothing.
    assert nr.main(["--report", str(report), "--allow-failed", str(AUDIOBOOKS)]) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["summary"]["hardcover_answers"]["failed"] == AUDIOBOOKS
    assert len(written["report_only"]["hardcover_failed"]) == AUDIOBOOKS
    assert not any(token[0] in (nr.ADD_NARRATOR, nr.SET_AUDIO_MINUTES) for token in written["operations"])
