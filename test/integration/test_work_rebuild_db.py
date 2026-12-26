"""GH #230 "rebuild a work's details", driven the way the operator runs it (CLAUDE.md rule 6):
`--works <file> --checkpoint <file> --report <file>` writes the report, `--apply --report <it>
--expect-report-sha256 <sha>` consumes it, and `--queue` with the same report and SHA-256
queues the fills and deep passes. The three catalog sources are fakes that answer through the
real scouts' request seams (test/work_rebuild_fakes.py); everything else is the real tool
against Postgres.

Seeded catalog (invented books and people):

* "The Invented Gale" by Mara Ellison, holding another book's details: year 1986, a
  description, genres and moods of a novel, two trope links, work style tags, an ebook
  edition with ISBN, pages and date, an audiobook edition with length, date, a narrator link
  and edition style tags. A reader's history, To Read row, suggestion and import row point at
  it, and it has a series link. It is found under its credit: planned `rebuild`.
* "A Harbor Nobody Charted" by Tom Harrow: no source has it: `not_found`, left as it is.
* "A Bystander's Almanac" by Pia Lund: not named. It shares the trope and the narrator, and
  has its own style rows and editions: none of it may change.

Every test compares whole tables before and after, so a row changed that the report did not
name fails, and asserts every effect the apply promises."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import text

from agentic_librarian.core.user_context import DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    ImportJob,
    ImportRow,
    Narrator,
    ReadingHistory,
    Series,
    Suggestions,
    ToRead,
    Trope,
    Work,
    WorkContributor,
    WorkSeries,
    WorkTrope,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import tasks
from agentic_librarian.etl import report_store
from agentic_librarian.etl import work_rebuild as wr
from agentic_librarian.style_vocab import merge, service
from agentic_librarian.style_vocab.service import ScoutEvidence
from agentic_librarian.style_vocab.vocabulary import Entity
from test.work_rebuild_fakes import FakeGoogle, FakeHardcover, FakeOpenLibrary

pytestmark = pytest.mark.db_integration

FAST = {"pacing": ["Brisk"], "tone": ["Dark"]}
SLOW = {"pacing": ["Slow-Burn"], "tone": ["Hopeful"]}
SOLO = {"performance_type": ["Solo Narration"]}

GALE, HARBOR, ALMANAC = "The Invented Gale", "A Harbor Nobody Charted", "A Bystander's Almanac"
FRESH_DESCRIPTION = "A history of the winter storm of 1777 and the army that weathered it."
HARDCOVER_ANSWERS = {
    (GALE, "Mara Ellison"): {
        "title": GALE,
        "contributors": [{"name": "Mara Ellison", "role": "Author"}],
        "genres": {"history", "nonfiction"},
        "moods": {"informative"},
        "description": FRESH_DESCRIPTION,
        "original_publication_date": "2004-05-01",
        "isbn_13": "9781111111111",
        "page_count": 412,
        "hardcover_book_id": 4242,
        "direct_candidate": True,
    }
}
GOOGLE_ANSWERS = {
    (GALE, "Mara Ellison"): {
        "title": GALE,
        "contributors": [{"name": "Mara Ellison", "role": "Author"}],
        "genres": ["History / Military"],
        "description": "Google's shorter blurb.",
        "published_date": "2004",
        "direct_candidate": True,
    }
}
QUEUE_ENV = {
    "CLOUD_TASKS_QUEUE": "projects/p/locations/l/queues/enrich",
    "ENRICH_TARGET_BASE_URL": "https://shelfwright.example",
    "ENRICH_INVOKER_SA": "invoker@p.iam.gserviceaccount.com",
    "ENRICH_OIDC_AUDIENCE": "https://shelfwright.example",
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
def sources(monkeypatch):
    found = (FakeHardcover(HARDCOVER_ANSWERS), FakeGoogle(GOOGLE_ANSWERS), FakeOpenLibrary({}))
    monkeypatch.setattr(wr, "catalog_scouts", lambda: list(found))
    return found


class _FakeClient:
    def __init__(self):
        self.created: list[dict] = []

    def create_task(self, *, parent, task, **options):
        self.created.append(task)
        return object()


@pytest.fixture
def queue(monkeypatch):
    for name, value in QUEUE_ENV.items():
        monkeypatch.setenv(name, value)
    client = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: client)
    return client


def _tag(session, entity: Entity, entity_id: UUID, tags: dict[str, list[str]]) -> None:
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
    service.store_scout(session, entity, entity_id, merge.combine(tags, {}, None, entity), evidence)


def _seed(manager) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    stamped = datetime(2026, 7, 1, tzinfo=UTC)
    with manager.get_session() as session:
        for key, name in {
            "ellison": "Mara Ellison",
            "drawer": "Ink Drawer",
            "harrow": "Tom Harrow",
            "lund": "Pia Lund",
        }.items():
            author = Author(name=name)
            session.add(author)
            session.flush()
            ids[key] = author.id
        reeve = Narrator(name="Dana Reeve")
        session.add(reeve)
        session.flush()
        ids["reeve"] = reeve.id
        works = {
            "gale": Work(
                title=GALE,
                original_publication_year=1986,
                description="A sweeping saga of a merchant prince in the Far East.",
                genres=["Historical Fiction", "Adventure"],
                moods=["Tense"],
                deep_enriched_at=stamped,
            ),
            "harbor": Work(title=HARBOR, original_publication_year=1990, genres=["Mystery"], deep_enriched_at=stamped),
            "almanac": Work(title=ALMANAC, original_publication_year=2011, genres=["Essays"], deep_enriched_at=stamped),
        }
        for key, work in works.items():
            session.add(work)
            session.flush()
            ids[key] = work.id
        for work_key, author_key, role in [
            ("gale", "ellison", "Author"),
            ("gale", "drawer", "Illustrator"),
            ("harbor", "harrow", "Author"),
            ("almanac", "lund", "Author"),
        ]:
            session.add(WorkContributor(work_id=ids[work_key], author_id=ids[author_key], role=role))
        editions = {
            "gale_ebook": Edition(
                work_id=ids["gale"],
                format="ebook",
                isbn_13="9780000000001",
                page_count=1200,
                publication_date=date(1986, 11, 1),
            ),
            "gale_audio": Edition(
                work_id=ids["gale"],
                format="audiobook",
                audio_minutes=3000,
                publication_date=date(1987, 2, 1),
                narrators=[reeve],
            ),
            "harbor_ebook": Edition(work_id=ids["harbor"], format="ebook", isbn_13="9780000000002", page_count=300),
            "almanac_audio": Edition(work_id=ids["almanac"], format="audiobook", audio_minutes=600, narrators=[reeve]),
        }
        for key, edition in editions.items():
            session.add(edition)
            session.flush()
            ids[key] = edition.id
        for key, name in {"prince": "Merchant Prince", "empires": "Clash of Empires"}.items():
            trope = Trope(name=name, status="approved")
            session.add(trope)
            session.flush()
            ids[key] = trope.id
        session.add(WorkTrope(work_id=ids["gale"], trope_id=ids["prince"], relevance_score=0.9, justification="Silk."))
        session.add(WorkTrope(work_id=ids["gale"], trope_id=ids["empires"], relevance_score=0.7))
        session.add(WorkTrope(work_id=ids["almanac"], trope_id=ids["prince"], relevance_score=0.5))
        session.add(
            ReadingHistory(edition_id=ids["gale_ebook"], user_id=DEFAULT_USER_ID, date_completed=date(2026, 1, 2))
        )
        session.add(ToRead(user_id=DEFAULT_USER_ID, work_id=ids["gale"], source="reader", state="saved"))
        session.add(Suggestions(work_id=ids["gale"], user_id=DEFAULT_USER_ID, status="Suggested"))
        job = ImportJob(user_id=DEFAULT_USER_ID, source="goodreads", total_rows=1)
        session.add(job)
        session.flush()
        session.add(
            ImportRow(
                import_job_id=job.id,
                user_id=DEFAULT_USER_ID,
                raw_title=GALE,
                raw_author="Mara Ellison",
                destination="history",
                status="done",
                outcome="linked",
                work_id=ids["gale"],
            )
        )
        series = Series(name="Invented Storms", match_key="invented storms")
        session.add(series)
        session.flush()
        session.add(WorkSeries(work_id=ids["gale"], series_id=series.id, position=Decimal(1), source="hardcover"))
    # One store per transaction (the service's rule).
    for entity, key, tags in [
        (Entity.AUTHOR, "ellison", SLOW),
        (Entity.WORK, "gale", FAST),
        (Entity.EDITION, "gale_audio", SOLO),
        (Entity.WORK, "almanac", SLOW),
        (Entity.EDITION, "almanac_audio", SOLO),
    ]:
        with manager.get_session() as session:
            _tag(session, entity, ids[key], tags)
    return ids


TABLES = (
    "works",
    "editions",
    "edition_narrators",
    "narrators",
    "work_tropes",
    "tropes",
    "work_contributors",
    "authors",
    "reading_history",
    "to_read",
    "suggestions",
    "import_jobs",
    "import_rows",
    "series",
    "work_series",
    "work_style_tags",
    "edition_style_tags",
    "author_scouted_style_tags",
    "author_style_tags",
    "narrator_style_tags",
    "style_scout_records",
)


def _freeze(value):
    if isinstance(value, list | dict):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def _snapshot(engine) -> dict[str, set[tuple]]:
    """Every row of every table the tool reads or writes, every column."""
    with engine.connect() as connection:
        return {
            table: {tuple(_freeze(v) for v in row) for row in connection.execute(text(f"SELECT * FROM {table}"))}
            for table in TABLES
        }


def _rows(engine, sql: str, **params) -> list:
    with engine.connect() as connection:
        return list(connection.execute(text(sql), params).mappings())


def _files(tmp_path: Path, ids: dict[str, UUID]) -> tuple[str, str]:
    works = tmp_path / "works.txt"
    works.write_text(f"# GH #230 trial\n{ids['gale']}  # {GALE}\n{ids['harbor']}  # {HARBOR}\n", encoding="utf-8")
    return str(works), str(tmp_path / "answers.jsonl")


def _dry_run(tmp_path: Path, ids, name: str = "report.json") -> tuple[Path, dict, str]:
    works, checkpoint = _files(tmp_path, ids)
    report = tmp_path / name
    assert wr.main(["--works", works, "--checkpoint", checkpoint, "--report", str(report)]) == 0
    return report, json.loads(report.read_text(encoding="utf-8")), report_store.sha256(report.read_bytes())


def _apply(report: Path, sha: str) -> int:
    return wr.main(["--apply", "--report", str(report), "--expect-report-sha256", sha])


def _section(payload: dict, work_id: UUID) -> dict:
    return next(item for item in payload["works"] if item["work_id"] == str(work_id))


def _without(rows: set[tuple], *ids: UUID) -> set[tuple]:
    """The rows that name none of `ids` in any column."""
    return {row for row in rows if not any(value in ids for value in row)}


def test_dry_run_then_apply_rebuilds_the_named_work_and_changes_nothing_else(manager, sources, tmp_path):
    engine = manager.engine
    ids = _seed(manager)
    before = _snapshot(engine)
    blend_before = _rows(
        engine, "SELECT vocabulary_id, computed_at FROM author_style_tags WHERE author_id = :a", a=ids["ellison"]
    )

    report, payload, sha = _dry_run(tmp_path, ids)
    assert _snapshot(engine) == before, "a dry run must change nothing"

    gale = _section(payload, ids["gale"])
    assert gale["class"] == wr.REBUILD and gale["chosen_credit"] == "Mara Ellison"
    assert gale["details"]["year"] == {"now": 1986, "new": 2004}
    assert gale["details"]["description"] == {
        "now": "A sweeping saga of a merchant prince in the Far East.",
        "new": FRESH_DESCRIPTION,
    }
    assert gale["deleted"] == {
        "trope_links": 2,
        "work_style_tag_links": 2,
        "work_scout_record": True,
        "edition_style_tag_links": 1,
        "edition_scout_records": 1,
        "narrator_links": 1,
    }
    assert gale["kept"] == {
        "editions": 2,
        "reading_history": 1,
        "to_read": 1,
        "suggestions": 1,
        "import_rows": 1,
        "series_links": 1,
    }
    assert _section(payload, ids["harbor"])["class"] == wr.NOT_FOUND
    assert payload["report_only"]["series_links_kept"] == [
        {"work_id": str(ids["gale"]), "title": GALE, "series_links": 1}
    ]
    [diff] = payload["report_only"]["contributor_differences"]
    assert diff["stored_not_on_record"][0]["remove_line"] == f"{ids['gale']} {ids['drawer']} Illustrator"
    # Hardcover: two requests for the found work, one for the one it does not have.
    assert payload["summary"]["run"]["requests"] == {wr.HARDCOVER: 3, wr.GOOGLE_BOOKS: 2, wr.OPEN_LIBRARY: 2}
    archive = payload["archive"]
    assert {row["trope_name"] for row in archive["trope_links"]} == {"Merchant Prince", "Clash of Empires"}
    assert archive["narrator_links"] == [
        {"edition_id": str(ids["gale_audio"]), "narrator_id": str(ids["reeve"]), "narrator_name": "Dana Reeve"}
    ]
    assert len(archive["work_style_tags"]) == 2 and len(archive["work_scout_records"]) == 1
    assert len(archive["edition_style_tags"]) == 1 and len(archive["edition_scout_records"]) == 1
    assert archive["works"][0]["year"] == 1986 and archive["works"][0]["genres"] == ["Historical Fiction", "Adventure"]

    assert _apply(report, sha) == 0
    after = _snapshot(engine)

    # The work: the fresh details, the deep-pass stamp cleared, title and id kept.
    [work] = _rows(engine, "SELECT * FROM works WHERE id = :w", w=ids["gale"])
    assert work["title"] == GALE
    assert work["original_publication_year"] == 2004
    assert work["description"] == FRESH_DESCRIPTION
    assert sorted(work["genres"]) == sorted(wr.clean_genres(["history", "nonfiction", "History / Military"]))
    assert work["moods"] == wr.clean_moods(["informative"])
    assert work["deep_enriched_at"] is None
    assert _without(after["works"], ids["gale"]) == _without(before["works"], ids["gale"])

    # Trope links gone; the trope rows and the bystander's link stay.
    assert _rows(engine, "SELECT 1 FROM work_tropes WHERE work_id = :w", w=ids["gale"]) == []
    assert after["tropes"] == before["tropes"]
    assert _without(after["work_tropes"], ids["gale"]) == _without(before["work_tropes"], ids["gale"])

    # Editions: the same rows, the four fields cleared, the narrator links gone (the narrator stays).
    editions = _rows(
        engine,
        "SELECT id, format, isbn_13, page_count, audio_minutes, publication_date FROM editions WHERE work_id = :w ORDER BY format",
        w=ids["gale"],
    )
    assert [(e["id"], e["format"]) for e in editions] == [
        (ids["gale_audio"], "audiobook"),
        (ids["gale_ebook"], "ebook"),
    ]
    assert all(e["isbn_13"] is None and e["page_count"] is None and e["audio_minutes"] is None for e in editions)
    assert all(e["publication_date"] is None for e in editions)
    assert _rows(engine, "SELECT 1 FROM edition_narrators WHERE edition_id = :e", e=ids["gale_audio"]) == []
    assert after["narrators"] == before["narrators"]
    gale_editions = (ids["gale_audio"], ids["gale_ebook"])
    assert _without(after["editions"], ids["gale"]) == _without(before["editions"], ids["gale"])
    assert _without(after["edition_narrators"], *gale_editions) == _without(before["edition_narrators"], *gale_editions)

    # Style: the work's and its audiobook's rows gone; the author's own and the bystander's kept.
    assert _rows(engine, "SELECT 1 FROM work_style_tags WHERE work_id = :w", w=ids["gale"]) == []
    assert _rows(engine, "SELECT 1 FROM edition_style_tags WHERE edition_id = :e", e=ids["gale_audio"]) == []
    assert (
        _rows(
            engine,
            "SELECT 1 FROM style_scout_records WHERE work_id = :w OR edition_id = :e",
            w=ids["gale"],
            e=ids["gale_audio"],
        )
        == []
    )
    for table in ("work_style_tags", "edition_style_tags", "style_scout_records"):
        assert _without(after[table], ids["gale"], ids["gale_audio"]) == _without(
            before[table], ids["gale"], ids["gale_audio"]
        )
    assert after["author_scouted_style_tags"] == before["author_scouted_style_tags"]
    assert after["narrator_style_tags"] == before["narrator_style_tags"]
    # The author's blend was recomputed without this work's tags.
    blend_after = _rows(
        engine, "SELECT vocabulary_id, computed_at FROM author_style_tags WHERE author_id = :a", a=ids["ellison"]
    )
    assert blend_after and blend_before
    assert min(r["computed_at"] for r in blend_after) > max(r["computed_at"] for r in blend_before)
    with manager.get_session() as session:
        expected = service.compute_author_profile(session, ids["ellison"])
    stored = _rows(
        engine,
        "SELECT v.field, v.name FROM author_style_tags a JOIN style_vocabulary v ON v.id = a.vocabulary_id "
        "WHERE a.author_id = :a",
        a=ids["ellison"],
    )
    assert {(r["field"], r["name"]) for r in stored} == {(f, n) for f, names in expected.items() for n in names}

    # Untouched: contributors, readers' rows, imports, series, and the not-found work.
    for table in (
        "work_contributors",
        "authors",
        "reading_history",
        "to_read",
        "suggestions",
        "import_jobs",
        "import_rows",
        "series",
        "work_series",
    ):
        assert after[table] == before[table], table
    assert [r for r in after["works"] if ids["harbor"] in r] == [r for r in before["works"] if ids["harbor"] in r]

    # A second dry run with the same checkpoint asks nothing and plans nothing.
    hardcover = sources[0]
    asked = list(hardcover.asked)
    _report2, payload2, _sha2 = _dry_run(tmp_path, ids, name="second.json")
    assert hardcover.asked == asked
    assert _section(payload2, ids["gale"])["class"] == wr.ALREADY_MATCHES
    assert all(token[0] == wr.LEAVE for token in payload2["operations"])


def _change_year(manager, ids):
    with manager.engine.begin() as connection:
        connection.execute(text("UPDATE works SET original_publication_year = 1990 WHERE id = :w"), {"w": ids["gale"]})


def _add_contributor(manager, ids):
    with manager.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO work_contributors (work_id, author_id, role) VALUES (:w, :a, 'Editor')"),
            {"w": ids["gale"], "a": ids["lund"]},
        )


def _add_edition(manager, ids):
    with manager.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO editions (id, work_id, format) VALUES (gen_random_uuid(), :w, 'paperback')"),
            {"w": ids["gale"]},
        )


def _add_trope(manager, ids):
    with manager.engine.begin() as connection:
        trope = connection.execute(
            text(
                "INSERT INTO tropes (id, name, status) VALUES (gen_random_uuid(), 'Winter Siege', 'approved') RETURNING id"
            )
        ).scalar()
        connection.execute(
            text("INSERT INTO work_tropes (work_id, trope_id, relevance_score) VALUES (:w, :t, 1.0)"),
            {"w": ids["gale"], "t": trope},
        )


def _rescout_style(manager, ids):
    with manager.get_session() as session:
        _tag(session, Entity.WORK, ids["gale"], SLOW)


def _link_narrator(manager, ids):
    with manager.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO edition_narrators (edition_id, narrator_id) VALUES (:e, :n)"),
            {"e": ids["gale_ebook"], "n": ids["reeve"]},
        )


def _stamp_deep_pass(manager, ids):
    with manager.engine.begin() as connection:
        connection.execute(text("UPDATE works SET deep_enriched_at = now() WHERE id = :w"), {"w": ids["gale"]})


@pytest.mark.parametrize(
    "drift, named",
    [
        (_change_year, wr.SET_DETAILS),
        (_add_contributor, wr.KEEP_CONTRIBUTORS),
        (_add_edition, wr.CLEAR_EDITION),
        (_add_trope, wr.DELETE_TROPE_LINKS),
        (_rescout_style, wr.DELETE_WORK_STYLE),
        (_link_narrator, wr.CLEAR_EDITION),
        (_stamp_deep_pass, wr.RESET_DEEP_PASS),
    ],
    ids=[
        "a field changed",
        "a contributor added",
        "an edition added",
        "a trope added",
        "a style re-scout",
        "a narrator linked",
        "a deep pass stamp",
    ],
)
def test_the_apply_refuses_when_anything_reviewed_changed_since_the_report(
    manager, sources, tmp_path, capsys, drift, named
):
    ids = _seed(manager)
    report, _payload, sha = _dry_run(tmp_path, ids)
    drift(manager, ids)
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(report, sha) == 1
    out = capsys.readouterr().out
    assert "REFUSED: the database has drifted from the report" in out
    assert named in out
    assert _snapshot(manager.engine) == before


def test_the_apply_refuses_a_report_whose_sha256_is_not_the_approved_one(manager, sources, tmp_path, capsys):
    ids = _seed(manager)
    report, _payload, _sha = _dry_run(tmp_path, ids)
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(report, "0" * 64) == 1
    assert "not the approved" in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def test_the_apply_refuses_a_recorded_answer_edited_without_recomputing_the_hash(manager, sources, tmp_path, capsys):
    ids = _seed(manager)
    report, payload, _sha = _dry_run(tmp_path, ids)
    [answer] = [a for a in payload["inputs"]["answers"] if a["work_id"] == str(ids["gale"])]
    answer["by_credit"][0]["sources"][wr.HARDCOVER]["record"]["description"] = "edited"
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(payload), encoding="utf-8")
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(edited, report_store.sha256(edited.read_bytes())) == 1
    assert "edited after it was written" in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def _write(tmp_path: Path, payload: dict, name: str) -> tuple[Path, str]:
    path = tmp_path / name
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path, report_store.sha256(path.read_bytes())


def test_the_apply_refuses_a_recorded_answer_edited_with_its_hash_and_tokens_recomputed(
    manager, sources, tmp_path, capsys
):
    """The hash is recomputed with the tool's own functions, so only the reviewed sections can
    show the edit: they still say what the human read, and the apply's plan says otherwise."""
    ids = _seed(manager)
    _report, payload, _sha = _dry_run(tmp_path, ids)
    [answer] = [a for a in payload["inputs"]["answers"] if a["work_id"] == str(ids["gale"])]
    answer["by_credit"][0]["sources"][wr.HARDCOVER]["record"]["description"] = "A description nobody reviewed."
    inputs = wr.parse_report(json.dumps(payload), verify_hash=False).inputs
    with manager.get_session() as session:
        operations = wr.build_plan(session, inputs).operations()
    payload["operations"] = [list(token) for token in operations]
    payload["plan_sha256"] = wr.plan_sha256(inputs, operations)
    payload["summary"]["operations"] = len(operations)
    edited, sha = _write(tmp_path, payload, "recomputed.json")
    wr.parse_report(edited.read_text(encoding="utf-8"))  # the hash check alone passes it
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(edited, sha) == 1
    assert "differ from what was reviewed" in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def test_the_apply_refuses_a_report_whose_shown_details_were_edited(manager, sources, tmp_path, capsys):
    ids = _seed(manager)
    _report, payload, _sha = _dry_run(tmp_path, ids)
    [gale] = [w for w in payload["works"] if w["work_id"] == str(ids["gale"])]
    gale["details"]["description"]["new"] = "A gentler blurb the reviewer liked."
    edited, sha = _write(tmp_path, payload, "display.json")
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(edited, sha) == 1
    assert "differ from what was reviewed" in capsys.readouterr().out
    assert _snapshot(manager.engine) == before


