"""The re-scout tool against real rows, driven the way the operator runs it (GH #72): a dry
run through the CLI entry point writes the report, `--apply --report <that file>` consumes
it, and running the same apply again continues or does nothing. The scout is a fake; no
model, search or embedding call is made. Every test asserts on the scout records, the tag
links, the blended profiles AND the scout's call log, so a subject scouted twice, or one
that should not have been scouted at all, fails."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy import create_engine, func, select, text

from agentic_librarian.db.models import (
    Author,
    AuthorScoutedStyleTag,
    AuthorStyleTag,
    Edition,
    EditionStyleTag,
    Narrator,
    NarratorStyleTag,
    StyleScoutRecord,
    StyleVocabularyTag,
    Work,
    WorkContributor,
    WorkStyleTag,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.etl import style_rescout as sr
from agentic_librarian.etl import style_rollback as rb
from agentic_librarian.style_vocab import pipeline, prompt_store, service
from agentic_librarian.style_vocab.pipeline import Subject
from agentic_librarian.style_vocab.vocabulary import Entity
from test.style_fakes import ApiError, FakeScout

pytestmark = pytest.mark.db_integration

BIG = ["--max-calls", "1000", "--max-grounded-calls", "1000", "--min-interval", "0"]


@pytest.fixture
def manager(db_url):
    m = DatabaseManager(db_url)
    yield m
    m.engine.dispose()


@pytest.fixture(autouse=True)
def _operator_env(monkeypatch, db_url):
    """The tool finds its database the way an operator's shell gives it: DATABASE_URL."""
    monkeypatch.setenv("DATABASE_URL", db_url)
    for name in ("STYLE_RESEARCH_MODEL", "STYLE_CLASSIFY_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def catalog(manager) -> dict[str, UUID]:
    """Three works by two authors, one audiobook edition with a narrator, one ebook
    edition, and three rows that can never be scouted: a work with no author, an author
    with no book and a narrator with no recording."""
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        ann, bob, idle = Author(name="Ann Author"), Author(name="Bob Writer"), Author(name="Idle Author")
        ned, unheard = Narrator(name="Ned Narrator"), Narrator(name="Unheard Narrator")
        session.add_all([ann, bob, idle, ned, unheard])
        works = {}
        for title, author, year in (("First Book", ann, 2012), ("Second Book", ann, 2026), ("Third Book", bob, 1999)):
            work = Work(title=title, original_publication_year=year)
            session.add(work)
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))
            works[title] = work
        orphan = Work(title="Authorless Book")
        session.add(orphan)
        session.flush()
        audio = Edition(work_id=works["First Book"].id, format="audiobook")
        audio.narrators.append(ned)
        ebook = Edition(work_id=works["Second Book"].id, format="ebook")
        session.add_all([audio, ebook])
        session.flush()
        ids = {
            "works:First Book": works["First Book"].id,
            "works:Second Book": works["Second Book"].id,
            "works:Third Book": works["Third Book"].id,
            "authors:Ann Author": ann.id,
            "authors:Bob Writer": bob.id,
            "editions:First Book": audio.id,
            "narrators:Ned Narrator": ned.id,
            "x:orphan_work": orphan.id,
            "x:idle_author": idle.id,
            "x:unheard_narrator": unheard.id,
            "x:ebook": ebook.id,
        }
    return ids


def _scoutable(catalog) -> dict[str, UUID]:
    return {key: value for key, value in catalog.items() if not key.startswith("x:")}


def _records(manager) -> dict[str, dict]:
    """Every scout record, keyed `kind:id`."""
    out = {}
    with manager.get_session() as session:
        for record in session.execute(select(StyleScoutRecord)).scalars():
            for kind, column in (
                ("works", "work_id"),
                ("authors", "author_id"),
                ("editions", "edition_id"),
                ("narrators", "narrator_id"),
            ):
                owner = getattr(record, column)
                if owner is not None:
                    out[f"{kind}:{owner}"] = {
                        "outcome": record.outcome,
                        "attempts": record.attempts,
                        "thin": record.thin,
                        "evidence": record.evidence_fields,
                        "memory": record.memory_fields,
                        "failure": record.last_failure_reason,
                        "scouted_at": record.scouted_at,
                        "prompts": record.prompt_versions,
                    }
    return out


