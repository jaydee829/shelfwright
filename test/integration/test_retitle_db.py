"""Stored titles without their series (GH #300, ADR-129), driven the way the operator runs it (CLAUDE.md rule 6):
the script's own command line writes a report, a second call with its SHA-256 applies it, a third undoes it.
CI only.

Every test compares every table the change could touch before and after, column by column, so a row changed that
the report did not name fails: above all `import_rows.raw_title`, the reader's own upload, and the cards.

After the round trip: what the readers of a title do with a bare one, on the same database. The lookup of an import
and of the chat, a deep pass that comes back with the old title, the search in History, the links backfill and the
works merge. Real books and series, made-up readers, and made-up books where a case needs an exact shape."""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, select, text, update

from agentic_librarian.api import main as api_main
from agentic_librarian.api import to_read as to_read_api
from agentic_librarian.api.auth import AuthenticatedUser, get_current_user
from agentic_librarian.core.user_context import DEFAULT_USER_EMAIL, DEFAULT_USER_ID
from agentic_librarian.db.models import (
    Author,
    Edition,
    ImportJob,
    ImportRow,
    ReadingHistory,
    Series,
    Suggestions,
    ToRead,
    Work,
    WorkContributor,
    WorkSeries,
)
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import dedup_backfill, report_store, retitle
from agentic_librarian.etl import series_backfill as sb
from agentic_librarian.etl.persist import persist_enriched_work
from agentic_librarian.scouts.trope_manager import TropeManager
from agentic_librarian.series import service
from agentic_librarian.series.names import series_key
from test.integration import test_series_backfill_db as links_backfill

pytestmark = pytest.mark.db_integration

_spec = importlib.util.spec_from_file_location(
    "retitle_works", Path(__file__).resolve().parents[2] / "scripts" / "retitle_works.py"
)
script = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(script)

YARROS, SANDERSON = "Rebecca Yarros", "Brandon Sanderson"
WING, IRON = "Fourth Wing (The Empyrean, #1)", "Iron Flame (The Empyrean, #2)"
# key: (title, author, [(series, first, last or None, source)])
BOOKS = {
    "wing": (WING, YARROS, [("The Empyrean", 1, None, "hardcover")]),
    "iron": (IRON, YARROS, [("The Empyrean", 2, None, "hardcover")]),
    "guards": (
        "Guards! Guards! (Discworld, #8; City Watch, #1)",
        "Terry Pratchett",
        [("Discworld", 8, None, "hardcover"), ("City Watch", 1, None, "hardcover")],
    ),
    "serial": ("A Web Serial  (Tide Tales, #2)", "Mara Ellison", [("Tide Tales", 2, None, "title_label")]),
    "outlander": ("Outlander ", "Diana Gabaldon", []),
    "empire": ("Mistborn", SANDERSON, [("Mistborn Era 1", 1, None, "hardcover")]),
    "archer": ("Archer's Voice (Pelion Lake, #1)", "Mia Sheridan", [("Where Love Meets Destiny", 1, None, "hardcover")]),
    "saga": ("Saga (Saga, #2)", "Brian K. Vaughan", [("Saga", 2, None, "hardcover")]),
    "copy": ("Rosewater (Wormwood, #1)", "Tade Thompson", [("Wormwood", 1, None, "hardcover")]),
    "other_copy": ("Rosewater", "Tade Thompson", []),
    "plain": ("Project Hail Mary", "Andy Weir", []),
}  # fmt: skip
AFTER = {
    "wing": "Fourth Wing",
    "iron": "Iron Flame",
    "guards": "Guards! Guards!",
    "serial": "A Web Serial",
    "outlander": "Outlander",
    "empire": "The Final Empire",
}
_TABLES = {
    "works": "SELECT id, title, description, genres, moods, original_publication_year FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "editions": "SELECT id, work_id, format FROM editions",
    "series": "SELECT id, name, match_key, alias_keys, hardcover_series_id FROM series",
    "work_series": (
        "SELECT work_id, series_id, position, position_end, position_text, is_compilation, source, agreed_with "
        "FROM work_series"
    ),
    "reading_history": "SELECT id, edition_id, user_id, date_completed, user_rating FROM reading_history",
    "suggestions": "SELECT id, user_id, work_id, status, justification, because_title FROM suggestions",
    "to_read": "SELECT id, user_id, work_id, state, suggestion_id FROM to_read",
    "import_rows": "SELECT id, raw_title, raw_author, status, work_id FROM import_rows",
}


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    monkeypatch.setenv("DATABASE_URL", db_url)
    for module in (api_main, to_read_api, two_phase):
        monkeypatch.setattr(module, "db_manager", m)
    yield m
    m.engine.dispose()


