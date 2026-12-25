"""GH #203 author-credit repair, driven the way the operator runs it: a dry run through the CLI
writes the report, the operator writes a remove-links file from its review list, a second dry
run carries those removals, and `--apply --report <that file>` consumes it.

Seeded catalog (made-up titles beside well-known public author names):

* combined credits: "James Patterson & Candice Fox" beside both real authors; "James
  Patterson, David Ellis" as a work's only author; "Casualfarmer, CasualFarmer" with no row
  for its one real name (created);
* near-duplicates on one work: "Edward Robertson" / "Edward W. Robertson" (initials) and
  "Grabrielle Zevin" / "Gabrielle Zevin" (spelling);
* wrong contributors, named by the operator: three comics creators on a Zevin novel and
  Harper L. Woods on *What Lies Beyond* (Woods keeps her own book);
* left alone: an organization with "and" in its name, a "Jr." suffix, and a bystander.

Every test compares the whole of `authors`, `work_contributors`, the five style-tag tables
and the scout records before and after, so a row changed that the report did not name fails.

The retired legacy style tables (ADR-087) are neither read nor written by the tool; the last
tests build their PRE-migration shape (live, with a foreign key into `authors`) and prove an
apply that would delete an author holding a legacy row refuses before it writes."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, select, text

from agentic_librarian.db.legacy_styles import LegacyStyleRowsError
from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    EditionStyleTag,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import author_credit_repair as acr
from agentic_librarian.etl import report_store
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity
from test.gcs_fakes import FakeGcs
from test.integration.legacy_style_tables import live_legacy_style_tables

pytestmark = pytest.mark.db_integration

FAST = {"pacing": ["Brisk"], "tone": ["Dark"]}
SLOW = {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]}
_LINK_TABLES = {
    "work": (WorkStyleTag, "work_id"),
    "author_scouted": (AuthorScoutedStyleTag, "author_id"),
    "author_blend": (AuthorStyleTag, "author_id"),
    "narrator": (NarratorStyleTag, "narrator_id"),
    "edition": (EditionStyleTag, "edition_id"),
}
_RECORD_OWNERS = ("work_id", "author_id", "narrator_id", "edition_id")


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    """The tool finds its database the way an operator's shell gives it: DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", db_url)


def _tag(session, entity: Entity, entity_id: UUID, tags: dict[str, list[str]] | None) -> None:
    """Store a scout result through the service: tags, or (None) a 'not enough evidence' record."""
    evidence = ScoutEvidence(
        search_fired=True,
        search_queries=("invented query",),
        research_attempts=1,
        source_count=3 if tags else 0,
        verified=tags is not None,
        shortfall=None if tags is not None else "not verified",
        research_note="An invented note.",
        prompt_versions={"research_work": 1, "classify": 1} if tags is not None else {"research_work": 1},
    )
    merged = merge.combine(tags, {}, None, entity) if tags is not None else None
    service.store_scout(session, entity, entity_id, merged, evidence)


AUTHOR_NAMES = {
    "patterson": "James Patterson",
    "fox": "Candice Fox",
    "ellis": "David Ellis",
    "pf": "James Patterson & Candice Fox",
    "pe": "James Patterson, David Ellis",
    "farmer_combined": "Casualfarmer, CasualFarmer",
    "robertson": "Edward Robertson",
    "robertson_w": "Edward W. Robertson",
    "woods": "Harper L. Woods",
    "zevin": "Gabrielle Zevin",
    "zevin_typo": "Grabrielle Zevin",
    "azzarello": "Brian Azzarello",
    "lee": "Jim Lee",
    "williams": "Scott Williams",
    "society": "Royston and District Local History Society",
    "royston": "Royston",
    "king_jr": "Martin Luther King, Jr.",
    "coretta": "Coretta Scott King",
    "bystander": "Andy Weir",
}
WORKS = {
    "black": ("Black & Blue", [("patterson", "Author"), ("fox", "Author"), ("pf", "Author")]),
    "ledger": ("The Invented Ledger", [("pe", "Author")]),
    "rivers": ("A Map of Quiet Rivers", [("ellis", "Author"), ("patterson", "Author")]),
    "chicken": ("Beware of Chicken", [("farmer_combined", "Author")]),
    "beyond": ("What Lies Beyond", [("robertson", "Author"), ("robertson_w", "Author"), ("woods", "Author")]),
    "breakers": ("Breakers", [("robertson_w", "Author")]),
    "drama": ("An Invented Audio Drama", [("bystander", "Author"), ("robertson", "Narrator")]),
    "veil": ("What Lies Beyond the Veil", [("woods", "Author")]),
    "tomorrow": (
        "Tomorrow, and Tomorrow, and Tomorrow",
        [
            ("zevin", "Author"),
            ("zevin_typo", "Author"),
            ("azzarello", "Author"),
            ("lee", "Illustrator"),
            ("williams", "Inker"),
        ],
    ),
    "fikry": ("The Storied Life of A. J. Fikry", [("zevin", "Author")]),
    "royston": ("A History of Royston", [("society", "Author")]),
    "royston_2": ("Royston Remembered", [("royston", "Author")]),
    "speeches": ("An Invented Collection of Speeches", [("king_jr", "Author"), ("coretta", "Author")]),
    "martian": ("An Invented Martian Diary", [("bystander", "Author")]),
}