def _link_counts(manager) -> dict[str, int]:
    with manager.get_session() as session:
        return {
            model.__tablename__: session.execute(select(func.count()).select_from(model)).scalar_one()
            for model in (WorkStyleTag, AuthorScoutedStyleTag, AuthorStyleTag, NarratorStyleTag, EditionStyleTag)
        }


def _plan(tmp_path, *args, name="report.json"):
    path = tmp_path / name
    assert sr.main(["--dry-run", "--report", str(path), *args]) == 0
    return path


def _apply(path, scout, *args):
    return sr.main(["--apply", "--report", str(path), *(args or BIG)], scout_factory=lambda: scout)


def test_dry_run_then_apply_then_apply_again(tmp_path, manager, catalog, capsys):
    scoutable = _scoutable(catalog)

    # --- dry run: lists every scoutable entity by id, scouts nothing, writes nothing ---
    path = _plan(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    listed = {f"{e['kind']}:{e['id']}": e["reason"] for e in payload["entities"]}
    assert listed == {f"{key.split(':')[0]}:{value}": "never_scouted" for key, value in scoutable.items()}
    assert payload["summary"]["by_kind"] == {"works": 3, "authors": 2, "editions": 1, "narrators": 1}
    assert payload["estimate"]["worst_case"]["calls"] == 7 * 8
    assert {e["label"] for e in payload["entities"]} >= {"First Book", "Ann Author", "Ned Narrator"}
    assert _records(manager) == {}
    assert set(_link_counts(manager).values()) == {0}
    out = capsys.readouterr().out
    assert "nothing was scouted" in out and "Entities selected: 7" in out
    assert payload["settings"]["prompt_versions"] == prompt_store.current_versions()
    assert "Prompt versions: classify v1" in out

    # --- apply exactly that report ---
    scout = FakeScout()
    assert _apply(path, scout) == 0
    records = _records(manager)
    assert set(records) == set(listed)
    assert {r["outcome"] for r in records.values()} == {"tagged"}
    assert {r["attempts"] for r in records.values()} == {1}
    assert sorted(scout.researched()) == sorted(
        ["First Book", "First Book", "Second Book", "Third Book", "Ann Author", "Bob Writer", "Ned Narrator"]
    )
    # Six evidence fields and one memory field on a work or author; the fake narrator has
    # five evidence fields and one from memory; the edition's two fields are both evidence.
    first = records[f"works:{catalog['works:First Book']}"]
    assert (first["evidence"], first["memory"], first["thin"]) == (6, 1, False)
    edition = records[f"editions:{catalog['editions:First Book']}"]
    assert (edition["evidence"], edition["memory"], edition["thin"]) == (2, 0, False)
    narrator = records[f"narrators:{catalog['narrators:Ned Narrator']}"]
    assert (narrator["evidence"], narrator["memory"]) == (5, 1)
    # Each record names the version of every prompt its scout sent (ADR-079); the fake's
    # edition probe declines, so the edition's memory classify was never sent.
    versions = prompt_store.versions
    assert first["prompts"] == versions(["research_work", "classify", "probe_work", "memory_classify"])
    assert edition["prompts"] == versions(["research_edition", "classify", "probe_edition"])
    assert narrator["prompts"] == versions(["research_narrator", "classify", "probe_narrator", "memory_classify"])
    author = records[f"authors:{catalog['authors:Ann Author']}"]
    assert author["prompts"] == versions(["research_author", "classify", "probe_author", "memory_classify"])
    links = _link_counts(manager)
    assert links["work_style_tags"] == 3 * 7
    assert links["author_scouted_style_tags"] == 2 * 7
    assert links["narrator_style_tags"] == 6
    assert links["edition_style_tags"] == 2
    # Blended profiles were recomputed for both authors and equal the read-only blend.
    with manager.get_session() as session:
        for name in ("authors:Ann Author", "authors:Bob Writer"):
            stored = service.read_author_profiles(session, [catalog[name]])[catalog[name]]
            computed = service.compute_author_profile(session, catalog[name])
            assert stored == {field: tags for field, tags in computed.items() if tags}
            assert stored["pacing"] == ["Brisk"]
    out = capsys.readouterr().out
    assert "Scouted: 7" in out and "Nothing remains in this report." in out
    assert "Author profiles recomputed: 2" in out
    work_v, edition_v = (prompt_store.load(name).version for name in ("research_work", "research_edition"))
    assert f"    research_work: v{work_v} 3\n" in out and f"    research_edition: v{edition_v} 1\n" in out

    # --- the same apply again: nothing is scouted twice, nothing changes ---
    before, calls_before = _records(manager), len(scout.calls)
    assert _apply(path, scout) == 0
    assert len(scout.calls) == calls_before
    assert _records(manager) == before
    assert _link_counts(manager) == links
    assert "already done since the report: 7" in capsys.readouterr().out


def test_never_selected_rows_stay_untouched(tmp_path, manager, catalog):
    path = _plan(tmp_path)
    _apply(path, FakeScout())
    records = _records(manager)
    for key in ("x:orphan_work", "x:idle_author", "x:unheard_narrator", "x:ebook"):
        assert not any(str(catalog[key]) in record_key for record_key in records)


def test_apply_stops_at_the_budget_and_the_next_run_continues(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path, "--only", "works", "authors")
    scout = FakeScout()
    # Each subject takes six calls. With 20: after two, 12 used + 8 worst case = 20 fits a
    # third; after three, 18 + 8 > 20.
    assert (
        _apply(
            path, scout, "--max-calls", "20", "--max-grounded-calls", "100", "--concurrency", "1", "--min-interval", "0"
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "STOPPED AT THE BUDGET" in out and "Remaining in this report: 2" in out
    assert len(_records(manager)) == 3
    assert len(scout.calls) == 18
    done_first = set(scout.researched())

    assert _apply(path, scout) == 0
    assert len(_records(manager)) == 5
    assert {r["attempts"] for r in _records(manager).values()} == {1}
    assert len(scout.researched()) == 5 and len(set(scout.researched())) == 5
    assert done_first < set(scout.researched())
    assert "Nothing remains in this report." in capsys.readouterr().out


def test_budgets_that_cannot_cover_one_subject_refuse_before_any_call(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    scout = FakeScout()
    assert _apply(path, scout, "--max-calls", "7", "--max-grounded-calls", "100") == 1
    assert _apply(path, scout, "--max-calls", "100", "--max-grounded-calls", "2") == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "REFUSED" in capsys.readouterr().out


def test_apply_without_budgets_is_refused(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    scout = FakeScout()
    assert sr.main(["--apply", "--report", str(path)], scout_factory=lambda: scout) == 1
    assert sr.main(["--apply", "--report", str(path), "--max-calls", "100"], scout_factory=lambda: scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "is required to apply" in capsys.readouterr().out


def test_a_rejected_key_stops_the_run_and_leaves_no_record_for_the_subject(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path, "--only", "works")
    order = [e["label"] for e in json.loads(path.read_text(encoding="utf-8"))["entities"]]
    broken = FakeScout({order[1]: ApiError(403, "API key not valid")})

    assert (
        _apply(
            path,
            broken,
            "--max-calls",
            "1000",
            "--max-grounded-calls",
            "1000",
            "--concurrency",
            "1",
            "--min-interval",
            "0",
        )
        == 2
    )
    out = capsys.readouterr().out
    assert "STOPPED EARLY - provider outage" in out and "Remaining in this report: 2" in out
    assert broken.researched() == order[:2]  # the third work was never tried
    records = _records(manager)
    assert len(records) == 1  # only the first work; the failed one has NO record

    healthy = FakeScout()
    assert _apply(path, healthy) == 0
    # The healthy apply runs two subjects at once (default concurrency), so which one
    # starts first is a thread race: compare the set, in either order.
    assert sorted(healthy.researched()) == sorted(order[1:])
    assert {r["outcome"] for r in _records(manager).values()} == {"tagged"}
    assert len(_records(manager)) == 3


def test_a_failed_research_call_is_noted_on_the_record_and_not_retried_by_the_same_report(
    tmp_path, manager, catalog, capsys
):
    path = _plan(tmp_path, "--only", "works")
    scout = FakeScout({"Second Book": ValueError("blocked response")})
    assert _apply(path, scout) == 0

    record = _records(manager)[f"works:{catalog['works:Second Book']}"]
    assert record["outcome"] == "not_enough_evidence"
    assert "blocked response" in record["failure"]
    assert (record["attempts"], record["thin"]) == (1, True)
    with manager.get_session() as session:
        assert service.entity_tags(session, Entity.WORK, catalog["works:Second Book"]) == {}
    assert "Failed (noted on the scout record): 1" in capsys.readouterr().out

    again = FakeScout()
    assert _apply(path, again) == 0
    assert again.calls == []


def test_an_edited_report_is_refused_and_nothing_is_scouted(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["entities"].pop()
    payload["summary"]["entities"] -= 1
    path.write_text(json.dumps(payload), encoding="utf-8")

    scout = FakeScout()
    assert _apply(path, scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "edited" in capsys.readouterr().out


def test_a_report_naming_an_entity_that_is_gone_skips_and_reports_it(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    with manager.get_session() as session:
        session.execute(text("DELETE FROM edition_narrators"))
        session.execute(text("DELETE FROM narrators WHERE id = :id"), {"id": catalog["narrators:Ned Narrator"]})
        # The audiobook becomes an ebook-less... a paperback: no longer something to scout.
        session.execute(
            text("UPDATE editions SET format = 'paperback' WHERE id = :id"), {"id": catalog["editions:First Book"]}
        )

    scout = FakeScout()
    assert _apply(path, scout) == 0
    out = capsys.readouterr().out
    assert "no longer exists or cannot be scouted: 2" in out
    assert f"missing: narrators:{catalog['narrators:Ned Narrator']}" in out
    assert f"missing: editions:{catalog['editions:First Book']}" in out
    assert "Ned Narrator" not in scout.researched()
    assert len(_records(manager)) == 5
    assert _link_counts(manager)["edition_style_tags"] == 0


def test_an_entity_scouted_by_live_enrichment_since_the_report_is_skipped(tmp_path, manager, catalog):
    path = _plan(tmp_path, "--only", "works")
    work_id = catalog["works:Third Book"]
    live = pipeline.scout_subject(
        FakeScout(), Subject(Entity.WORK, work_id, title="Third Book", authors=("Bob Writer",))
    )
    with manager.get_session() as session:
        service.store_scout(session, Entity.WORK, work_id, live.merged, live.evidence)

    scout = FakeScout()
    assert _apply(path, scout) == 0
    assert sorted(scout.researched()) == ["First Book", "Second Book"]
    assert _records(manager)[f"works:{work_id}"]["attempts"] == 1


def test_only_and_limit_and_explicit_ids(tmp_path, manager, catalog):
    limited = json.loads(_plan(tmp_path, "--limit", "3", name="a.json").read_text(encoding="utf-8"))
    assert [e["kind"] for e in limited["entities"]] == ["works", "authors", "editions"]

    ids_file = tmp_path / "ids.txt"
    ids_file.write_text(
        f"work:{catalog['works:Third Book']}\nnarrator:{catalog['narrators:Ned Narrator']}\n", encoding="utf-8"
    )
    explicit = json.loads(_plan(tmp_path, "--ids", str(ids_file), name="b.json").read_text(encoding="utf-8"))
    assert {(e["kind"], e["id"], e["reason"]) for e in explicit["entities"]} == {
        ("works", str(catalog["works:Third Book"]), "explicit"),
        ("narrators", str(catalog["narrators:Ned Narrator"]), "explicit"),
    }

    ids_file.write_text(f"work:{catalog['x:orphan_work']}\n", encoding="utf-8")
    assert sr.main(["--dry-run", "--report", str(tmp_path / "c.json"), "--ids", str(ids_file)]) == 1
    assert not (tmp_path / "c.json").exists()


def test_a_report_made_against_another_database_is_refused(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["database"] = "elsewhere:5432/another"
    path.write_text(json.dumps(payload), encoding="utf-8")

    scout = FakeScout()
    assert _apply(path, scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "generated against elsewhere:5432/another" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [["--ids", "IDS"], ["--reasons", "never_scouted"]])
def test_the_sweep_takes_only_what_is_due(tmp_path, manager, catalog, capsys, extra):
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text(f"work:{catalog['works:Third Book']}\n", encoding="utf-8")
    extra = [str(ids_file) if arg == "IDS" else arg for arg in extra]
    scout = FakeScout()
    report = tmp_path / "sweep.json"
    assert sr.main(["--sweep", "--report", str(report), *extra, *BIG], scout_factory=lambda: scout) == 1
    assert scout.calls == [] and not report.exists() and _records(manager) == {}
    assert "--sweep selects only what is due" in capsys.readouterr().out


def _set_record(manager, column: str, owner: UUID, *, thin: bool, prompt_versions: dict | None) -> None:
    with manager.get_session() as session:
        session.execute(
            text(
                f"UPDATE style_scout_records SET thin = :thin, prompt_versions = CAST(:versions AS jsonb) "
                f"WHERE {column} = :owner"
            ),
            {
                "thin": thin,
                "versions": None if prompt_versions is None else json.dumps(prompt_versions),
                "owner": owner,
            },
        )


def test_thin_older_prompt_plans_only_thin_narrators_and_editions_scouted_with_an_older_prompt(
    tmp_path, manager, catalog
):
    """The targeting for a re-scout after the narrator and edition prompts change (GH #214):
    `--only narrators editions --reasons thin_older_prompt`. Everything was scouted moments
    ago, so no thin interval has passed. The edition is thin with research v1: planned. The
    narrator is thin but already on this checkout's version: not planned. A thin work on v1
    is outside --only. After the apply the edition names the current version, so a second
    plan lists nothing."""
    first = _plan(tmp_path, name="first.json")
    _apply(first, FakeScout())
    current = sr.current_research_versions()
    _set_record(
        manager, "edition_id", catalog["editions:First Book"], thin=True, prompt_versions={"research_edition": 1}
    )
    _set_record(
        manager,
        "narrator_id",
        catalog["narrators:Ned Narrator"],
        thin=True,
        prompt_versions={"research_narrator": current["narrators"]},
    )
    _set_record(manager, "work_id", catalog["works:Third Book"], thin=True, prompt_versions=None)

    args = ("--only", "narrators", "editions", "--reasons", "thin_older_prompt")
    report = json.loads(_plan(tmp_path, *args, name="targeted.json").read_text(encoding="utf-8"))
    assert [(e["kind"], e["id"], e["reason"]) for e in report["entities"]] == [
        ("editions", str(catalog["editions:First Book"]), "thin_older_prompt")
    ]
    assert report["selection"]["reasons"] == ["thin_older_prompt"]
    assert report["summary"]["by_reason"]["thin_older_prompt"] == 1

    scout = FakeScout()
    assert _apply(tmp_path / "targeted.json", scout) == 0
    assert scout.researched() == ["First Book"]
    edition = _records(manager)[f"editions:{catalog['editions:First Book']}"]
    assert edition["prompts"]["research_edition"] == current["editions"]
    assert edition["attempts"] == 2

    again = json.loads(_plan(tmp_path, *args, name="again.json").read_text(encoding="utf-8"))
    assert again["entities"] == []


def test_a_report_is_never_overwritten(tmp_path, manager, catalog, capsys):
    path = _plan(tmp_path)
    before = path.read_text(encoding="utf-8")
    assert sr.main(["--dry-run", "--report", str(path)]) == 1
    assert path.read_text(encoding="utf-8") == before
    assert "already exists" in capsys.readouterr().out


def test_a_second_apply_is_refused_while_one_is_running(tmp_path, manager, catalog, db_url, capsys):
    path = _plan(tmp_path)
    engine = create_engine(db_url)
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as other:
            assert other.execute(sr.APPLY_LOCK, {"namespace": sr.APPLY_LOCK_NAMESPACE}).scalar() is True
            scout = FakeScout()
            assert _apply(path, scout) == 1
            assert scout.calls == [] and _records(manager) == {}
            assert "another style re-scout apply is running" in capsys.readouterr().out
            # A connection handed back to a pool keeps a session-level lock, so the
            # "first operator" ends the way the tool does: by discarding it.
            other.invalidate()
        # The first operator's connection is gone: the lock went with it.
        assert _apply(path, FakeScout()) == 0
    finally:
        engine.dispose()


def _age_record(manager, column: str, owner: UUID, days: int, **changes) -> None:
    then = datetime.now(UTC) - timedelta(days=days)
    assignments = ", ".join(f"{name} = :{name}" for name in changes)
    with manager.get_session() as session:
        session.execute(
            text(
                f"UPDATE style_scout_records SET scouted_at = :then{', ' + assignments if assignments else ''} WHERE {column} = :owner"
            ),
            {"then": then, "owner": owner, **changes},
        )


def test_the_thin_sweep_rescouts_only_what_is_due(tmp_path, manager, catalog, capsys):
    """First Book (2012) is thin and was scouted 200 days ago: due. Second Book (this year)
    is thin, 40 days ago: due on the recent-work interval. Third Book (1999) is thin, 40
    days ago: not due for another 140 days. The authors are tagged and not thin: never due."""
    first = _plan(tmp_path, "--only", "works", "authors", name="first.json")
    _apply(first, FakeScout({"First Book": "thin", "Second Book": "thin", "Third Book": "thin"}))
    assert {r["thin"] for key, r in _records(manager).items() if key.startswith("works:")} == {True}
    _age_record(manager, "work_id", catalog["works:First Book"], 200)
    _age_record(manager, "work_id", catalog["works:Second Book"], 40)
    _age_record(manager, "work_id", catalog["works:Third Book"], 40)
    _age_record(manager, "author_id", catalog["authors:Ann Author"], 400)
    capsys.readouterr()

    scout = FakeScout()
    sweep = tmp_path / "sweep.json"
    assert (
        sr.main(["--sweep", "--report", str(sweep), "--only", "works", "authors", *BIG], scout_factory=lambda: scout)
        == 0
    )

    planned = {(e["label"], e["reason"]) for e in json.loads(sweep.read_text(encoding="utf-8"))["entities"]}
    assert planned == {("First Book", "thin_due"), ("Second Book", "thin_due")}
    assert sorted(scout.researched()) == ["First Book", "Second Book"]
    records = _records(manager)
    assert records[f"works:{catalog['works:First Book']}"] | {"scouted_at": None} == {
        "outcome": "tagged",
        "attempts": 2,
        "thin": False,
        "evidence": 6,
        "memory": 1,
        "failure": None,
        "scouted_at": None,
        "prompts": prompt_store.versions(["research_work", "classify", "probe_work", "memory_classify"]),
    }
    assert records[f"works:{catalog['works:Third Book']}"]["attempts"] == 1
    assert "Scouted: 2" in capsys.readouterr().out

    # Nothing is due now.
    idle = FakeScout()
    assert sr.main(["--sweep", "--report", str(tmp_path / "again.json"), *BIG], scout_factory=lambda: idle) == 0
    assert idle.calls == []


def test_a_failed_search_is_due_after_the_short_interval_and_a_rescout_keeps_earlier_tags(
    tmp_path, manager, catalog, capsys
):
    first = _plan(tmp_path, "--only", "works", name="first.json")
    capsys.readouterr()
    _apply(first, FakeScout({"Third Book": "no_search"}))
    key = f"works:{catalog['works:Third Book']}"
    assert _records(manager)[key]["outcome"] == "not_enough_evidence"
    # The missed searches are reported, per entity and in the summary, and nothing else missed.
    out = capsys.readouterr().out
    assert (
        f"{key}  not_enough_evidence  missed search: call 1 record absent, lines, 0 redirect links; "
        "call 2 record absent, lines, 0 redirect links; call 3 record absent, lines, 0 redirect links"
    ) in out
    assert out.count("missed search: call") == 1
    assert (
        "  works: 3 missed calls in 1 entities; record absent 3, empty 0, unreported 0; "
        "with redirect links 0; answers lines 3"
    ) in out

    # Three days later it is not due; eight days later it is.
    _age_record(manager, "work_id", catalog["works:Third Book"], 3)
    early = json.loads(_plan(tmp_path, "--reasons", "failed_due", name="early.json").read_text(encoding="utf-8"))
    assert early["entities"] == []
    _age_record(manager, "work_id", catalog["works:Third Book"], 8)
    due = _plan(tmp_path, "--reasons", "failed_due", name="due.json")
    assert [(e["label"], e["reason"]) for e in json.loads(due.read_text(encoding="utf-8"))["entities"]] == [
        ("Third Book", "failed_due")
    ]
    _apply(due, FakeScout())
    assert _records(manager)[key] | {"scouted_at": None} == {
        "outcome": "tagged",
        "attempts": 2,
        "thin": False,
        "evidence": 6,
        "memory": 1,
        "failure": None,
        "scouted_at": None,
        "prompts": prompt_store.versions(["research_work", "classify", "probe_work", "memory_classify"]),
    }

    # A later re-scout that finds nothing keeps the tags and notes the failed attempt.
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text(f"works:{catalog['works:Third Book']}\n", encoding="utf-8")
    links_before = _link_counts(manager)
    _apply(_plan(tmp_path, "--ids", str(ids_file), name="explicit.json"), FakeScout({"Third Book": "not_verified"}))
    after = _records(manager)[key]
    assert (after["outcome"], after["attempts"], after["failure"]) == ("tagged", 3, "not verified")
    # The kept tags keep the versions that produced them, not the failed attempt's.
    assert after["prompts"] == prompt_store.versions(["research_work", "classify", "probe_work", "memory_classify"])
    assert _link_counts(manager) == links_before

    # Its tags stand and are not thin, so no later plan picks it up on the strength of that
    # failed attempt, however long ago it was (weekly re-scouts of a book that has no more
    # reviews to find would be paid for forever).
    with manager.get_session() as session:
        session.execute(
            text("UPDATE style_scout_records SET last_failed_at = :then WHERE work_id = :owner"),
            {"then": datetime.now(UTC) - timedelta(days=30), "owner": catalog["works:Third Book"]},
        )
    later = json.loads(_plan(tmp_path, "--only", "works", name="later.json").read_text(encoding="utf-8"))
    assert str(catalog["works:Third Book"]) not in {e["id"] for e in later["entities"]}


def test_a_new_proposed_tag_is_created_and_counted(tmp_path, manager, catalog, capsys):
    class Proposing(FakeScout):
        def classify_style_evidence(self, entity, note, vocabulary=None):
            tags = super().classify_style_evidence(entity, note)
            if entity is Entity.WORK:
                tags = {**tags, "tone": ["Dark", "Windswept"]}
            return tags

    path = _plan(tmp_path, "--only", "works")
    assert _apply(path, Proposing()) == 0
    with manager.get_session() as session:
        proposed = session.execute(
            select(StyleVocabularyTag.name, StyleVocabularyTag.status).where(StyleVocabularyTag.name == "Windswept")
        ).all()
        assert proposed == [("Windswept", "proposed")]
        visible = service.entity_tags(session, Entity.WORK, catalog["works:First Book"])
        assert [t.name for t in visible["tone"]] == ["Dark"]
    out = capsys.readouterr().out
    assert "proposed tags created 1" in out
    assert "proposed tags awaiting a decision: 1" in out


# --- rollback (etl/style_rollback.py) -----------------------------------------------------------------


def _rollback(*args) -> int:
    return rb.main(list(args))


def _window() -> tuple[str, str]:
    now = datetime.now(UTC)
    return (now - timedelta(days=1)).isoformat(), (now + timedelta(days=1)).isoformat()


def test_rollback_clears_exactly_the_reviewed_window_and_refuses_drift(tmp_path, manager, catalog, capsys):
    """Dry run -> edited report refused -> a scout lands in the window after the report
    (refused, nothing changed) -> fresh dry run -> apply -> applying it again is refused."""
    assert _apply(_plan(tmp_path, "--only", "works", "authors"), FakeScout()) == 0
    # An older batch: First Book and Ann were scouted ten days ago.
    _age_record(manager, "work_id", catalog["works:First Book"], 10)
    _age_record(manager, "author_id", catalog["authors:Ann Author"], 10)
    since, until = _window()

    first = tmp_path / "rollback-1.json"
    assert _rollback("--report", str(first), "--since", since, "--until", until) == 0
    listed = {(e["kind"], e["id"]) for e in json.loads(first.read_text(encoding="utf-8"))["entities"]}
    assert listed == {
        ("works", str(catalog["works:Second Book"])),
        ("works", str(catalog["works:Third Book"])),
        ("authors", str(catalog["authors:Bob Writer"])),
    }

    edited = tmp_path / "rollback-edited.json"
    payload = json.loads(first.read_text(encoding="utf-8"))
    payload["entities"].pop()
    edited.write_text(json.dumps(payload), encoding="utf-8")
    records_before, links_before = _records(manager), _link_counts(manager)
    assert _rollback("--apply", "--report", str(edited)) == 1
    assert "edited" in capsys.readouterr().out
    assert (_records(manager), _link_counts(manager)) == (records_before, links_before)

    # Live enrichment re-scouts First Book now: it moves into the window the operator reviewed.
    work_id = catalog["works:First Book"]
    live = pipeline.scout_subject(
        FakeScout(), Subject(Entity.WORK, work_id, title="First Book", authors=("Ann Author",))
    )
    with manager.get_session() as session:
        service.store_scout(session, Entity.WORK, work_id, live.merged, live.evidence)
    records_before, links_before = _records(manager), _link_counts(manager)
    assert _rollback("--apply", "--report", str(first)) == 1
    assert f"now in the window, not in the report: works:{work_id}" in capsys.readouterr().out
    assert (_records(manager), _link_counts(manager)) == (records_before, links_before)

    second = tmp_path / "rollback-2.json"
    assert _rollback("--report", str(second), "--since", since, "--until", until) == 0
    assert _rollback("--apply", "--report", str(second)) == 0
    assert "Rolled back 4 entities" in capsys.readouterr().out

    ann, bob = catalog["authors:Ann Author"], catalog["authors:Bob Writer"]
    assert set(_records(manager)) == {f"authors:{ann}"}
    links = _link_counts(manager)
    assert (links["work_style_tags"], links["author_scouted_style_tags"]) == (0, 7)
    with manager.get_session() as session:
        # Ann's blend is her scouted profile alone now; Bob has nothing left to blend.
        profiles = service.read_author_profiles(session, [ann, bob])
        assert profiles[ann] == {f: t for f, t in service.compute_author_profile(session, ann).items() if t}
        assert bob not in profiles
        assert service.entity_tags(session, Entity.WORK, catalog["works:Second Book"]) == {}

    # The same report again: the window is empty now, which is drift from what was reviewed.
    after = (_records(manager), _link_counts(manager))
    assert _rollback("--apply", "--report", str(second)) == 1
    assert (_records(manager), _link_counts(manager)) == after


def test_rollback_refuses_a_report_made_against_another_database(tmp_path, manager, catalog, capsys):
    assert _apply(_plan(tmp_path, "--only", "works"), FakeScout()) == 0
    report = tmp_path / "rollback.json"
    since, until = _window()
    assert _rollback("--report", str(report), "--since", since, "--until", until) == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    payload["database"] = "elsewhere:5432/another"
    report.write_text(json.dumps(payload), encoding="utf-8")
    before = (_records(manager), _link_counts(manager))

    assert _rollback("--apply", "--report", str(report)) == 1
    assert "made against elsewhere:5432/another" in capsys.readouterr().out
    assert (_records(manager), _link_counts(manager)) == before


def test_rollback_does_not_delete_a_scout_stored_while_it_waited_for_the_lock(
    tmp_path, manager, catalog, db_url, capsys
):
    """Codex on #208: a live store holding a listed entity's lock commits a newer scout,
    outside the window, while the apply waits for that lock. Checked before locking, the
    old record matched the report and the delete then removed the newer scout."""
    assert _apply(_plan(tmp_path, "--only", "works"), FakeScout()) == 0
    work_id = catalog["works:First Book"]
    _age_record(manager, "work_id", work_id, 1)
    now = datetime.now(UTC)
    since, until = (now - timedelta(days=3)).isoformat(), (now - timedelta(hours=1)).isoformat()
    report = tmp_path / "rollback.json"
    assert _rollback("--report", str(report), "--since", since, "--until", until) == 0
    assert [e["id"] for e in json.loads(report.read_text(encoding="utf-8"))["entities"]] == [str(work_id)]

    live = pipeline.scout_subject(
        FakeScout(), Subject(Entity.WORK, work_id, title="First Book", authors=("Ann Author",))
    )
    outcome: list[int] = []
    rollback = threading.Thread(target=lambda: outcome.append(_rollback("--apply", "--report", str(report))))
    engine = create_engine(db_url)
    try:
        with manager.get_session() as session:
            service.store_scout(session, Entity.WORK, work_id, live.merged, live.evidence)
            rollback.start()
            with engine.connect() as probe:
                deadline = time.monotonic() + 15
                while not probe.execute(
                    text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
                ).scalar():
                    assert time.monotonic() < deadline, "the rollback never waited for the entity's lock"
                    time.sleep(0.05)
        # The live store has committed; the rollback holds the lock now.
        rollback.join(timeout=30)
    finally:
        engine.dispose()

    assert outcome == [1]
    assert f"in the report, no longer in the window: works:{work_id}" in capsys.readouterr().out
    stored = _records(manager)[f"works:{work_id}"]
    assert stored["scouted_at"] >= datetime.fromisoformat(until)
    with manager.get_session() as session:
        assert service.entity_tags(session, Entity.WORK, work_id) != {}


def test_rollback_refuses_while_a_rescout_apply_runs(tmp_path, manager, catalog, db_url, capsys):
    assert _apply(_plan(tmp_path, "--only", "works"), FakeScout()) == 0
    report = tmp_path / "rollback.json"
    since, until = _window()
    assert _rollback("--report", str(report), "--since", since, "--until", until) == 0
    before = (_records(manager), _link_counts(manager))
    engine = create_engine(db_url)
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as other:
            assert other.execute(sr.APPLY_LOCK, {"namespace": sr.APPLY_LOCK_NAMESPACE}).scalar() is True
            assert _rollback("--apply", "--report", str(report)) == 1
            assert "re-scout apply is running" in capsys.readouterr().out
            other.invalidate()
    finally:
        engine.dispose()
    assert (_records(manager), _link_counts(manager)) == before
