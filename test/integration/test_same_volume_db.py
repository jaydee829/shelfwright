"""GH #300 ("Slice (a): identity", part 2) at the database: a book the catalog holds under its other
title is used in place of a new work, by every path that adds a book, and only then.

`enrich_fast` runs for real, locks and statements included, with the scout tier replaced by the
merged record it would give. Each lookup's whole effect is compared: every table a lookup or its
caller can write (CLAUDE.md rule 1). The rule itself, case by case, is test/unit/test_same_volume.py."""

from __future__ import annotations

import json
import threading
from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agentic_librarian.api import auth, books
from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as to_read_api
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID, as_user
from agentic_librarian.db.models import Author, ImportJob, ImportRow, Work, WorkContributor
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import same_volume, two_phase
from agentic_librarian.etl import dedup_backfill
from agentic_librarian.imports import worker
from agentic_librarian.mcp import server as mcp_server
from agentic_librarian.series import service

pytestmark = pytest.mark.db_integration

AUTHOR = "Ben Aaronovitch"
HELD, ASKED, THIRD = "Midnight Riot", "Rivers of London", "Die Flüsse von London"
RIVERS = {"series_id": 2002, "name": "Rivers of London", "details": "1", "compilation": False,
          "primary_books_count": 10}  # fmt: skip
READ_ON = date(2024, 5, 1)


def scouted(title: str, *, position=1, others=(HELD, ASKED, THIRD), author: str = AUTHOR) -> dict:
    """What the scout tier's merge gives for the first book: one Hardcover record, whatever the title."""
    return {
        "title": ASKED,
        "contributors": [{"name": author, "role": "Author"}],
        "genres": [],
        "moods": [],
        "source_priority": ["HardcoverScout"],
        "series_links": [{**RIVERS, "position": position}],
        "series_record": {"hardcover_book_id": 700, "title": ASKED, "alternative_titles": list(others)},
    }


class Scouts:
    """The fast tier. `answers` overrides the record of a title."""

    def __init__(self):
        self.answers: dict[str, dict] = {}
        self.asked: list[str] = []

    def enrich(self, title, author, format="ebook", **kwargs):
        self.asked.append(title)
        return dict(self.answers.get(title) or scouted(title))


@pytest.fixture
def scouts(monkeypatch):
    fake = Scouts()
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: fake)
    return fake


@pytest.fixture
def deep_passes(monkeypatch) -> list:
    """The deep passes queued, by whichever caller."""
    queued: list = []
    for module in (books, to_read_api, worker, mcp_server):
        monkeypatch.setattr(module, "enqueue_enrichment", lambda work_id, **kwargs: queued.append(work_id) or True)
    return queued


@pytest.fixture
def manager(db_url, monkeypatch, scouts, deep_passes):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-key-for-construction")
    manager = DatabaseManager(db_url)
    for module in (two_phase, to_read_api, worker, mcp_server):
        monkeypatch.setattr(module, "db_manager", manager)
    yield manager
    manager.engine.dispose()


@pytest.fixture
def held(manager) -> UUID:
    """The book, stored by a lookup of its first title: links, author and edition as prod has them."""
    work_id, created = two_phase.enrich_fast(HELD, AUTHOR, "ebook")
    assert created is True
    return work_id


_TABLES = {
    "works": "SELECT * FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT * FROM work_contributors",
    "editions": "SELECT * FROM editions",
    "work_tropes": "SELECT work_id, trope_id FROM work_tropes",
    "series": "SELECT id, name, hardcover_series_id, order_decided_by FROM series",
    "work_series": "SELECT * FROM work_series",
    "reading_history": "SELECT id, edition_id, user_id, date_completed, user_rating FROM reading_history",
    "to_read": "SELECT id, user_id, work_id, state, source FROM to_read",
    "suggestions": "SELECT id, work_id, status FROM suggestions",
    "detected_duplicates": "SELECT work_id_a, work_id_b FROM detected_duplicates",
}


def snapshot(manager) -> dict[str, list]:
    with manager.engine.connect() as connection:
        return {name: sorted(map(str, connection.execute(text(sql)))) for name, sql in _TABLES.items()}


def rows(manager, sql: str) -> list[tuple]:
    with manager.engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql))]


def reuse_lines(capsys) -> list[dict]:
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    return [line for line in lines if line.get("message") == "work_reused"]