@pytest.fixture
def client(manager):
    api_main.app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        id=DEFAULT_USER_ID, email=DEFAULT_USER_EMAIL
    )
    yield TestClient(api_main.app)
    api_main.app.dependency_overrides.pop(get_current_user, None)


def _add(manager, books=BOOKS) -> dict[str, UUID]:
    ids: dict[str, UUID] = {}
    with manager.get_session() as session:
        rows = {name: row_id for row_id, name in session.execute(select(Series.id, Series.name))}
        people = {name: row_id for row_id, name in session.execute(select(Author.id, Author.name))}
        for key, (title, author, links) in books.items():
            work = Work(title=title)
            session.add(work)
            if author not in people:
                person = Author(name=author)
                session.add(person)
                session.flush()
                people[author] = person.id
            session.flush()
            session.add(WorkContributor(work_id=work.id, author_id=people[author], role="Author"))
            session.add(Edition(work_id=work.id, format="ebook"))
            for name, first, last, source in links:
                if name not in rows:
                    series = Series(name=name, match_key=series_key(name))
                    session.add(series)
                    session.flush()
                    rows[name] = series.id
                session.add(
                    WorkSeries(
                        work_id=work.id,
                        series_id=rows[name],
                        position=None if first is None else Decimal(first),
                        position_end=None if last is None else Decimal(last),
                        position_text=None if first is None else str(first),
                        is_compilation=last is not None,
                        source=source,
                    )
                )
            ids[key] = work.id
    return ids


def _add_reader(manager, ids: dict[str, UUID]) -> None:
    """A reader who imported and loved Fourth Wing, and has two cards that say so, one by each title."""
    with manager.get_session() as session:
        edition = session.scalar(select(Edition).where(Edition.work_id == ids["wing"]))
        session.add(
            ReadingHistory(
                edition_id=edition.id, user_id=DEFAULT_USER_ID, date_completed=date(2026, 5, 1), user_rating=5
            )
        )
        job = ImportJob(user_id=DEFAULT_USER_ID, source="goodreads", total_rows=1)
        session.add(job)
        session.flush()
        session.add(
            ImportRow(
                import_job_id=job.id, user_id=DEFAULT_USER_ID, raw_title=WING, raw_author=YARROS,
                destination="history", status="done", work_id=ids["wing"],
            )
        )  # fmt: skip
        for key, named in (("iron", WING), ("plain", "Fourth Wing")):
            pitch = Suggestions(work_id=ids[key], user_id=DEFAULT_USER_ID, justification="Why.", because_title=named)
            session.add(pitch)
            session.flush()
            session.add(ToRead(user_id=DEFAULT_USER_ID, work_id=ids[key], source="chat", suggestion_id=pitch.id))


def _snapshot(manager) -> dict[str, set]:
    with manager.engine.connect() as connection:
        return {
            table: {tuple(tuple(v) if isinstance(v, list) else v for v in row) for row in connection.execute(text(sql))}
            for table, sql in _TABLES.items()
        }


def _titles(manager, ids: dict[str, UUID]) -> dict[str, str]:
    with manager.get_session() as session:
        now = dict(session.execute(select(Work.id, Work.title)).all())
    return {key: now[work_id] for key, work_id in ids.items()}


def _corrections(tmp_path, ids) -> Path:
    path = tmp_path / "titles-by-hand.txt"
    path.write_text(
        f"# titles by hand\ntitle {ids['empire']} The Final Empire  # stored under its series\n", encoding="utf-8"
    )
    return path


def _dry_run(tmp_path, name="report", *extra, expect=0) -> dict | None:
    path = tmp_path / f"{name}.json"
    assert script.main(["--report", str(path), *map(str, extra)]) == expect
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _consume(tmp_path, mode: str, name="report") -> int:
    path = tmp_path / f"{name}.json"
    sha = report_store.sha256(path.read_bytes())
    return script.main([mode, "--report", str(path), "--expect-report-sha256", sha])


# --- the operator's round trip ------------------------------------------------------------------------------


