"""The re-scout tool with its reports in Cloud Storage, driven the way the Cloud Run jobs run it
(ADR-081): a dry run writes a stamped report to gs://, the owner copies it to the job's fixed
path and pins its SHA-256, the job's apply consumes exactly that file, the next run skips what
is done, and any other file at the fixed path is refused before a model call. Cloud Storage is
faked (`test/gcs_fakes.py`); the database and the CLI are real. Each test asserts on the scout
records, the tag links, the author profiles and the fake scout's call log, as the local-path
suite beside it does."""

from __future__ import annotations

import hashlib
import json
import re
import time

import pytest
from sqlalchemy import text

from agentic_librarian.etl import report_store
from agentic_librarian.etl import style_rescout as sr
from agentic_librarian.style_vocab import service
from test.gcs_fakes import FakeGcs
from test.integration import test_style_rescout_db as local_suite
from test.integration.test_style_rescout_db import BIG, _age_record, _apply, _link_counts, _plan, _records, _scoutable
from test.style_fakes import FakeScout

pytestmark = pytest.mark.db_integration

# The local-path suite's fixtures, by name: the same catalog, database and operator env.
manager = local_suite.manager
catalog = local_suite.catalog
_operator_env = local_suite._operator_env

BUCKET = "shelfwright-style-reports"
PLAN_URI = f"gs://{BUCKET}/style-rescout/plans/catalog-{{stamp}}.json"
APPROVED_URI = f"gs://{BUCKET}/style-rescout/approved/catalog.json"


@pytest.fixture
def gcs(monkeypatch) -> FakeGcs:
    fake = FakeGcs()
    monkeypatch.setattr(report_store, "gcs_client", lambda: fake)
    monkeypatch.delenv(sr.REPORT_SHA256_ENV, raising=False)
    monkeypatch.delenv(sr.ACCEPT_DATABASE_ENV, raising=False)
    return fake


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _split(uri: str) -> tuple[str, str]:
    bucket, _, name = uri.removeprefix("gs://").partition("/")
    return bucket, name


def _copy(gcs: FakeGcs, source: str, target: str) -> bytes:
    """`gcloud storage cp` between two objects: it overwrites the target."""
    gcs.objects[_split(target)] = gcs.objects[_split(source)]
    return gcs.objects[_split(target)]


def _keys(entities_or_ids) -> set[str]:
    return {f"{key.split(':')[0]}:{value}" for key, value in entities_or_ids.items()}


