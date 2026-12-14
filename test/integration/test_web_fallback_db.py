"""GH #201 part 3, end to end at the database: the fast pass's web-search fallback.

`enrich_fast` runs for real against Postgres, with a fake catalog tier (which names it knows)
and a fake web search (what it reports). Each branch asserts every row the pass can write:
works (with the marker), editions, authors, contributor links and the search log.

Also: the migration from the revision before it and back, the fast pass and an entity load
against the schema before it (CLAUDE.md rule 11), and the deep pass's handling of an empty
pass on a web-identified work."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from agentic_librarian.api import internal as internal_mod
from agentic_librarian.api import main as api_main
from agentic_librarian.db.models import Work
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.enrichment import web_fallback as wf
from agentic_librarian.scouts import web_identify as wi
from alembic import command

pytestmark = pytest.mark.db_integration

TYPED = ("Projct Hail Mery", "Andy Wier")
FOUND = ("Project Hail Mary", "Andy Weir")
NOTE = "Project Hail Mary is a 2021 science fiction novel by Andy Weir.\nVERIFIED: true"
EXTRACTION = (
    '{"found": true, "title": "Project Hail Mary", "author": "Andy Weir", "first_published_year": 2021, '
    '"genres": ["Science Fiction"], "description": "An astronaut wakes alone on a ship."}'
)
CATALOG_RECORD = {
    "title": "Project Hail Mary",
    "contributors": [{"name": "Andy Weir", "role": "Author"}],
    "isbn_13": "9780593135204",
    "page_count": 496,
    "description": "From the catalog.",
    "genres": ["fiction"],
    "moods": [],
    "original_publication_year": 2021,
    "source_priority": ["HardcoverScout"],
}


def _evidence(domains=("goodreads.com", "penguinrandomhouse.com")) -> wi.WebEvidence:
    return wi.WebEvidence(
        text=NOTE,
        queries=("Projct Hail Mery Andy Wier book",),
        sources=tuple(wi.WebSource(None, d) for d in domains),
        record="present",
    )


class Searcher:
    def __init__(self, evidence: wi.WebEvidence | None = None, extraction: str = EXTRACTION):
        self.evidence = evidence or _evidence()
        self.extraction = extraction
        self.calls = 0

    def search(self, prompt):
        self.calls += 1
        return self.evidence

    def extract(self, prompt):
        return self.extraction


class Catalog:
    """The fast tier: answers only for the (title, author) pairs it knows."""

    def __init__(self, known: dict | None = None):
        self.known = known or {}
        self.asked: list[tuple[str, str]] = []

    def enrich(self, title, author, format="ebook", **kwargs):
        self.asked.append((title, author))
        return dict(self.known.get((title, author), {}))


@pytest.fixture
def db(db_url, monkeypatch):
    manager = DatabaseManager(db_url)
    monkeypatch.setattr(two_phase, "db_manager", manager)
    monkeypatch.setattr(wf.budgets, "db_manager", manager)  # the real governor, on the test DB
    monkeypatch.setenv(wf.MODE_ENV, "on")
    monkeypatch.delenv(wf.CAP_ENV, raising=False)
    yield manager
    manager.engine.dispose()


@pytest.fixture
def engine(db_url):
    eng = create_engine(db_url)
    yield eng
    eng.dispose()


def _wire(monkeypatch, catalog: Catalog, searcher: Searcher) -> None:
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: catalog)
    monkeypatch.setattr(wf, "default_searcher", lambda: searcher)


def _state(engine) -> dict:
    """Every row the fast pass can write, column-explicit."""
    with engine.connect() as c:
        return {
            "works": [
                tuple(r)
                for r in c.execute(
                    text(
                        "SELECT id, title, description, genres, original_publication_year, metadata_source "
                        "FROM works ORDER BY title"
                    )
                )
            ],
            "editions": [
                tuple(r)
                for r in c.execute(text("SELECT work_id, format, isbn_13, page_count FROM editions ORDER BY work_id"))
            ],
            "authors": [r[0] for r in c.execute(text("SELECT name FROM authors ORDER BY name"))],
            "contributors": [
                tuple(r)
                for r in c.execute(
                    text(
                        "SELECT wc.work_id, a.name, wc.role FROM work_contributors wc "
                        "JOIN authors a ON a.id = wc.author_id ORDER BY a.name"
                    )
                )
            ],
            "searches": [
                tuple(r)
                for r in c.execute(text("SELECT outcome, work_id FROM web_fallback_searches ORDER BY searched_at"))
            ],
        }


# --- the four branches --------------------------------------------------------------------------------


def test_spelling_fix_retries_the_catalog_with_the_found_names_and_stores_a_normal_book(db, engine, monkeypatch):
    catalog = Catalog({FOUND: CATALOG_RECORD})
    searcher = Searcher(evidence=_evidence(domains=()))  # not verified: the catalog does the verifying
    _wire(monkeypatch, catalog, searcher)

    work_id, created = two_phase.enrich_fast(*TYPED, "ebook")

    assert created is True
    assert catalog.asked == [TYPED, FOUND]
    assert _state(engine) == {
        "works": [(work_id, "Project Hail Mary", "From the catalog.", ["Fiction"], 2021, None)],
        "editions": [(work_id, "ebook", "9780593135204", 496)],
        "authors": ["Andy Weir"],
        "contributors": [(work_id, "Andy Weir", "Author")],
        "searches": [("corrected", work_id)],
    }


def test_spelling_fix_to_a_book_already_in_the_catalog_returns_it(db, engine, monkeypatch):
    catalog = Catalog({FOUND: CATALOG_RECORD})
    _wire(monkeypatch, catalog, Searcher())
    existing_id, _ = two_phase.enrich_fast(*FOUND, "ebook")
    before = _state(engine)
    catalog.asked.clear()

    assert two_phase.enrich_fast(*TYPED, "ebook") == (existing_id, False)

    assert catalog.asked == [TYPED]
    after = _state(engine)
    assert after["searches"] == [("existing", existing_id)]
    assert {k: v for k, v in after.items() if k != "searches"} == {k: v for k, v in before.items() if k != "searches"}


def test_verified_indie_book_is_created_from_the_web_record_and_marked(db, engine, monkeypatch):
    catalog = Catalog()
    searcher = Searcher()
    _wire(monkeypatch, catalog, searcher)

    work_id, created = two_phase.enrich_fast(*TYPED, "ebook")

    assert created is True and searcher.calls == 1
    assert catalog.asked == [TYPED, FOUND]
    assert _state(engine) == {
        "works": [
            (
                work_id,
                "Project Hail Mary",
                "An astronaut wakes alone on a ship.",
                ["Science Fiction"],
                2021,
                "web_search",
            )
        ],
        "editions": [(work_id, "ebook", None, None)],  # never an ISBN or page count from the web
        "authors": ["Andy Weir"],
        "contributors": [(work_id, "Andy Weir", "Author")],
        "searches": [("created", work_id)],
    }


def test_too_little_evidence_is_not_found_and_writes_only_the_search(db, engine, monkeypatch):
    _wire(monkeypatch, Catalog(), Searcher(evidence=_evidence(domains=("reddit.com",))))

    assert two_phase.enrich_fast(*TYPED, "ebook") is None

    assert _state(engine) == {
        "works": [],
        "editions": [],
        "authors": [],
        "contributors": [],
        "searches": [("insufficient", None)],
    }


def _log_searches(engine, count: int, when: datetime) -> None:
    with engine.begin() as c:
        for _ in range(count):
            c.execute(
                text(
                    "INSERT INTO web_fallback_searches (id, searched_at, outcome) VALUES (:id, :at, 'not_identified')"
                ),
                {"id": uuid4(), "at": when},
            )


def test_cap_reached_is_not_found_and_searches_nothing(db, engine, monkeypatch):
    monkeypatch.setenv(wf.CAP_ENV, "3")
    _log_searches(engine, 3, datetime.now(UTC))
    searcher = Searcher()
    _wire(monkeypatch, Catalog(), searcher)

    assert two_phase.enrich_fast(*TYPED, "ebook") is None

    assert searcher.calls == 0
    state = _state(engine)
    assert state["searches"] == [("not_identified", None)] * 3
    assert (state["works"], state["authors"]) == ([], [])


def test_yesterdays_searches_do_not_count_against_today(db, engine, monkeypatch):
    monkeypatch.setenv(wf.CAP_ENV, "3")
    _log_searches(engine, 3, datetime.now(UTC) - timedelta(days=1))
    searcher = Searcher()
    _wire(monkeypatch, Catalog(), searcher)

    work_id, _created = two_phase.enrich_fast(*TYPED, "ebook")

    assert searcher.calls == 1
    assert _state(engine)["searches"][-1] == ("created", work_id)


def test_switched_off_is_not_found_as_before(db, engine, monkeypatch):
    monkeypatch.setenv(wf.MODE_ENV, "off")
    searcher = Searcher()
    _wire(monkeypatch, Catalog(), searcher)

    assert two_phase.enrich_fast(*TYPED, "ebook") is None

    assert searcher.calls == 0
    assert _state(engine) == {"works": [], "editions": [], "authors": [], "contributors": [], "searches": []}


def test_a_catalog_hit_never_reaches_the_web(db, engine, monkeypatch):
    searcher = Searcher()
    _wire(monkeypatch, Catalog({TYPED: {**CATALOG_RECORD, "title": TYPED[0]}}), searcher)

    work_id, created = two_phase.enrich_fast(*TYPED, "ebook")

    assert created is True and searcher.calls == 0
    assert _state(engine)["searches"] == []


# --- one retry when the provider records no search (live trial 2026-12-13) -----------------------------

UNRECORDED = wi.WebEvidence(text="From memory: a novel.\nVERIFIED: true", queries=(), sources=(), record="absent")


class SequenceSearcher(Searcher):
    def __init__(self, *evidence: wi.WebEvidence):
        super().__init__()
        self.queue = list(evidence)

    def search(self, prompt):
        self.calls += 1
        return self.queue.pop(0)


def test_miss_then_hit_creates_the_book_on_the_retrys_slot(db, engine, monkeypatch):
    searcher = SequenceSearcher(UNRECORDED, _evidence())
    _wire(monkeypatch, Catalog(), searcher)

    work_id, created = two_phase.enrich_fast(*TYPED, "ebook")

    assert created is True and searcher.calls == 2
    state = _state(engine)
    assert state["searches"] == [("retried", None), ("created", work_id)]
    assert [w[5] for w in state["works"]] == ["web_search"]


def test_miss_then_miss_is_not_found_and_uses_two_cap_slots(db, engine, monkeypatch):
    searcher = SequenceSearcher(UNRECORDED, UNRECORDED)
    _wire(monkeypatch, Catalog(), searcher)

    assert two_phase.enrich_fast(*TYPED, "ebook") is None

    assert searcher.calls == 2
    assert _state(engine) == {
        "works": [],
        "editions": [],
        "authors": [],
        "contributors": [],
        "searches": [("retried", None), ("not_identified", None)],
    }


def test_no_retry_on_the_last_slot_of_the_day(db, engine, monkeypatch):
    monkeypatch.setenv(wf.CAP_ENV, "3")
    _log_searches(engine, 2, datetime.now(UTC))
    searcher = SequenceSearcher(UNRECORDED, _evidence())
    _wire(monkeypatch, Catalog(), searcher)

    assert two_phase.enrich_fast(*TYPED, "ebook") is None

    assert searcher.calls == 1
    assert _state(engine)["searches"] == [("not_identified", None)] * 3


# --- the deep pass ------------------------------------------------------------------------------------


def test_an_empty_deep_pass_on_a_web_identified_work_is_final(db, engine, monkeypatch):
    _wire(monkeypatch, Catalog(), Searcher())
    work_id, _created = two_phase.enrich_fast(*TYPED, "ebook")
    monkeypatch.setattr(
        internal_mod, "_verify_oidc", lambda token, audience: {"email": "q@x.example", "email_verified": True}
    )
    monkeypatch.setenv("ENRICH_INVOKER_SA", "q@x.example")
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://x.example/internal/enrich/x")
    monkeypatch.setattr(internal_mod.two_phase, "enrich_deep", lambda wid: "empty")

    response = TestClient(api_main.app).post(f"/internal/enrich/{work_id}", headers={"Authorization": "Bearer t"})

    assert (response.status_code, response.json()) == (200, {"work_id": str(work_id), "status": "empty_web_identified"})


def test_an_empty_deep_pass_on_a_catalog_work_is_still_retried(db, engine, monkeypatch):
    _wire(monkeypatch, Catalog({FOUND: CATALOG_RECORD}), Searcher())
    work_id, _created = two_phase.enrich_fast(*FOUND, "ebook")
    monkeypatch.setattr(
        internal_mod, "_verify_oidc", lambda token, audience: {"email": "q@x.example", "email_verified": True}
    )
    monkeypatch.setenv("ENRICH_INVOKER_SA", "q@x.example")
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://x.example/internal/enrich/x")
    monkeypatch.setattr(internal_mod.two_phase, "enrich_deep", lambda wid: "empty")

    response = TestClient(api_main.app).post(f"/internal/enrich/{work_id}", headers={"Authorization": "Bearer t"})

    assert response.status_code == 503


# --- the migration, and the code before it (rule 11) -------------------------------------------------

PRE, POST = "d0e1f2a3b4c5", "6878bf489d84"
SCRATCH_DB = "alembic_web_fallback_test"


def _server_url(name: str) -> str:
    user = os.getenv("POSTGRES_USER", "librarian")
    password = os.getenv("POSTGRES_PASSWORD", "librarian_secret_password")
    host = os.getenv("POSTGRES_HOST", "localhost")
    port = os.getenv("POSTGRES_PORT", "5432")
    return f"postgresql://{user}:{password}@{host}:{port}/{name}"


@pytest.fixture
def scratch():
    admin = create_engine(_server_url("postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
        c.execute(text(f'CREATE DATABASE "{SCRATCH_DB}"'))
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", _server_url(SCRATCH_DB))
    command.upgrade(cfg, PRE)
    eng = create_engine(_server_url(SCRATCH_DB))
    with eng.begin() as c:
        c.execute(text("INSERT INTO works (id, title) VALUES (:id, 'An Existing Work')"), {"id": uuid4()})
    yield cfg, eng
    eng.dispose()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE IF EXISTS "{SCRATCH_DB}" WITH (FORCE)'))
    admin.dispose()


def test_upgrade_adds_the_marker_and_the_log_and_downgrade_removes_both(scratch):
    cfg, eng = scratch
    columns_before = {c["name"] for c in inspect(eng).get_columns("works")}

    command.upgrade(cfg, POST)

    columns = {c["name"]: c for c in inspect(eng).get_columns("works")}
    assert set(columns) == columns_before | {"metadata_source"}
    assert columns["metadata_source"]["nullable"] is True and columns["metadata_source"]["default"] is None
    assert "web_fallback_searches" in inspect(eng).get_table_names()
    with eng.connect() as c:
        assert c.execute(text("SELECT title, metadata_source FROM works")).all() == [("An Existing Work", None)]
    with pytest.raises(Exception, match="ck_works_metadata_source"), eng.begin() as c:
        c.execute(text("UPDATE works SET metadata_source = 'typed by a reader'"))
    with pytest.raises(Exception, match="ck_web_fallback_searches_outcome"), eng.begin() as c:
        c.execute(text("INSERT INTO web_fallback_searches (id, outcome) VALUES (:id, 'maybe')"), {"id": uuid4()})

    command.downgrade(cfg, PRE)

    assert {c["name"] for c in inspect(eng).get_columns("works")} == columns_before
    assert "web_fallback_searches" not in inspect(eng).get_table_names()
    with eng.connect() as c:
        assert c.execute(text("SELECT title FROM works")).scalars().all() == ["An Existing Work"]


@pytest.fixture
def before_migration(db_url):
    """The session test database taken back to the revision before this one, and returned."""
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.downgrade(cfg, PRE)
    try:
        yield
    finally:
        command.upgrade(cfg, "head")


def test_the_fast_pass_and_an_entity_load_work_before_the_migration(before_migration, db, engine, monkeypatch):
    """The model's marker is deferred, so code that never writes it runs against a database
    that has not added it (the fallback is off by default)."""
    monkeypatch.setenv(wf.MODE_ENV, "off")
    _wire(monkeypatch, Catalog({FOUND: CATALOG_RECORD}), Searcher())
    assert "metadata_source" not in {c["name"] for c in inspect(engine).get_columns("works")}

    work_id, created = two_phase.enrich_fast(*FOUND, "ebook")

    assert created is True
    with db.get_session() as session:
        work = session.get(Work, work_id)
        assert (work.title, [c.author.name for c in work.contributors]) == ("Project Hail Mary", ["Andy Weir"])


def test_an_empty_deep_pass_before_the_migration_reaches_its_retry_handling(before_migration, db, engine, monkeypatch):
    """The deep pass's marker read must not turn an empty pass into a 500 against the schema
    before the migration: it is answered 503 (the bounded retry path), as before this PR."""
    monkeypatch.setenv(wf.MODE_ENV, "off")
    _wire(monkeypatch, Catalog({FOUND: CATALOG_RECORD}), Searcher())
    work_id, _created = two_phase.enrich_fast(*FOUND, "ebook")
    monkeypatch.setattr(
        internal_mod, "_verify_oidc", lambda token, audience: {"email": "q@x.example", "email_verified": True}
    )
    monkeypatch.setenv("ENRICH_INVOKER_SA", "q@x.example")
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://x.example/internal/enrich/x")
    monkeypatch.setattr(internal_mod.two_phase, "enrich_deep", lambda wid: "empty")

    response = TestClient(api_main.app).post(f"/internal/enrich/{work_id}", headers={"Authorization": "Bearer t"})

    assert response.status_code == 503
    assert response.json()["detail"]["status"] == "empty_deep_pass"