def _seed(manager) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        for key, name in AUTHOR_NAMES.items():
            row = Author(name=name)
            session.add(row)
            session.flush()
            ids[key] = row.id
        for key, (title, credits) in WORKS.items():
            work = Work(title=title)
            session.add(work)
            session.flush()
            ids[f"work:{key}"] = work.id
            for author_key, role in credits:
                session.add(WorkContributor(work_id=work.id, author_id=ids[author_key], role=role))
        session.flush()
    # One store per transaction (the service's rule).
    for entity, key, tags in [
        (Entity.WORK, "work:black", FAST),
        (Entity.WORK, "work:tomorrow", SLOW),
        (Entity.AUTHOR, "pf", FAST),
        (Entity.AUTHOR, "pe", None),
        (Entity.AUTHOR, "robertson", SLOW),
        (Entity.AUTHOR, "zevin", FAST),
        (Entity.AUTHOR, "zevin_typo", SLOW),
        (Entity.AUTHOR, "azzarello", SLOW),
        (Entity.AUTHOR, "bystander", FAST),
    ]:
        with manager.get_session() as session:
            _tag(session, entity, ids[key], tags)
    return ids


def _snapshot(engine) -> dict[str, set]:
    """Every row of every table the repair may touch."""
    with engine.connect() as connection:
        return _rows(connection)


def _rows(connection) -> dict[str, set]:
    """`_snapshot` read on a given connection or session (which sees its own transaction)."""

    def rows(sql: str) -> set:
        return {tuple(row) for row in connection.execute(text(sql))}

    names = dict(connection.execute(text("SELECT id, name FROM style_vocabulary")).all())
    out = {
        "authors": rows("SELECT id, name, bio FROM authors"),
        "work_contributors": rows("SELECT work_id, author_id, role FROM work_contributors"),
        "works": rows("SELECT * FROM works"),
    }
    for label, (model, owner) in _LINK_TABLES.items():
        table = model.__tablename__
        out[f"tags:{label}"] = {
            (owner_id, names[vocabulary_id])
            for owner_id, vocabulary_id in connection.execute(text(f"SELECT {owner}, vocabulary_id FROM {table}"))
        }
    out["records"] = {
        (owner, row[owner], row["outcome"], row["attempts"])
        for row in connection.execute(text("SELECT * FROM style_scout_records")).mappings()
        for owner in _RECORD_OWNERS
        if row[owner] is not None
    }
    return out


def _names(engine) -> dict[UUID, str]:
    with engine.connect() as connection:
        return dict(connection.execute(text("SELECT id, name FROM authors")).all())


def _credits(engine) -> dict[str, set[tuple[str, str]]]:
    """Work title -> {(author name, role)}."""
    with engine.connect() as connection:
        out: dict[str, set[tuple[str, str]]] = {}
        for title, name, role in connection.execute(
            text(
                "SELECT w.title, a.name, wc.role FROM work_contributors wc "
                "JOIN works w ON w.id = wc.work_id JOIN authors a ON a.id = wc.author_id"
            )
        ):
            out.setdefault(title, set()).add((name, role))
    return out


def _write(path: Path, content: str) -> str:
    path.write_text(content, encoding="utf-8")
    return str(path)


def _dry_run(report: Path, *extra: str) -> dict:
    assert acr.main(["--report", str(report), *extra]) == 0
    return json.loads(report.read_text(encoding="utf-8"))