def test_dry_run_apply_dry_run_undo(manager, client, tmp_path, capsys):
    ids = _add(manager)
    _add_reader(manager, ids)
    by_hand = _corrections(tmp_path, ids)
    before = _snapshot(manager)

    def cards():
        return [
            (e["work_id"], e["because_title"], e["because_kind"]) for e in client.get("/api/to-read").json()["saved"]
        ]

    def history(q: str):
        return [item["title"] for item in client.get("/api/history", params={"q": q}).json()]

    shown = cards()
    assert sorted(shown) == sorted((str(ids[k]), "Fourth Wing", "loved") for k in ("iron", "plain"))
    assert history("Empyrean #1") == history("wing") == ["Fourth Wing"]

    # --- the dry run changes nothing and says all ---
    report = _dry_run(tmp_path, "report", "--corrections", by_hand)
    assert _snapshot(manager) == before, "a dry run must change nothing"
    assert report["summary"] == {
        "works": len(BOOKS),
        "operations": 6,
        "by_kind": {"drop_label": 4, "trim": 1, "set_title": 1, "also_titled": 0},
        "left_alone": {
            retitle.NAMES_ANOTHER_BOOK: 1,
            retitle.NOT_IN_THE_SERIES: 1,
            retitle.TITLE_TAKEN: 1,
        },
        "corrections": {"lines": 1, "already_in_force": 0, "not_planned": 0},
        "because_lines": {"cards_that_name_a_book": 2, "shown_before": 2, "shown_after": 2, "lost": 0},
    }
    assert {(c["work_id"], c["old_title"], c["new_title"]) for c in report["changes"]} == {
        (str(ids[key]), BOOKS[key][0], new) for key, new in AFTER.items()
    }
    assert {w["work_id"] for w in report["possible_duplicates"][0]} == {str(ids["copy"]), str(ids["other_copy"])}
    readable = (tmp_path / "report.md").read_text(encoding="utf-8")
    assert f"| {IRON} | Iron Flame | {YARROS} | The Empyrean #2 | drop_label | {ids['iron']} |" in readable
    assert "2 shown before, 2 after, 0 lost" in capsys.readouterr().out

    # --- an apply needs the approved report ---
    path = str(tmp_path / "report.json")
    assert script.main(["--apply", "--report", path]) == 1
    assert script.main(["--apply", "--report", path, "--expect-report-sha256", "0" * 64]) == 1
    assert _snapshot(manager) == before

    # --- the apply changes those titles and nothing else in any table ---
    assert _consume(tmp_path, "--apply") == 0
    assert "2 shown before, 2 after, 0 lost" in capsys.readouterr().out
    after = _snapshot(manager)
    assert _titles(manager, ids) == {**{key: book[0] for key, book in BOOKS.items()}, **AFTER}
    for table in _TABLES:
        if table != "works":
            assert after[table] == before[table], table
    assert {(row[0], *row[2:]) for row in after["works"]} == {(row[0], *row[2:]) for row in before["works"]}
    # The reader sees what they saw.
    assert cards() == shown
    assert history("Empyrean #1") == history(WING) == history("wing") == ["Fourth Wing"]

    # --- applied twice, or planned again: nothing ---
    assert _consume(tmp_path, "--apply") == 1
    assert "drifted from the report" in capsys.readouterr().out
    again = _dry_run(tmp_path, "again", "--corrections", by_hand)
    assert again["operations"] == [] and again["summary"]["corrections"]["already_in_force"] == 1
    assert again["left_alone"] == report["left_alone"]
    assert _snapshot(manager) == after

    # --- undone: as it was, in every table ---
    assert _consume(tmp_path, "--undo") == 0
    assert _snapshot(manager) == before
    assert "UNDONE: 6 titles are the old ones again; 0 were already." in capsys.readouterr().out
    assert _consume(tmp_path, "--undo") == 0
    assert _snapshot(manager) == before
    # And the way forward is the same as the first time.
    assert _dry_run(tmp_path, "third", "--corrections", by_hand)["operations"] == report["operations"]


def _change_title(session, ids):
    session.execute(update(Work).where(Work.id == ids["wing"]).values(title="Fourth Wing"))


def _move_link(session, ids):
    session.execute(update(WorkSeries).where(WorkSeries.work_id == ids["iron"]).values(position=Decimal("2.5")))