def test_a_twin_and_a_work_waiting_for_a_merge_are_left_alone_and_not_asked_about(manager, sources, tmp_path):
    ids = _seed(manager)
    with manager.get_session() as session:
        twin = Work(title=GALE, original_publication_year=2004)
        session.add(twin)
        session.flush()
        session.add(WorkContributor(work_id=twin.id, author_id=ids["ellison"], role="Author"))
        twin_id = twin.id
    with manager.engine.begin() as connection:
        connection.execute(
            text("INSERT INTO detected_duplicates (work_id_a, work_id_b, source) VALUES (:a, :b, 'test')"),
            {"a": ids["harbor"], "b": ids["almanac"]},
        )
    before = _snapshot(manager.engine)
    _report, payload, _sha = _dry_run(tmp_path, ids)
    gale, harbor = _section(payload, ids["gale"]), _section(payload, ids["harbor"])
    assert gale["class"] == wr.TWIN
    assert gale["twins"] == [{"work_id": str(twin_id), "title": GALE}]
    assert harbor["class"] == wr.PENDING_MERGE and harbor["pending_merge_with"] == [str(ids["almanac"])]
    assert all(token[0] == wr.LEAVE for token in payload["operations"])
    assert sources[0].asked == []
    assert _snapshot(manager.engine) == before