def _plan_with_removals(tmp_path: Path, ids: dict[str, UUID]) -> tuple[Path, dict]:
    """The operator's path: review the first report, name the wrong links, plan again."""
    first = _dry_run(tmp_path / "audit.json")
    review = {(r["work_id"], r["author_id"]): r for r in first["report_only"]["contributor_review"]}
    chosen = [
        review[(str(ids["work:tomorrow"]), str(ids[key]))]["remove_line"] for key in ("azzarello", "lee", "williams")
    ]
    # Woods is on two works, so she is not on the review list: the operator names her link by hand.
    chosen.append(f"{ids['work:beyond']} {ids['woods']} Author")
    removals = _write(tmp_path / "remove-links.txt", "# judged wrong on 2026-12-13\n" + "\n".join(chosen) + "\n")
    report = tmp_path / "plan.json"
    return report, _dry_run(report, "--remove-links", removals)


def test_dry_run_then_apply_repairs_every_class_and_nothing_else(manager, tmp_path):
    engine = manager.engine
    ids = _seed(manager)
    before = _snapshot(engine)
    report_path, report = _plan_with_removals(tmp_path, ids)
    assert _snapshot(engine) == before, "a dry run must change nothing"

    # --- the report says what will happen ---
    unchecked_here = {"by_operation": None, "report_only": None, "operations": None, "style_archive": None}
    assert report["summary"] | unchecked_here == {
        "combined_credits": 3,
        "near_duplicate_groups": 2,
        "link_removals": 4,
        "orphans_retired": 3,
        "authors_created": 1,
        "authors_deleted": 8,
        "authors_renamed": 0,
        **unchecked_here,
    }
    assert {c["name"] for c in report["combined_credits"]} == {AUTHOR_NAMES[k] for k in ("pf", "pe", "farmer_combined")}
    assert {
        (g["survivor"]["name"], g["merged"][0]["name"], g["merged"][0]["basis"]) for g in report["near_duplicates"]
    } == {
        ("Edward W. Robertson", "Edward Robertson", "initials"),
        ("Gabrielle Zevin", "Grabrielle Zevin", "spelling"),
    }
    left_alone = {e["name"]: e["reason"] for e in report["report_only"]["separator_names_left_alone"]}
    assert left_alone == {"Royston and District Local History Society": "organization"}
    assert report["inputs"]["remove_links"] == sorted(
        [
            [str(ids["work:tomorrow"]), str(ids["azzarello"]), "Author"],
            [str(ids["work:tomorrow"]), str(ids["lee"]), "Illustrator"],
            [str(ids["work:tomorrow"]), str(ids["williams"]), "Inker"],
            [str(ids["work:beyond"]), str(ids["woods"]), "Author"],
        ]
    )
    by_operation = report["summary"]["by_operation"]

    # The style archive holds, in full, every style row the apply is about to delete.
    archive = report["style_archive"]
    retired_ids = {
        ids[k] for k in ("pf", "pe", "farmer_combined", "robertson", "zevin_typo", "azzarello", "lee", "williams")
    }
    assert set(archive) == {"scouted_style_tags", "scout_records", "blended_profiles"}
    assert not any(token[0].endswith("_legacy_style") for token in report["operations"])
    # Scouted tags of the rows whose tags are dropped (Edward Robertson's move to the survivor).
    assert {(UUID(r["author_id"]), r["tag_name"]) for r in archive["scouted_style_tags"]} == {
        row for row in before["tags:author_scouted"] if row[0] in retired_ids and row[0] != ids["robertson"]
    }
    assert all(
        r["status"] and r["provenance"] in ("evidence", "memory") and r["scouted_at"] and r["field"]
        for r in archive["scouted_style_tags"]
    )
    records = {UUID(r["author_id"]): r for r in archive["scout_records"]}
    assert set(records) == {ids["pf"], ids["pe"], ids["zevin_typo"], ids["azzarello"]}
    assert records[ids["pe"]]["outcome"] == "not_enough_evidence"
    assert all(
        r["research_note"] == "An invented note." and r["search_queries"] == ["invented query"]
        for r in records.values()
    )
    assert {(UUID(r["author_id"]), r["tag_name"]) for r in archive["blended_profiles"]} == {
        row for row in before["tags:author_blend"] if row[0] in retired_ids
    }
    assert report["summary"]["style_archive"] == {name: len(rows) for name, rows in archive.items()}

    # --- apply ---
    assert acr.main(["--apply", "--report", str(report_path)]) == 0
    after = _snapshot(engine)
    names = _names(engine)

    # Authors: eight retired, one created, everyone else untouched.
    retired = {
        ids[k] for k in ("pf", "pe", "farmer_combined", "robertson", "zevin_typo", "azzarello", "lee", "williams")
    }
    created = {author_id for author_id, name in names.items() if name == "Casualfarmer"}
    assert len(created) == 1
    assert after["authors"] == {row for row in before["authors"] if row[0] not in retired} | {
        (author_id, "Casualfarmer", None) for author_id in created
    }
    assert len(before["authors"]) - len(after["authors"]) == report["summary"]["authors_deleted"] - 1

    # Links.
    assert _credits(engine) == {
        "Black & Blue": {("James Patterson", "Author"), ("Candice Fox", "Author")},
        "The Invented Ledger": {("James Patterson", "Author"), ("David Ellis", "Author")},
        "A Map of Quiet Rivers": {("David Ellis", "Author"), ("James Patterson", "Author")},
        "Beware of Chicken": {("Casualfarmer", "Author")},
        "What Lies Beyond": {("Edward W. Robertson", "Author")},
        "Breakers": {("Edward W. Robertson", "Author")},
        "An Invented Audio Drama": {("Andy Weir", "Author"), ("Edward W. Robertson", "Narrator")},
        "What Lies Beyond the Veil": {("Harper L. Woods", "Author")},
        "Tomorrow, and Tomorrow, and Tomorrow": {("Gabrielle Zevin", "Author")},
        "The Storied Life of A. J. Fikry": {("Gabrielle Zevin", "Author")},
        "A History of Royston": {("Royston and District Local History Society", "Author")},
        "Royston Remembered": {("Royston", "Author")},
        "An Invented Collection of Speeches": {("Martin Luther King, Jr.", "Author"), ("Coretta Scott King", "Author")},
        "An Invented Martian Diary": {("Andy Weir", "Author")},
    }
    link_changes = len(before["work_contributors"] - after["work_contributors"]) + len(
        after["work_contributors"] - before["work_contributors"]
    )
    # A repoint changes a row (one gone, one new); every other link operation one row.
    assert link_changes == (
        by_operation["remove_link"]
        + by_operation["drop_link"]
        + by_operation["add_link"]
        + 2 * by_operation["repoint_link"]
    )

    # Style tags and scout records.
    assert after["tags:work"] == before["tags:work"]
    assert after["works"] == before["works"]
    scouted = after["tags:author_scouted"]
    assert {owner for owner, _ in scouted} == {ids["robertson_w"], ids["zevin"], ids["bystander"]}
    # The survivor had none: it took the loser's tags. Zevin kept her own; the typo's were dropped.
    assert {tag for owner, tag in scouted if owner == ids["robertson_w"]} == {
        tag for owner, tag in before["tags:author_scouted"] if owner == ids["robertson"]
    }
    assert {tag for owner, tag in scouted if owner == ids["zevin"]} == {
        tag for owner, tag in before["tags:author_scouted"] if owner == ids["zevin"]
    }
    assert {(owner_col, owner) for owner_col, owner, _o, _a in after["records"]} == {
        ("work_id", ids["work:black"]),
        ("work_id", ids["work:tomorrow"]),
        ("author_id", ids["robertson_w"]),  # moved with the tags
        ("author_id", ids["zevin"]),
        ("author_id", ids["bystander"]),
    }
    assert after["tags:narrator"] == before["tags:narrator"] and after["tags:edition"] == before["tags:edition"]
    assert by_operation["move_style_tags"] == 1
    assert by_operation["drop_style_tags"] == 4  # typo (merge), two combined, Azzarello (orphan)

    # Blends: none left on a deleted author; every surviving author's matches a fresh compute.
    blend_owners = {owner for owner, _ in after["tags:author_blend"]}
    assert not blend_owners & retired
    with manager.get_session() as session:
        vocabulary = service.load_vocabulary(session)
        for author_id in [ids["patterson"], ids["fox"], ids["ellis"], ids["robertson_w"], ids["zevin"], *created]:
            stored = service.read_author_profiles(session, [author_id]).get(author_id, {})
            computed = service.compute_author_profile(session, author_id, vocabulary=vocabulary)
            assert {f: sorted(t) for f, t in stored.items()} == {f: sorted(t) for f, t in computed.items() if t}
        # Fox and the new Casualfarmer row had no blend before; Fox now has Black & Blue's tags.
        assert service.read_author_profiles(session, [ids["fox"]])[ids["fox"]]
    # The bystander's rows are untouched.
    for table in ("tags:author_scouted", "tags:author_blend"):
        assert {r for r in after[table] if r[0] == ids["bystander"]} == {
            r for r in before[table] if r[0] == ids["bystander"]
        }

    # The report cannot be applied twice: the plan it describes no longer exists.
    assert acr.main(["--apply", "--report", str(report_path)]) == 1
    assert _snapshot(engine) == after