# --- the lookup ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("asked", [ASKED, THIRD, "Rivers of London (Rivers of London, #1)"])
def test_the_held_work_is_returned_nothing_is_stored_and_one_line_says_so(manager, held, scouts, capsys, asked):
    before = snapshot(manager)
    capsys.readouterr()

    assert two_phase.enrich_fast(asked, AUTHOR, "audiobook") == (held, False)

    assert snapshot(manager) == before
    assert scouts.asked == [HELD, asked]
    ((series_id,),) = rows(manager, "SELECT id FROM series")
    assert reuse_lines(capsys) == [
        {
            "severity": "INFO",
            "message": "work_reused",
            "work_id": str(held),
            "title": HELD,
            "series_id": str(series_id),
            "hardcover_series_id": 2002,
            "position": 1,
            "hardcover_book_id": 700,
            "hardcover_title": ASKED,
        }
    ]


def test_a_series_merged_into_another_still_answers_to_its_hardcover_id(manager, held):
    with manager.engine.begin() as connection:
        connection.execute(text("UPDATE series SET hardcover_series_id = 1, alias_hardcover_ids = '{2002}'"))

    assert two_phase.enrich_fast(ASKED, AUTHOR) == (held, False)


@pytest.mark.parametrize(
    ("asked", "answer", "changed"),
    [
        pytest.param(ASKED, scouted(ASKED, others=(ASKED, THIRD)), None, id="the held title is not listed"),
        pytest.param(ASKED, scouted(ASKED, position=2), None, id="another volume"),
        pytest.param(ASKED, scouted(ASKED, position=1.5), None, id="a novella"),
        pytest.param(
            ASKED,
            {**scouted(ASKED), "series_links": [{**RIVERS, "position": 1, "details": "1-3", "compilation": True}]},
            None,
            id="an omnibus",
        ),
        pytest.param(
            ASKED, scouted(ASKED), "UPDATE work_series SET source = 'title_label'", id="the held link is a label's"
        ),
        # How a wrong reuse is stopped for good (docs/runbooks/works-merge.md, section 5).
        pytest.param(ASKED, scouted(ASKED), "UPDATE work_series SET source = 'operator'", id="the owner's own link"),
        pytest.param(
            ASKED,
            scouted(ASKED),
            "UPDATE work_series SET position_end = 3, is_compilation = true",
            id="an omnibus is held",
        ),
    ],
)
def test_one_fact_alone_makes_a_new_work_as_before(manager, held, scouts, capsys, asked, answer, changed):
    if changed:
        with manager.engine.begin() as connection:
            connection.execute(text(changed))
    scouts.answers[asked] = answer
    capsys.readouterr()

    work_id, created = two_phase.enrich_fast(asked, AUTHOR)

    assert created is True and work_id != held
    assert set(rows(manager, "SELECT id, title FROM works")) == {(held, HELD), (work_id, asked)}
    assert reuse_lines(capsys) == []


def test_a_pair_the_lookup_could_not_join_is_listed_by_the_works_merge_plan(manager, held, scouts):
    """One fact: the place. The pair is the owner's to judge."""
    scouts.answers[ASKED] = scouted(ASKED, others=(ASKED,))
    work_id, _created = two_phase.enrich_fast(ASKED, AUTHOR)

    with manager.get_session() as session:
        plan = dedup_backfill.plan_works_merge(session)

    assert [set(cluster.work_ids) for cluster in plan.same_series_position] == [{held, work_id}]
    assert dedup_backfill.applyable_works_merge_clusters(plan) == []


def test_two_books_apart_in_another_series_are_two_books(manager, scouts):
    """Live, 2026-12-26: "Ender's Game" and "Earth Unaware" are both number 1 of "The Enderverse",
    and 1 and 13 of its publication order. Even a wrong list of titles does not join them."""

    def answer(title, order):
        links = [
            {"series_id": 10000, "name": "The Enderverse", "position": 1, "details": "1", "compilation": False},
            {"series_id": 5616, "name": "Enderverse: Publication Order", "position": order, "details": str(order),
             "compilation": False},
        ]  # fmt: skip
        both = ["Ender's Game", "Earth Unaware"]
        return {
            **scouted(title, author="Orson Scott Card"),
            "series_links": links,
            "series_record": {"hardcover_book_id": order, "title": title, "alternative_titles": both},
        }

    scouts.answers = {"Ender's Game": answer("Ender's Game", 1), "Earth Unaware": answer("Earth Unaware", 13)}

    assert two_phase.enrich_fast("Ender's Game", "Orson Scott Card")[1] is True
    assert two_phase.enrich_fast("Earth Unaware", "Orson Scott Card")[1] is True
    with manager.get_session() as session:
        assert dedup_backfill.plan_works_merge(session).same_series_position == []