def _rename_series(session, ids):
    session.execute(update(Series).where(Series.name == "The Empyrean").values(name="Empyrean"))


def _add_competitor(session, ids):
    work = Work(title="The Iron Flame")
    session.add(work)
    session.flush()
    author = session.scalar(select(WorkContributor.author_id).where(WorkContributor.work_id == ids["iron"]))
    session.add(WorkContributor(work_id=work.id, author_id=author, role="Editor"))


def _add_one_more(session, ids):
    work, author = Work(title="A Book Added Since "), Author(name="A New Author")
    session.add_all([work, author])
    session.flush()
    session.add(WorkContributor(work_id=work.id, author_id=author.id, role="Author"))


@pytest.mark.parametrize("moved", [_change_title, _move_link, _rename_series, _add_competitor, _add_one_more])
def test_apply_refuses_on_any_drift_and_changes_nothing(manager, tmp_path, capsys, moved):
    ids = _add(manager)
    _dry_run(tmp_path)
    with manager.get_session() as session:
        moved(session, ids)
    now = _snapshot(manager)

    assert _consume(tmp_path, "--apply") == 1

    assert "REFUSED: the database has drifted from the report" in capsys.readouterr().out
    assert _snapshot(manager) == now


def test_apply_refuses_beside_another_one_and_beside_a_links_backfill(manager, tmp_path, capsys):
    _add(manager)
    _dry_run(tmp_path)
    before = _snapshot(manager)
    for lock, namespace in (
        (retitle.TOOL_LOCK, retitle.LOCK_NAMESPACE),
        (sb.TOOL_LOCK, sb.LOCK_NAMESPACE),
    ):
        with manager.engine.connect() as holder:
            assert holder.execute(lock, {"namespace": namespace}).scalar() is True
            assert _consume(tmp_path, "--apply") == 1
            assert "apply is running" in capsys.readouterr().out
            holder.rollback()
    assert _snapshot(manager) == before
    assert _consume(tmp_path, "--apply") == 0


def test_undo_leaves_a_title_that_was_changed_again(manager, tmp_path, capsys):
    ids = _add(manager)
    _dry_run(tmp_path)
    assert _consume(tmp_path, "--apply") == 0
    with manager.get_session() as session:
        session.execute(update(Work).where(Work.id == ids["guards"]).values(title="Guards! Guards!: A Discworld Novel"))

    assert _consume(tmp_path, "--undo") == 0

    titles = _titles(manager, ids)
    assert titles["guards"] == "Guards! Guards!: A Discworld Novel" and titles["wing"] == WING
    assert f"left as it is, changed since: {ids['guards']}" in capsys.readouterr().out


def test_undo_leaves_a_title_another_work_has_taken_since(manager, tmp_path, monkeypatch, capsys):
    """Renamed by hand, "Mistborn" is no longer found as "Mistborn": a request for it stores a new work. The undo then
    keeps "The Final Empire", or the author would have two works of one title."""
    ids = _add(manager)
    _dry_run(tmp_path, "report", "--corrections", _corrections(tmp_path, ids))
    assert _consume(tmp_path, "--apply") == 0
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _Sources())
    new_id, created = two_phase.enrich_fast("Mistborn", SANDERSON, "ebook")
    assert created is True and new_id != ids["empire"]
    capsys.readouterr()

    assert _consume(tmp_path, "--undo") == 0

    titles = _titles(manager, {**ids, "new": new_id})
    assert (titles["empire"], titles["new"], titles["wing"]) == ("The Final Empire", "Mistborn", WING)
    out = capsys.readouterr().out
    assert "UNDONE: 5 titles are the old ones again" in out
    assert f"{ids['empire']} keeps its title; 'Mistborn' is also the title of {new_id}" in out


# --- what reads a title afterwards --------------------------------------------------------------------------


class _Sources:
    """The book sources: a plain record for every title, and the series links given."""

    def __init__(self, links=()):
        self.links, self.asked = list(links), []

    def enrich(self, title, author, format="ebook", **_more):
        self.asked.append(title)
        return {
            "title": title,
            "contributors": [{"name": author, "role": "Author"}],
            "genres": [],
            "moods": [],
            "source_priority": ["HardcoverScout"],
            "series_links": self.links,
        }


def _work_count(manager) -> int:
    with manager.engine.connect() as connection:
        return connection.execute(text("SELECT count(*) FROM works")).scalar_one()