def _drifted(manager, tmp_path, change, capsys) -> str:
    ids = _seed(manager)
    report_path, _report = _plan_with_removals(tmp_path, ids)
    change(manager, ids)
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert acr.main(["--apply", "--report", str(report_path)]) == 1
    out = capsys.readouterr().out
    assert "REFUSED: the database has drifted from the report" in out
    assert _snapshot(manager.engine) == before, "a refused apply must change nothing"
    return out


def _add_link(work_key: str, author_key: str, role: str):
    def change(manager, ids):
        with manager.get_session() as session:
            session.add(WorkContributor(work_id=ids[work_key], author_id=ids[author_key], role=role))

    return change


def test_a_new_link_to_a_combined_row_since_the_report_refuses(manager, tmp_path, capsys):
    # Concurrent enrichment links the combined row to another book between plan and apply.
    out = _drifted(manager, tmp_path, _add_link("work:martian", "pf", "Author"), capsys)
    assert "now planned, not in the report: ['drop_link'" in out


def test_an_operation_flip_on_the_same_link_refuses(manager, tmp_path, capsys):
    # The survivor gains the narrator credit the loser held: the reviewed repoint is now a drop.
    out = _drifted(manager, tmp_path, _add_link("work:drama", "robertson_w", "Narrator"), capsys)
    assert "now planned, not in the report: ['drop_link'" in out
    assert "in the report, no longer planned: ['repoint_link'" in out