def test_the_queue_sends_nothing_before_the_apply_then_the_fills_and_after_them_the_deep_pass(
    manager, sources, queue, tmp_path, capsys
):
    ids = _seed(manager)
    report, _payload, sha = _dry_run(tmp_path, ids)
    argv = ["--queue", "--report", str(report), "--expect-report-sha256", sha]

    assert wr.main(argv) == 0
    assert queue.created == []
    out = capsys.readouterr().out
    assert "NOT QUEUED" in out and "already has an ISBN" in out and "deep-pass stamp" in out

    assert _apply(report, sha) == 0
    before = _snapshot(manager.engine)
    assert wr.main(argv) == 0
    assert _snapshot(manager.engine) == before, "the queue run only reads"
    urls = [task["http_request"]["url"] for task in queue.created]
    base = QUEUE_ENV["ENRICH_TARGET_BASE_URL"]
    gale_audio, gale_ebook = sorted([ids["gale_audio"], ids["gale_ebook"]], key=str)
    formats = {ids["gale_audio"]: "audiobook", ids["gale_ebook"]: "ebook"}
    assert urls == [
        f"{base}/internal/complete-edition/{ids['gale']}?format={formats[gale_audio]}",
        f"{base}/internal/complete-edition/{ids['gale']}?format={formats[gale_ebook]}",
        f"{base}/internal/enrich/{ids['gale']}",
    ]
    assert all(
        task["http_request"]["oidc_token"]["audience"] == QUEUE_ENV["ENRICH_OIDC_AUDIENCE"] for task in queue.created
    )
    # The first fill goes as the app's own task; the next one 30 s on; the deep pass 600 s after it.
    assert "schedule_time" not in queue.created[0]
    second, deep = queue.created[1]["schedule_time"], queue.created[2]["schedule_time"]
    assert (deep - second).total_seconds() == wr.DEFAULT_DEEP_DELAY