def test_a_fault_in_the_database_costs_the_reuse_and_the_book_is_stored(manager, held, monkeypatch, caplog):
    """The failed statement is undone to its savepoint; the transaction goes on to store the book."""
    monkeypatch.setattr(same_volume, "works_at_select", lambda volumes: text("SELECT 1 FROM no_such_table"))

    work_id, created = two_phase.enrich_fast(ASKED, AUTHOR)

    assert created is True
    assert set(rows(manager, "SELECT id, title FROM works")) == {(held, HELD), (work_id, ASKED)}
    assert len(rows(manager, "SELECT work_id FROM work_series")) == 2
    assert "could not be looked for" in caplog.text


# --- every caller ----------------------------------------------------------------------------------------


def _by_post(path: str):
    def call(manager) -> dict:
        api_main.app.dependency_overrides[auth.get_current_user] = lambda: auth.AuthenticatedUser(
            id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL
        )
        body = {"title": ASKED, "author": AUTHOR}
        if path == "/api/books":
            body |= {"format": "audiobook", "date_completed": READ_ON.isoformat(), "rating": 4}
        try:
            response = TestClient(api_main.app).post(path, json=body)
        finally:
            api_main.app.dependency_overrides.pop(auth.get_current_user, None)
        assert response.status_code == 200, response.text
        return response.json()

    return call


def _by_chat(manager) -> str:
    with as_user(DEFAULT_USER_ID):
        return mcp_server.add_book_to_history(
            ASKED, AUTHOR, date_completed=READ_ON.isoformat(), rating=4, format="audiobook"
        )


def _by_import(manager, **more) -> tuple:
    with manager.get_session() as session:
        job = ImportJob(user_id=DEFAULT_USER_ID, source="goodreads", total_rows=1)
        session.add(job)
        session.flush()
        values = {"raw_format": "audiobook", "date_completed": READ_ON, "rating": 4, "destination": "history",
                  "shelf": "read", **more}  # fmt: skip
        row = ImportRow(
            import_job_id=job.id,
            user_id=DEFAULT_USER_ID,
            raw_title=ASKED,
            raw_author=AUTHOR,
            status="pending",
            **values,
        )
        session.add(row)
        session.flush()
        row_id = row.id
    assert worker.process_import_row(row_id) == "done"
    (stored,) = rows(manager, "SELECT status, outcome, work_id, raw_title FROM import_rows")
    return stored


def _one_read(manager) -> list[tuple]:
    return rows(
        manager,
        "SELECT e.work_id, e.format, h.user_id, h.date_completed, h.user_rating FROM reading_history h "
        "JOIN editions e ON e.id = h.edition_id",
    )


@pytest.mark.parametrize("way", ["web", "chat", "import"])
def test_a_read_goes_on_the_held_work_in_the_format_read(manager, held, deep_passes, way):
    """The read, its edition, and what the caller says. The held work has an ebook edition only."""
    deep_passes.clear()
    before = snapshot(manager)

    answer = {"web": _by_post("/api/books"), "chat": _by_chat, "import": _by_import}[way](manager)

    assert _one_read(manager) == [(held, "audiobook", DEFAULT_USER_ID, READ_ON, 4)]
    assert sorted(rows(manager, "SELECT work_id, format FROM editions")) == [(held, "audiobook"), (held, "ebook")]
    assert deep_passes == []  # not a new work
    after = snapshot(manager)
    assert {name for name in after if after[name] != before[name]} == {"editions", "reading_history"}
    # Each caller names the book the reader will find.
    if way == "web":
        assert (answer["work_id"], answer["title"], answer["read_number"]) == (str(held), HELD, 1)
        assert (answer["already_logged"], answer["enrichment_enqueued"]) == (False, False)
    elif way == "chat":
        assert answer == f"Added '{HELD}' to your reading history (work {held}, read #1)."
    else:
        assert answer == ("done", "linked", held, ASKED)


def test_reading_it_under_both_titles_on_one_day_is_one_read(manager, held):
    with as_user(DEFAULT_USER_ID):
        mcp_server.add_book_to_history(HELD, AUTHOR, date_completed=READ_ON.isoformat())
        again = mcp_server.add_book_to_history(ASKED, AUTHOR, date_completed=READ_ON.isoformat())

    assert again == f"'{HELD}' is already logged as completed {READ_ON.isoformat()}. No new entry written."
    assert len(_one_read(manager)) == 1


@pytest.mark.parametrize("way", ["web", "import"])
def test_a_wish_goes_on_the_held_work(manager, held, deep_passes, way):
    deep_passes.clear()
    before = snapshot(manager)

    if way == "web":
        answer = _by_post("/api/to-read")(manager)
        assert (answer["work_id"], answer["title"]) == (str(held), HELD)
    else:
        assert _by_import(manager, destination="suggestion", shelf="to-read", date_completed=None) == (
            "done",
            "linked",
            held,
            ASKED,
        )

    assert rows(manager, "SELECT user_id, work_id, state FROM to_read") == [(DEFAULT_USER_ID, held, "saved")]
    assert deep_passes == []
    after = snapshot(manager)
    assert {name for name in after if after[name] != before[name]} == {"to_read"}