def test_a_scout_stored_since_the_report_refuses(manager, tmp_path, capsys):
    def change(manager, ids):
        with manager.get_session() as session:
            _tag(session, Entity.AUTHOR, ids["farmer_combined"], SLOW)

    out = _drifted(manager, tmp_path, change, capsys)
    assert "now planned, not in the report: ['drop_style_tags'" in out


def test_a_same_size_rescout_since_the_report_refuses(manager, tmp_path, capsys):
    # The combined row is re-scouted with as many tags and the same outcome: only what the
    # tags are and when the record was written changed. Deleting them unreviewed is drift.
    def change(manager, ids):
        with manager.get_session() as session:
            _tag(session, Entity.AUTHOR, ids["pf"], SLOW)

    out = _drifted(manager, tmp_path, change, capsys)
    assert "now planned, not in the report: ['style_rows'" in out
    assert "in the report, no longer planned: ['style_rows'" in out


def test_a_scout_stored_on_a_merge_survivor_since_the_report_refuses(manager, tmp_path, capsys):
    # The survivor had nothing, so the merge moves the loser's tags and record onto it; a
    # record stored on it since the report would be deleted by that move unreviewed.
    def change(manager, ids):
        with manager.get_session() as session:
            _tag(session, Entity.AUTHOR, ids["robertson_w"], None)

    out = _drifted(manager, tmp_path, change, capsys)
    assert "now planned, not in the report: ['style_rows'" in out


def test_a_vanished_link_refuses(manager, tmp_path, capsys):
    # Someone removed the combined row's link on Black & Blue by hand after the report.
    def change(manager, ids):
        with manager.get_session() as session:
            session.execute(
                WorkContributor.__table__.delete().where(
                    WorkContributor.work_id == ids["work:black"], WorkContributor.author_id == ids["pf"]
                )
            )

    out = _drifted(manager, tmp_path, change, capsys)
    assert "in the report, no longer planned: ['drop_link'" in out
    assert "now planned, not in the report" not in out