def test_plan_review_apply_reapply_and_drift_through_the_cli(tmp_path, monkeypatch, manager, catalog, gcs, capsys):
    monkeypatch.chdir(tmp_path)  # nothing may land on the job's ephemeral disk
    scoutable = _scoutable(catalog)

    # --- plan, straight to Cloud Storage ---
    assert sr.main(["--dry-run", "--report", PLAN_URI]) == 0
    out = capsys.readouterr().out
    assert len(gcs.objects) == 1
    (bucket, name), data = next(iter(gcs.objects.items()))
    assert bucket == BUCKET
    assert re.fullmatch(r"style-rescout/plans/catalog-\d{8}T\d{6}Z\.json", name)
    plan_uri = f"gs://{bucket}/{name}"
    payload = json.loads(data.decode("utf-8"))
    assert {f"{e['kind']}:{e['id']}" for e in payload["entities"]} == _keys(scoutable)
    assert f"Report written to: {plan_uri}" in out and f"Report SHA-256: {_sha(data)}" in out
    assert _records(manager) == {} and set(_link_counts(manager).values()) == {0}
    assert list(tmp_path.iterdir()) == []

    # --- review: the owner copies it to the job's fixed path and pins the printed SHA-256 ---
    _copy(gcs, plan_uri, APPROVED_URI)
    job_args = ["--apply", "--report", APPROVED_URI, "--require-report-sha256", *BIG]
    scout = FakeScout()

    # The setup script's placeholder: the job refuses until a report is approved.
    monkeypatch.setenv(sr.REPORT_SHA256_ENV, "unapproved")
    assert sr.main(job_args, scout_factory=lambda: scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "not a SHA-256" in capsys.readouterr().out
    # A pin wiped from the job's environment does not mean "apply whatever is there".
    monkeypatch.delenv(sr.REPORT_SHA256_ENV)
    assert sr.main(job_args, scout_factory=lambda: scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "no approved SHA-256 is set" in capsys.readouterr().out

    # --- the job's apply ---
    monkeypatch.setenv(sr.REPORT_SHA256_ENV, _sha(data))
    creates_before = [call for call in gcs.calls if call[0] == "create"]
    assert sr.main(job_args, scout_factory=lambda: scout) == 0
    out = capsys.readouterr().out
    records = _records(manager)
    assert set(records) == _keys(scoutable)
    assert {r["outcome"] for r in records.values()} == {"tagged"}
    assert {r["attempts"] for r in records.values()} == {1}
    assert sorted(scout.researched()) == sorted(
        ["First Book", "First Book", "Second Book", "Third Book", "Ann Author", "Bob Writer", "Ned Narrator"]
    )
    links = _link_counts(manager)
    assert links["work_style_tags"] == 3 * 7
    assert links["author_scouted_style_tags"] == 2 * 7
    assert links["narrator_style_tags"] == 6
    assert links["edition_style_tags"] == 2
    with manager.get_session() as session:
        for key in ("authors:Ann Author", "authors:Bob Writer"):
            stored = service.read_author_profiles(session, [catalog[key]])[catalog[key]]
            computed = service.compute_author_profile(session, catalog[key])
            assert stored == {field: tags for field, tags in computed.items() if tags}
    assert f"Report: {APPROVED_URI}  SHA-256 {_sha(data)}" in out
    assert "Scouted: 7" in out and "Nothing remains in this report." in out
    assert "Author profiles recomputed: 2" in out
    # Apply writes nothing back: the object is still exactly what was reviewed.
    assert [call for call in gcs.calls if call[0] == "create"] == creates_before
    assert gcs.objects[_split(APPROVED_URI)] == data
    assert list(tmp_path.iterdir()) == []

    # --- the next day's run of the same job: everything is done, nothing is scouted twice ---
    calls_before = len(scout.calls)
    assert sr.main(job_args, scout_factory=lambda: scout) == 0
    assert len(scout.calls) == calls_before
    assert _records(manager) == records and _link_counts(manager) == links
    assert "already done since the report: 7" in capsys.readouterr().out

    # --- drift: a new, self-consistent plan copied over the fixed path is not the approved one ---
    third = catalog["works:Third Book"]
    with manager.get_session() as session:
        session.execute(text("DELETE FROM work_style_tags WHERE work_id = :id"), {"id": third})
        session.execute(text("DELETE FROM style_scout_records WHERE work_id = :id"), {"id": third})
    assert sr.main(["--dry-run", "--report", PLAN_URI.replace("catalog-", "later-")]) == 0
    later = next(f"gs://{b}/{n}" for b, n in gcs.objects if "/later-" in n)
    assert json.loads(gcs.objects[_split(later)])["summary"]["entities"] == 1
    _copy(gcs, later, APPROVED_URI)
    capsys.readouterr()
    drifted = FakeScout()
    assert sr.main(job_args, scout_factory=lambda: drifted) == 1
    assert drifted.calls == []
    assert f"works:{third}" not in _records(manager)
    assert "the file changed since it was approved" in capsys.readouterr().out


@pytest.mark.parametrize("where", ["local", "gcs"])
def test_a_pinned_apply_refuses_an_edited_report_wherever_it_lives(tmp_path, manager, catalog, gcs, capsys, where):
    """A pin over the reviewed bytes refuses even a label edit, which the entity hash alone
    lets through, and it works the same for a local file and an object."""
    location = str(tmp_path / "r.json") if where == "local" else "gs://reports/r.json"
    assert sr.main(["--dry-run", "--report", location]) == 0
    data = report_store.read(location)
    edited = data.replace(b'"label": "First Book"', b'"label": "First Book (edited)"', 1)
    assert edited != data
    if where == "local":
        (tmp_path / "r.json").write_bytes(edited)
    else:
        gcs.objects[("reports", "r.json")] = edited

    scout = FakeScout()
    args = ["--apply", "--report", location, "--expect-report-sha256", _sha(data), *BIG]
    assert sr.main(args, scout_factory=lambda: scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "the file changed since it was approved" in capsys.readouterr().out

    args[args.index("--expect-report-sha256") + 1] = _sha(edited)
    assert sr.main(args, scout_factory=lambda: scout) == 0
    assert len(_records(manager)) == 7


@pytest.mark.parametrize("where", ["local", "gcs"])
def test_a_plan_never_overwrites_a_report_wherever_it_lives(tmp_path, manager, catalog, gcs, capsys, where):
    location = str(tmp_path / "r.json") if where == "local" else "gs://reports/r.json"
    assert sr.main(["--dry-run", "--report", location]) == 0
    before = report_store.read(location)
    assert sr.main(["--dry-run", "--report", location]) == 1
    scout = FakeScout()
    assert sr.main(["--sweep", "--report", location, *BIG], scout_factory=lambda: scout) == 1
    assert report_store.read(location) == before
    assert scout.calls == [] and _records(manager) == {}
    assert "already exists" in capsys.readouterr().out


def test_a_report_planned_through_the_proxy_applies_in_the_job_only_when_its_address_is_named(
    tmp_path, manager, catalog, gcs, capsys
):
    """An existing local report, uploaded for the job: the job reaches the same database
    through Cloud Run's socket, so the recorded addresses differ."""
    assert sr.main(["--dry-run", "--report", "gs://reports/r.json"]) == 0
    payload = json.loads(gcs.objects[("reports", "r.json")])
    payload["database"] = "localhost:5433/agentic_librarian"
    gcs.objects[("reports", "r.json")] = json.dumps(payload).encode("utf-8")
    capsys.readouterr()

    scout = FakeScout()
    assert _apply("gs://reports/r.json", scout) == 1
    assert scout.calls == [] and _records(manager) == {}
    assert "--accept-report-database 'localhost:5433/agentic_librarian'" in capsys.readouterr().out

    accept = ["--accept-report-database", "localhost:5433/agentic_librarian"]
    assert _apply("gs://reports/r.json", scout, *accept, *BIG) == 0
    assert len(_records(manager)) == 7
    assert "NOTE: the report was generated against localhost:5433/agentic_librarian" in capsys.readouterr().out


def test_the_pin_and_address_flags_belong_to_apply_only(tmp_path, manager, catalog, gcs, capsys):
    for extra in (["--expect-report-sha256", "a" * 64], ["--require-report-sha256"], ["--accept-report-database", "x"]):
        assert sr.main(["--dry-run", "--report", "gs://reports/r.json", *extra]) == 1
    assert gcs.objects == {} and "for --apply only" in capsys.readouterr().out
    assert _apply("gs://reports/{stamp}.json", FakeScout()) == 1
    assert "only for a plan's new report" in capsys.readouterr().out


def test_the_scheduled_sweep_writes_a_new_stamped_report_each_run(tmp_path, manager, catalog, gcs, capsys):
    sweep_uri = "gs://reports/style-rescout/sweep/sweep-{stamp}.json"
    _apply(_plan(tmp_path, "--only", "works", name="first.json"), FakeScout({"First Book": "thin"}))
    _age_record(manager, "work_id", catalog["works:First Book"], 200)

    scout = FakeScout()
    assert sr.main(["--sweep", "--report", sweep_uri, *BIG], scout_factory=lambda: scout) == 0
    assert scout.researched() == ["First Book"]
    names = [name for _, name in gcs.objects]
    assert len(names) == 1 and re.fullmatch(r"style-rescout/sweep/sweep-\d{8}T\d{6}Z\.json", names[0])
    planned = json.loads(gcs.objects[("reports", names[0])])["entities"]
    assert [(e["label"], e["reason"]) for e in planned] == [("First Book", "thin_due")]
    assert _records(manager)[f"works:{catalog['works:First Book']}"]["attempts"] == 2

    time.sleep(1.1)  # a new second, so the fixed arguments name a new report
    assert sr.main(["--sweep", "--report", sweep_uri, *BIG], scout_factory=lambda: scout) == 0
    assert len(gcs.objects) == 2
    assert scout.researched() == ["First Book"]  # nothing was due the second time