def test_an_import_and_the_chat_find_the_book_under_either_title(manager, tmp_path, monkeypatch):
    ids = _add(manager)
    _dry_run(tmp_path)
    assert _consume(tmp_path, "--apply") == 0
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: pytest.fail("scouted an existing work"))

    for title in (WING, "Fourth Wing", "fourth wing (Empyrean, #1)", "Fourth Wing: A Novel"):
        assert two_phase.enrich_fast(title, YARROS, "ebook") == (ids["wing"], False), title
    assert two_phase.enrich_fast(BOOKS["serial"][0], "Mara Ellison", "ebook") == (ids["serial"], False)
    assert two_phase.enrich_fast("Archer's Voice", "Mia Sheridan", "ebook") == (ids["archer"], False)
    assert _work_count(manager) == len(BOOKS)


def test_a_new_book_is_stored_bare_and_another_volume_of_its_title_is_another_book(manager, monkeypatch):
    sources = _Sources()
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: sources)
    first, second = "Omnibus (Sword of Truth, #1-3)", "Omnibus (Sword of Truth, #4-6)"

    ids = {title: two_phase.enrich_fast(title, "Terry Goodkind", "ebook") for title in (first, second)}

    assert [created for _id, created in ids.values()] == [True, True]
    by_id = _titles(manager, {title: work_id for title, (work_id, _created) in ids.items()})
    # The second keeps its label: bare, the two would be one book to every rule that goes by title and author.
    assert by_id == {first: "Omnibus", second: second}
    for title, (work_id, _created) in ids.items():
        assert two_phase.enrich_fast(title, "Terry Goodkind", "ebook") == (work_id, False)
    assert sources.asked == [first, second] and _work_count(manager) == 2


def test_a_book_whose_label_no_link_says_keeps_its_title(manager, monkeypatch):
    """Hardcover has it in another series and nobody settles it: no link is stored, and the label is all there is."""
    peter_grant = {"series_id": 2002, "name": "Peter Grant", "position": 1, "details": "1"}
    monkeypatch.setattr(two_phase, "create_fast_scout_manager", lambda: _Sources([peter_grant]))
    title = "Rivers of London (Rivers of London, #1)"

    work_id, created = two_phase.enrich_fast(title, "Ben Aaronovitch", "ebook")

    assert created is True and _titles(manager, {"it": work_id}) == {"it": title}


def test_a_deep_pass_and_a_file_loaded_again_come_back_to_the_retitled_work(manager, tmp_path):
    ids = _add(manager)
    _dry_run(tmp_path)
    assert _consume(tmp_path, "--apply") == 0
    before = _snapshot(manager)
    for key in ("wing", "outlander", "guards", "serial"):
        title, author, _links = BOOKS[key]  # the title as it was when the pass began
        row = {
            "Title": title, "Author_1": author, "format": "ebook", "genres": [], "moods": [], "date_completed": None,
            "write_fallback_tropes": False, "description": f"Found for {key}.",
        }  # fmt: skip
        with manager.get_session() as session:
            work = persist_enriched_work(session, row, TropeManager(session=session))
            session.flush()
            assert work.id == ids[key], key
    after = _snapshot(manager)
    assert len(after["works"]) == len(BOOKS)
    assert _titles(manager, ids)["wing"] == "Fourth Wing"  # and does not get the old title back
    assert {row[2] for row in after["works"]} >= {"Found for wing.", "Found for outlander."}
    assert {t: rows for t, rows in after.items() if t != "works"} == {t: r for t, r in before.items() if t != "works"}