@pytest.mark.parametrize(
    ("namespace", "key", "message"),
    [
        (173, "style-rescout-apply", "style re-scout apply is running"),
        (acr.LOCK_NAMESPACE, "author-credit-repair-apply", "another author-credit repair apply is running"),
    ],
)
def test_apply_refuses_while_another_apply_holds_its_lock(manager, tmp_path, capsys, namespace, key, message):
    from agentic_librarian.etl import style_rescout

    assert style_rescout.APPLY_LOCK_NAMESPACE == 173
    ids = _seed(manager)
    report_path, _report = _plan_with_removals(tmp_path, ids)
    before = _snapshot(manager.engine)
    holder = create_engine(manager.engine.url.render_as_string(hide_password=False))
    with holder.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        # A session-level lock, as the re-scout's Cloud Run job holds it for its whole run.
        lock = text("SELECT pg_try_advisory_lock(:namespace, hashtext(:key))")
        assert connection.execute(lock, {"namespace": namespace, "key": key}).scalar()
        assert acr.main(["--apply", "--report", str(report_path)]) == 1
        connection.execute(text("SELECT pg_advisory_unlock_all()"))
    holder.dispose()
    assert message in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def _seed_names(manager) -> dict[str, UUID]:
    """Near-duplicate pairs whose survivor needs a better name or the operator's choice."""
    names = {
        "parry_caps": "H. G. PARRY",
        "parry": "H.G. Parry",
        "dare": "Abi Dare",
        "dare_accent": "Abi Daré",
        "zevin": "Gabrielle Zevin",
        "zevin_typo": "Grabrielle Zevin",
        "kay": "Elliott Kay",
        "kay_typo": "Elliot Kay",
    }
    works = {
        "magician": ["parry_caps", "parry"],
        "magician_2": ["parry_caps"],
        "girl": ["dare", "dare_accent"],
        "girl_2": ["dare"],
        "tomorrow": ["zevin", "zevin_typo"],
        "poor_man": ["kay", "kay_typo"],
    }
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        for key, name in names.items():
            row = Author(name=name)
            session.add(row)
            session.flush()
            ids[key] = row.id
        for key, credited in works.items():
            work = Work(title=f"An Invented Book: {key}")
            session.add(work)
            session.flush()
            ids[f"work:{key}"] = work.id
            for author_key in credited:
                session.add(WorkContributor(work_id=work.id, author_id=ids[author_key], role="Author"))
    return ids


def test_survivor_names_and_the_operators_choice_round_trip(manager, tmp_path, capsys):
    ids = _seed_names(manager)
    engine = manager.engine
    before = _snapshot(engine)
    # A survivor outside any detected group is refused, and no report is written.
    stray = tmp_path / "stray.json"
    assert acr.main(["--report", str(stray), "--survivor", str(ids["work:magician"])]) == 1
    assert acr.main(["--report", str(stray), "--survivor", str(ids["kay"]), "--survivor", str(ids["kay_typo"])]) == 1
    assert not stray.exists()
    capsys.readouterr()

    report_path = tmp_path / "plan.json"
    report = _dry_run(report_path, "--survivor", str(ids["dare_accent"]), "--survivor", str(ids["zevin"]))
    assert report["inputs"]["survivors"] == sorted([str(ids["dare_accent"]), str(ids["zevin"])])
    assert report["summary"]["near_duplicate_groups"] == 3
    assert report["summary"]["authors_renamed"] == 1
    [left] = report["report_only"]["near_duplicate_needs_decision"]
    assert {a["name"] for a in left["authors"]} == {"Elliott Kay", "Elliot Kay"}
    assert {
        (g["survivor"]["name"], g["survivor"]["name_after"], g["survivor"]["chosen_by"])
        for g in report["near_duplicates"]
    } == {
        ("H. G. PARRY", "H.G. Parry", "links"),
        ("Abi Daré", "Abi Daré", "operator"),
        ("Gabrielle Zevin", "Gabrielle Zevin", "operator"),
    }
    assert _snapshot(engine) == before

    assert acr.main(["--apply", "--report", str(report_path)]) == 0
    after = _snapshot(engine)
    # The better-linked PARRY row stays and takes the well-formed name, after the merged row that
    # held that name's lower-case key is gone (uq_authors_name_lower).
    assert after["authors"] == {
        (ids["parry_caps"], "H.G. Parry", None),
        (ids["dare_accent"], "Abi Daré", None),
        (ids["zevin"], "Gabrielle Zevin", None),
        (ids["kay"], "Elliott Kay", None),
        (ids["kay_typo"], "Elliot Kay", None),
    }
    assert _credits(engine) == {
        "An Invented Book: magician": {("H.G. Parry", "Author")},
        "An Invented Book: magician_2": {("H.G. Parry", "Author")},
        "An Invented Book: girl": {("Abi Daré", "Author")},
        "An Invented Book: girl_2": {("Abi Daré", "Author")},
        "An Invented Book: tomorrow": {("Gabrielle Zevin", "Author")},
        "An Invented Book: poor_man": {("Elliott Kay", "Author"), ("Elliot Kay", "Author")},
    }