# --- second review of PR #328 ---------------------------------------------------------------------


def test_a_record_of_another_edition_is_left_alone_unless_the_works_file_accepts_it(manager, sources, tmp_path):
    ids = _seed(manager)
    hardcover = sources[0]
    record = dict(HARDCOVER_ANSWERS[(GALE, "Mara Ellison")])
    record["contributors"] = [
        {"name": "Mara Ellison", "role": "Author"},
        # Not "Illustrator": the seeded work already credits one, and a role the repaired
        # contributor links already carry is trusted, not a sign of another edition.
        {"name": "Kit Inkwell", "role": "Adapter"},
    ]
    hardcover.answers = {(GALE, "Mara Ellison"): record}
    before = _snapshot(manager.engine)
    _report, payload, _sha = _dry_run(tmp_path, ids)
    gale = _section(payload, ids["gale"])
    assert gale["class"] == wr.POSSIBLE_OTHER_EDITION
    assert "Adapter" in gale["other_edition_because"][0]
    assert payload["summary"]["by_class"][wr.POSSIBLE_OTHER_EDITION] == 1
    assert all(token[0] == wr.LEAVE for token in payload["operations"])

    works = tmp_path / "accepted.txt"
    works.write_text(f"{ids['gale']} {wr.ACCEPT_OTHER_EDITION}  # it IS the illustrated edition\n", encoding="utf-8")
    report = tmp_path / "accepted.json"
    argv = ["--works", str(works), "--checkpoint", str(tmp_path / "answers.jsonl"), "--report", str(report)]
    assert wr.main(argv) == 0
    accepted = json.loads(report.read_text(encoding="utf-8"))
    assert _section(accepted, ids["gale"])["class"] == wr.REBUILD
    assert accepted["inputs"]["accept_other_edition"] == [str(ids["gale"])]
    assert _snapshot(manager.engine) == before