def test_the_librarians_tool_gives_the_held_works_id(manager, held, deep_passes):
    deep_passes.clear()
    before = snapshot(manager)

    assert mcp_server.enrich_and_persist_work(ASKED, AUTHOR) == str(held)

    assert deep_passes == []
    assert snapshot(manager) == before


# --- at the same moment ------------------------------------------------------------------------------------


def test_two_lookups_of_one_book_under_two_titles_make_one_work(manager, monkeypatch, scouts):
    """Both find nothing, then both write. Their titles share no lock key; the book's place does, so
    the second waits for the first to commit and then finds its work."""
    both_scouted, stored = threading.Barrier(2, timeout=15), two_phase._persist_row
    enrich = scouts.enrich
    monkeypatch.setattr(scouts, "enrich", lambda *a, **k: (both_scouted.wait(), enrich(*a, **k))[1])
    first_has_stored = threading.Event()

    def slow_persist(session, row):
        work = stored(session, row)
        session.flush()
        first_has_stored.set()
        # Uncommitted for a while: without the shared key the other one looks now, sees nothing and
        # stores its own.
        threading.Event().wait(1.0)
        return work

    monkeypatch.setattr(two_phase, "_persist_row", slow_persist)
    results: dict = {}

    def look_up(title):
        try:
            results[title] = two_phase.enrich_fast(title, AUTHOR)
        except BaseException as error:  # noqa: BLE001 - surfaced by the assertion below
            results[title] = error

    threads = [threading.Thread(target=look_up, args=(title,), daemon=True) for title in (HELD, ASKED)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert not any(thread.is_alive() for thread in threads)
    assert first_has_stored.is_set()
    ((work_id, title),) = rows(manager, "SELECT id, title FROM works")
    other = HELD if title == ASKED else ASKED
    assert results == {title: (work_id, True), other: (work_id, False)}
    assert rows(manager, "SELECT work_id FROM work_series") == [(work_id,)]


def _delete(session, work_id: UUID) -> None:
    """What a works merge does to the losing copy, in its order."""
    for table in ("work_series", "work_contributors", "editions"):
        session.execute(text(f"DELETE FROM {table} WHERE work_id = :w"), {"w": work_id})
    session.execute(text("DELETE FROM works WHERE id = :w"), {"w": work_id})


def test_a_work_that_is_being_merged_away_is_not_returned_and_not_waited_for(manager, held):
    """The merge has deleted the row and not committed: other transactions still read it. Returned,
    its id would be gone a moment later."""
    merge = Session(manager.engine)
    try:
        _delete(merge, held)

        work_id, created = two_phase.enrich_fast(ASKED, AUTHOR)  # would hang here if it waited

        assert created is True and work_id != held
        merge.commit()
    finally:
        merge.close()
    assert rows(manager, "SELECT id, title FROM works") == [(work_id, ASKED)]
    assert rows(manager, "SELECT work_id FROM work_series") == [(work_id,)]


def test_the_copy_that_stays_is_returned_while_the_other_is_merged_away(manager, held):
    with manager.get_session() as session:
        author_id = session.query(Author.id).filter_by(name=AUTHOR).scalar()
        twin = Work(id=uuid4(), title=THIRD)
        session.add(twin)
        session.flush()
        session.add(WorkContributor(work_id=twin.id, author_id=author_id, role="Author"))
        (series_id,) = session.execute(text("SELECT id FROM series")).one()
        session.execute(
            insert(service.WORK_SERIES).values(
                work_id=twin.id, series_id=series_id, position=1, is_compilation=False, source="hardcover"
            )
        )
        twin_id = twin.id
    merge = Session(manager.engine)
    try:
        _delete(merge, held)

        assert two_phase.enrich_fast(ASKED, AUTHOR) == (twin_id, False)
        merge.commit()
    finally:
        merge.close()


def test_a_merge_waits_for_the_lookup_that_is_returning_its_loser(manager, held):
    """The other way round: until the lookup ends, the work it is about to return cannot go."""
    with manager.get_session() as lookup:
        assert lookup.execute(same_volume.still_there_select(held)).scalar() == held
        merge = Session(manager.engine)
        try:
            merge.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(OperationalError):
                _delete(merge, held)
        finally:
            merge.rollback()
            merge.close()
        # A merge's change of the survivor's title does not wait.
        with manager.engine.begin() as connection:
            connection.execute(text("SET LOCAL lock_timeout = '300ms'"))
            connection.execute(text("UPDATE works SET title = title WHERE id = :w"), {"w": held})