def test_a_renamed_survivor_since_the_report_refuses(manager, tmp_path, capsys):
    ids = _seed_names(manager)
    report_path = tmp_path / "plan.json"
    _dry_run(report_path)
    with manager.get_session() as session:
        session.execute(Author.__table__.update().where(Author.id == ids["parry_caps"]).values(name="H. G. Parry"))
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert acr.main(["--apply", "--report", str(report_path)]) == 1
    assert "in the report, no longer planned: ['rename_author'" in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def test_an_edited_report_and_a_wrong_pin_refuse(manager, tmp_path):
    ids = _seed(manager)
    report_path, report = _plan_with_removals(tmp_path, ids)
    before = _snapshot(manager.engine)
    assert acr.main(["--apply", "--report", str(report_path), "--expect-report-sha256", "0" * 64]) == 1
    report["operations"] = [op for op in report["operations"] if op[0] != "retire_orphan"]
    edited = _write(tmp_path / "edited.json", json.dumps(report))
    assert acr.main(["--apply", "--report", edited]) == 1
    assert _snapshot(manager.engine) == before


def test_reports_in_cloud_storage(manager, tmp_path, monkeypatch, capsys):
    fake = FakeGcs()
    monkeypatch.setattr(report_store, "gcs_client", lambda: fake)
    ids = _seed(manager)
    location = "gs://invented-reports/author-credit/plan.json"
    fake.objects[("invented-reports", "author-credit/excluded.txt")] = f"{ids['zevin_typo']}\n".encode()
    assert (
        acr.main(["--report", location, "--exclude-authors", "gs://invented-reports/author-credit/excluded.txt"]) == 0
    )
    sha = report_store.sha256(fake.objects[("invented-reports", "author-credit/plan.json")])
    assert f"Report SHA-256: {sha}" in capsys.readouterr().out
    # Never overwritten.
    assert acr.main(["--report", location]) == 1
    assert acr.main(["--apply", "--report", location, "--expect-report-sha256", sha]) == 0
    names = set(_names(manager.engine).values())
    assert "Grabrielle Zevin" in names  # excluded
    assert "Edward Robertson" not in names and "James Patterson & Candice Fox" not in names


def test_apply_without_style_rows_on_any_author_still_runs(manager, tmp_path):
    """A merge with nothing scouted: the style steps plan and apply as no-ops."""
    with manager.get_session() as session:
        a, b = Author(name="Invented Writer"), Author(name="Invented Q. Writer")
        work = Work(title="An Invented Book")
        session.add_all([a, b, work])
        session.flush()
        session.add_all(
            [
                WorkContributor(work_id=work.id, author_id=a.id, role="Author"),
                WorkContributor(work_id=work.id, author_id=b.id, role="Author"),
            ]
        )
    report = tmp_path / "plan.json"
    _dry_run(report)
    assert acr.main(["--apply", "--report", str(report)]) == 0
    with manager.get_session() as session:
        assert set(session.execute(select(Author.name)).scalars()) == {"Invented Q. Writer"}
        assert session.execute(select(StyleScoutRecord.id)).first() is None
        assert session.execute(select(StyleVocabularyTag.id)).first() is not None  # the seed is untouched


# --- the retired legacy style tables, in their pre-migration shape -----------------------------------


@pytest.fixture
def legacy(db_url):
    with live_legacy_style_tables(db_url) as tables:
        yield tables


@pytest.mark.parametrize(
    ("doomed", "operation"),
    [("pf", acr.RETIRE_COMBINED), ("robertson", acr.MERGE_AUTHOR), ("lee", acr.RETIRE_ORPHAN)],
)
def test_apply_refuses_before_any_write_when_a_deleted_author_has_a_live_legacy_style_row(
    manager, tmp_path, legacy, doomed, operation
):
    ids = _seed(manager)
    with manager.get_session() as session:
        legacy.add(session, "author_styles", ids[doomed])
    report_path, report = _plan_with_removals(tmp_path, ids)
    # The plan deletes the author anyway: the tool no longer reads the legacy tables.
    assert any(op[0] == operation and op[1] == str(ids[doomed]) for op in report["operations"])
    before = _snapshot(manager.engine) | legacy.rows()

    parsed = acr.parse_report(report_path.read_text(encoding="utf-8"))
    with manager.get_session() as session:
        with pytest.raises(LegacyStyleRowsError, match="author_styles: 1"):
            acr.apply_report(session, parsed)
        # Same transaction, before the rollback: nothing was written.
        assert _rows(session) | legacy.rows(session) == before
        session.rollback()
    assert _snapshot(manager.engine) | legacy.rows() == before