def test_a_refusal_after_a_new_suggestion_names_the_work_and_the_field(manager, sources, tmp_path, capsys):
    ids = _seed(manager)
    report, _payload, sha = _dry_run(tmp_path, ids)
    with manager.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO suggestions (id, work_id, user_id, suggested_at, status) "
                "VALUES (gen_random_uuid(), :w, :u, now(), 'Dismissed')"
            ),
            {"w": ids["gale"], "u": DEFAULT_USER_ID},
        )
    before = _snapshot(manager.engine)
    capsys.readouterr()
    assert _apply(report, sha) == 1
    out = capsys.readouterr().out
    assert f"works[{ids['gale']}].kept.suggestions" in out
    assert "a new dry run with the same checkpoint makes no request" in out
    assert _snapshot(manager.engine) == before


def test_the_queue_skips_the_deep_pass_of_a_work_that_got_a_twin_after_the_apply(
    manager, sources, queue, tmp_path, capsys
):
    ids = _seed(manager)
    report, _payload, sha = _dry_run(tmp_path, ids)
    assert _apply(report, sha) == 0
    with manager.get_session() as session:
        twin = Work(title=GALE)
        session.add(twin)
        session.flush()
        session.add(WorkContributor(work_id=twin.id, author_id=ids["ellison"], role="Author"))
    capsys.readouterr()
    assert wr.main(["--queue", "--report", str(report), "--expect-report-sha256", sha]) == 0
    urls = [task["http_request"]["url"] for task in queue.created]
    assert len(urls) == 2 and all("/internal/complete-edition/" in url for url in urls)
    assert "has a twin now" in capsys.readouterr().out