def test_the_links_backfill_plans_the_same_before_and_after(manager, tmp_path, monkeypatch, capsys):
    """Its own seeded catalog and its own fakes: linked by its apply, one book by the owner's ruling, one from its
    label alone. A later dry run plans nothing, and does so when the titles are bare, from the answers it kept."""
    hardcover, second = links_backfill.FakeHardcover(), links_backfill.FakeOpenLibrary()
    monkeypatch.setattr(sb, "_hardcover_scout", lambda: hardcover)
    monkeypatch.setattr(sb, "_open_library_scout", lambda: second)
    ids = links_backfill._seed(manager)
    rulings = tmp_path / "rulings.txt"
    rulings.write_text(f"link {ids['rivers']} - 1 Rivers of London\n", encoding="utf-8")
    first, _report = links_backfill._dry_run(tmp_path, "links.json", "--corrections", str(rulings))
    assert links_backfill._apply(first) == 0
    _path, before = links_backfill._dry_run(tmp_path, "before.json")
    asked = len(hardcover.asked), len(second.asked)
    links = links_backfill._snapshot(manager)["work_series"]

    _dry_run(tmp_path, "titles")
    assert _consume(tmp_path, "--apply", "titles") == 0
    titles = _titles(manager, ids)
    assert [titles[key] for key in ("unsouled", "serial", "rivers", "blackflame")] == [
        "Unsouled",
        "A Web Serial",
        "Midnight Riot",
        "Blackflame (Cradle, #4)",  # its label lost the vote, so no link says it
    ]

    _path, after = links_backfill._dry_run(tmp_path, "after.json")

    assert before["operations"] == after["operations"] == []
    assert after["summary"]["works_by_class"] == before["summary"]["works_by_class"]
    assert after["summary"]["disputes_by_outcome"] == before["summary"]["disputes_by_outcome"]
    assert after["summary"]["report_only"] == before["summary"]["report_only"]
    assert (len(hardcover.asked), len(second.asked)) == asked, "a kept answer was asked for again"
    assert links_backfill._snapshot(manager)["work_series"] == links


@pytest.mark.parametrize("holder", ["survivor", "loser", None])
def test_a_works_merge_adds_no_label_that_the_links_say(manager, tmp_path, holder):
    """The survivor is the bare copy. Whichever of the two holds the link, the survivor ends up with it."""
    link = [("The Empyrean", 1, None, "hardcover")]
    ids = _add(
        manager,
        {
            "survivor": ("Fourth Wing", YARROS, link if holder == "survivor" else []),
            "loser": (WING, YARROS, link if holder == "loser" else []),
        },
    )
    with manager.get_session() as session:
        session.execute(update(Work).where(Work.id == ids["survivor"]).values(deep_enriched_at=text("now()")))
    with manager.get_session() as session:
        (composition,) = dedup_backfill.plan_works_merge_apply(session)
        assert composition.survivor_id == ids["survivor"]
        assert composition.retitle == (WING if holder is None else None)


def test_a_bare_work_is_not_merged_with_a_title_that_says_another_volume(manager):
    _add(
        manager,
        {
            "first": ("Omnibus", "Terry Goodkind", [("Sword of Truth", 1, 3, "hardcover")]),
            "second": ("Omnibus (Sword of Truth, #4-6)", "Terry Goodkind", []),
        },
    )
    with manager.get_session() as session:
        clusters = dedup_backfill.plan_works_merge(session)
    assert dedup_backfill.applyable_works_merge_clusters(clusters) == []
    assert len(clusters.conflict_blocked) == 1


def test_a_title_no_two_updates_can_race_is_replaced_only_where_it_still_stands(manager):
    """The UPDATE itself, on Postgres: the types of its VALUES, and a title that moved."""
    ids = _add(manager)
    with manager.get_session() as session:
        done = session.execute(
            retitle.update_titles_statement(
                [(ids["wing"], WING, "Fourth Wing"), (ids["iron"], "Not its title", "Iron Flame"), (uuid4(), "x", "y")]
            )
        ).all()
        assert [row[0] for row in done] == [ids["wing"]]
    titles = _titles(manager, ids)
    assert (titles["wing"], titles["iron"]) == ("Fourth Wing", IRON)


def test_the_dry_run_leaves_a_series_that_is_none_out(manager, tmp_path):
    """Ruled "not a series" since: its links are gone, and one written at that moment does not count."""
    ids = _add(manager, {"forest": ("Don't Let the Forest In (Don't Let The Forest In, #1)", "CG Drews", [])})
    with manager.engine.begin() as connection:
        row = uuid4()
        connection.execute(
            insert(service.SERIES).values(
                id=row,
                name="Don't Let The Forest In",
                match_key="dont let the forest in",
                not_a_series_at=text("now()"),
            )
        )
        connection.execute(
            insert(service.WORK_SERIES).values(
                work_id=ids["forest"], series_id=row, position=Decimal(1), position_text="1", is_compilation=False,
                source="hardcover",
            )
        )  # fmt: skip
    report = _dry_run(tmp_path)
    assert report["operations"] == []
    assert [item["reason"] for item in report["left_alone"]] == [retitle.NOT_IN_THE_SERIES]