def test_the_cli_refuses_on_a_legacy_row_and_applies_once_it_is_gone(manager, tmp_path, legacy, capsys):
    ids = _seed(manager)
    with manager.get_session() as session:
        legacy.add(session, "author_styles", ids["pf"])  # retired by the plan
        legacy.add(session, "author_styles", ids["robertson_w"])  # a merge survivor: never in the way
    report_path, _report = _plan_with_removals(tmp_path, ids)
    before = _snapshot(manager.engine) | legacy.rows()
    capsys.readouterr()

    assert acr.main(["--apply", "--report", str(report_path)]) == 1
    out = capsys.readouterr().out
    assert "REFUSED: the legacy style tables are still in the live schema" in out
    assert "author_styles: 1" in out
    assert _snapshot(manager.engine) | legacy.rows() == before

    # As after the archive migration: the combined row's legacy row is gone, and the same
    # reviewed report applies. The survivor's legacy row is not touched.
    with manager.get_session() as session:
        legacy.remove(session, "author_styles", ids["pf"])
    assert acr.main(["--apply", "--report", str(report_path)]) == 0
    assert ids["pf"] not in _names(manager.engine)
    assert {row[0] for row in legacy.rows()["author_styles"]} == {ids["robertson_w"]}


def test_author_rows_that_differ_only_by_spacing_round_trip(manager, tmp_path):
    """GH #285: "R.T. Vance" / "RT Vance", both credited on both copies of one book (the shape
    of prod's two Drews rows), are found by the dry run with the basis ``spacing`` and merged
    by the apply. The same pair of spellings on two different books is left alone."""
    names = {
        "dotted": "R.T. Vance",
        "plain": "RT Vance",
        "apart_dotted": "L. J. Arden",
        "apart_plain": "LJ Arden",
    }
    works = {
        "clock": ["dotted", "plain"],
        "clock_labelled": ["dotted", "plain"],
        "clock_sequel": ["dotted"],
        "arden_one": ["apart_dotted"],
        "arden_two": ["apart_plain"],
    }
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        for key, name in names.items():
            row = Author(name=name)
            session.add(row)
            session.flush()
            ids[key] = row.id
        for key, credited in works.items():
            work = Work(title=f"An Invented Book: {key}")
            session.add(work)
            session.flush()
            for author_key in credited:
                session.add(WorkContributor(work_id=work.id, author_id=ids[author_key], role="Author"))
    engine = manager.engine
    before = _snapshot(engine)

    report_path = tmp_path / "plan.json"
    report = _dry_run(report_path)
    assert _snapshot(engine) == before
    assert report["summary"]["near_duplicate_groups"] == 1
    assert report["report_only"]["near_duplicate_needs_decision"] == []
    [group] = report["near_duplicates"]
    # The dotted row has three links against two and keeps its own name.
    assert (group["survivor"]["author_id"], group["survivor"]["name"], group["survivor"]["name_after"]) == (
        str(ids["dotted"]),
        "R.T. Vance",
        "R.T. Vance",
    )
    assert [(m["author_id"], m["name"], m["basis"]) for m in group["merged"]] == [
        (str(ids["plain"]), "RT Vance", "spacing")
    ]

    assert acr.main(["--apply", "--report", str(report_path)]) == 0
    assert _names(engine) == {
        ids["dotted"]: "R.T. Vance",
        ids["apart_dotted"]: "L. J. Arden",
        ids["apart_plain"]: "LJ Arden",
    }
    assert _credits(engine) == {
        "An Invented Book: clock": {("R.T. Vance", "Author")},
        "An Invented Book: clock_labelled": {("R.T. Vance", "Author")},
        "An Invented Book: clock_sequel": {("R.T. Vance", "Author")},
        "An Invented Book: arden_one": {("L. J. Arden", "Author")},
        "An Invented Book: arden_two": {("LJ Arden", "Author")},
    }
    # Nothing is left to plan.
    assert _dry_run(tmp_path / "again.json")["summary"]["near_duplicate_groups"] == 0