def test_a_novel_stored_with_its_adaptation_s_comics_genres_is_left_alone_unless_accepted(manager, sources, tmp_path):
    ids = _seed(manager)
    with manager.engine.begin() as connection:
        connection.execute(
            text("UPDATE works SET genres = ARRAY['Comics Graphic Novels', 'Comics', 'Fantasy'] WHERE id = :w"),
            {"w": ids["gale"]},
        )
    record = dict(HARDCOVER_ANSWERS[(GALE, "Mara Ellison")])
    record["genres"] = {"Comics & Graphic Novels / Fantasy", "history"}
    sources[0].answers = {(GALE, "Mara Ellison"): record}
    before = _snapshot(manager.engine)
    _report, payload, _sha = _dry_run(tmp_path, ids)
    gale = _section(payload, ids["gale"])
    assert gale["class"] == wr.POSSIBLE_OTHER_EDITION
    assert any("comics genre" in why for why in gale["other_edition_because"])

    works = tmp_path / "accepted.txt"
    works.write_text(f"{ids['gale']} {wr.ACCEPT_OTHER_EDITION}\n", encoding="utf-8")
    report = tmp_path / "accepted.json"
    assert (
        wr.main(["--works", str(works), "--checkpoint", str(tmp_path / "answers.jsonl"), "--report", str(report)]) == 0
    )
    assert _section(json.loads(report.read_text(encoding="utf-8")), ids["gale"])["class"] == wr.REBUILD
    assert _snapshot(manager.engine) == before
