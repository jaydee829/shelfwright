"""The trope clean-up tool without a database (GH #377, ADR-135): which tropes the genre-and-mood rule
selects, how an explicit list resolves, what a row counts, the report and its fingerprint, and every
drift the apply and the undo refuse on. The real command-line round trip against Postgres is in
test/integration/test_trope_cleanup_db.py (CI only)."""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import OperationalError

from agentic_librarian.etl import report_store
from agentic_librarian.etl import trope_cleanup as tc
from agentic_librarian.etl.merge_repair import DriftError, PlanError, RepairRefusedError, ReportError
from agentic_librarian.trope_vocab import service

GENERATED = "2026-12-29T12:00:00+00:00"
DATABASE = "localhost:5432/test"


class Book:
    """Builds a catalog: works with tags, tropes, links."""

    def __init__(self) -> None:
        self.tropes: dict[UUID, tc.TropeFacts] = {}
        self.works: dict[UUID, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        self.links: list[tuple[UUID, UUID, bool]] = []

    def works_with(self, count: int, *, genres=(), moods=()) -> list[UUID]:
        ids = [uuid4() for _ in range(count)]
        for work_id in ids:
            self.works[work_id] = (tuple(genres), tuple(moods))
        return ids

    def trope(self, name: str, *, status="approved", alias_to=None, description="d", embedded=True) -> UUID:
        trope_id = uuid4()
        self.tropes[trope_id] = tc.TropeFacts(trope_id, name, status, alias_to, description, embedded)
        return trope_id

    def link(self, trope_id: UUID, work_ids, *, justified=True) -> None:
        self.links.extend((trope_id, work_id, justified) for work_id in work_ids)

    def catalog(self) -> tc.Catalog:
        return tc.Catalog(dict(self.tropes), dict(self.works), list(self.links))


def _selected(catalog: tc.Catalog, min_works: int = 10) -> set[str]:
    return {row.name for row in tc.make_plan(catalog, tc.genre_mood_inputs(min_works)).rows}


# --- the genre-and-mood rule ----------------------------------------------------------------------------


def test_the_rule_selects_a_word_ten_works_carry_and_not_one_nine_carry():
    book = Book()
    book.works_with(10, genres=["Romance"])
    book.works_with(9, genres=["Fantasy"])
    book.trope("Romance")
    book.trope("Fantasy")
    assert _selected(book.catalog()) == {"Romance"}
    assert _selected(book.catalog(), min_works=9) == {"Romance", "Fantasy"}


def test_a_mood_counts_like_a_genre_and_a_work_that_carries_both_counts_once():
    book = Book()
    book.works_with(10, moods=["dark"])
    book.works_with(6, genres=["Cozy"])
    book.works_with(4, moods=["cozy"])
    book.works_with(5, genres=["Heist"], moods=["heist"])
    book.trope("Dark")
    book.trope("Cozy")
    book.trope("Heist")
    plan = tc.make_plan(book.catalog(), tc.genre_mood_inputs(10))
    assert {row.name for row in plan.rows} == {"Dark", "Cozy"}
    cozy = next(row for row in plan.rows if row.name == "Cozy")
    assert (cozy.why["genre_works"], cozy.why["mood_works"], cozy.why["works_with_the_word"]) == (6, 4, 10)


def test_case_spaces_and_punctuation_are_ignored_but_a_longer_name_is_another_name():
    book = Book()
    book.works_with(10, genres=["Science Fiction", "Romance", "Action & Adventure"])
    book.trope("science-fiction")
    book.trope("ACTION AND ADVENTURE")  # "and" is a word, not punctuation
    book.trope("Romance of the Three Kingdoms")
    book.trope("Romantic Subplot")
    assert _selected(book.catalog()) == {"science-fiction"}


def test_only_approved_tropes_are_selected_and_justification_never_decides():
    book = Book()
    works = book.works_with(12, genres=["Mystery", "Fantasy"], moods=["Tense", "Realm"])
    mystery = book.trope("Mystery")
    book.link(mystery, works[:3], justified=True)
    tense = book.trope("Tense")
    book.link(tense, works, justified=False)
    book.trope("Fantasy", status="rejected")
    book.trope("Realm", status="proposed")
    assert _selected(book.catalog()) == {"Mystery", "Tense"}


def test_a_trope_without_an_embedding_is_refused_because_its_undo_would_need_one():
    book = Book()
    book.works_with(10, genres=["Romance"])
    book.trope("Romance", embedded=False)
    with pytest.raises(PlanError, match="no embedding"):
        tc.make_plan(book.catalog(), tc.genre_mood_inputs(10))


def test_the_threshold_must_be_a_positive_number():
    with pytest.raises(PlanError, match="at least 1"):
        tc.genre_mood_inputs(0)


# --- what a row counts ----------------------------------------------------------------------------------


def test_a_row_counts_all_justified_on_works_with_the_word_and_justified_on_works_without():
    book = Book()
    tagged = book.works_with(10, genres=["Romance"])
    untagged = book.works_with(5, genres=["Thriller"])
    romance = book.trope("Romance", description="A love affair that is forbidden")
    book.link(romance, tagged[:4], justified=False)
    book.link(romance, tagged[4:6], justified=True)
    book.link(romance, untagged[:3], justified=True)
    book.link(romance, untagged[3:], justified=False)
    (row,) = tc.make_plan(book.catalog(), tc.genre_mood_inputs(10)).rows
    assert row.to_json() == {
        "operation": "remove",
        "trope_id": str(romance),
        "name": "Romance",
        "status": "approved",
        "alias_to": None,
        "description": "A love affair that is forbidden",
        "has_embedding": True,
        "links": 11,
        "justified_links": 5,
        "links_on_works_with_the_word": 6,
        "justified_links_on_works_without_the_word": 3,
        "why": {"word": "romance", "genre_works": 10, "mood_works": 0, "works_with_the_word": 10},
    }


def test_the_plan_counts_the_works_it_would_leave_with_no_approved_trope():
    book = Book()
    works = book.works_with(10, genres=["Romance"])
    romance = book.trope("Romance")
    real = book.trope("Forbidden Love")
    book.link(romance, works)
    book.link(real, works[:7])
    gone = book.trope("Old Word", status="rejected")
    book.link(gone, works[7:8])
    plan = tc.make_plan(book.catalog(), tc.genre_mood_inputs(10))
    assert plan.left_without_trope == tuple(sorted(map(str, works[7:])))
    assert plan.catalog_size == {"works": 10, "tropes": 3, "approved_tropes": 2, "links": 18}


# --- the explicit list ----------------------------------------------------------------------------------


def _listed(book: Book, *lines: str) -> set[str]:
    entries = tc.parse_list("\n".join(lines))
    return {row.name for row in tc.make_plan(book.catalog(), tc.list_inputs(entries)).rows}


def test_a_list_takes_ids_and_exact_names_and_skips_comments_and_blank_lines():
    book = Book()
    slash = book.trope("The MacGuffin / Legendary Creature")
    book.trope("Psychological")
    book.trope("Amateur Sleuths")
    assert _listed(book, "# the owner's picks", "", str(slash), "  Psychological  ") == {
        "The MacGuffin / Legendary Creature",
        "Psychological",
    }


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        pytest.param(["Psychologcal"], "no trope is named 'Psychologcal'", id="unknown-name"),
        pytest.param(["psychological"], "differs from 'Psychological'", id="case-only-is-not-exact"),
        pytest.param([str(UUID(int=7))], "no trope has id", id="unknown-id"),
        pytest.param(["Psychological", "Psychological"], "listed twice", id="duplicate-name"),
        pytest.param(["Psychological", "{psych}"], "listed twice", id="name-and-its-id"),
        pytest.param(["Fantasy"], "is rejected", id="already-rejected"),
        pytest.param(["Cozy"], "more than one trope", id="ambiguous"),
        pytest.param([], "the list names no trope", id="empty"),
    ],
)
def test_a_list_refuses_the_whole_plan(lines, message):
    book = Book()
    psych = book.trope("Psychological")
    book.trope("Fantasy", status="rejected")
    book.trope("Cozy")
    book.trope("cozy!")
    lines = [line.replace("{psych}", str(psych)) for line in lines]
    with pytest.raises(PlanError, match=message):
        _listed(book, *lines)


# --- the report -----------------------------------------------------------------------------------------


def _plan() -> tuple[Book, tc.Plan]:
    book = Book()
    works = book.works_with(10, genres=["Romance"], moods=["Dark"])
    book.link(book.trope("Romance"), works[:3])
    book.link(book.trope("Dark"), works[3:5], justified=False)
    book.trope("Found Family")
    return book, tc.make_plan(book.catalog(), tc.genre_mood_inputs(10))


def _report_text() -> str:
    return tc.serialize_report(_plan()[1], generated_at=GENERATED, database=DATABASE)


def test_a_report_says_what_it_was_computed_from_and_reads_back_as_written():
    text = _report_text()
    payload = json.loads(text)
    assert payload["tool"] == tc.TOOL_NAME and payload["generated_at"] == GENERATED
    assert payload["database"] == DATABASE
    assert payload["inputs"] == {"rule": "genre_mood_words", "min_works": 10}
    assert payload["catalog"] == {"works": 10, "tropes": 3, "approved_tropes": 3, "links": 5}
    assert payload["summary"]["operations"] == 2 and payload["summary"]["links"] == 5
    assert [row["name"] for row in payload["rows"]] == ["Dark", "Romance"]
    report = tc.parse_report(text)
    assert report.inputs == payload["inputs"] and report.fingerprint == payload["fingerprint"]
    assert [row.to_json() for row in report.rows] == payload["rows"]


def _edited(change) -> str:
    payload = json.loads(_report_text())
    change(payload)
    return json.dumps(payload, indent=2)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(lambda p: p["rows"][0].update(links=99), "edited after it was written", id="a-count"),
        pytest.param(lambda p: p["rows"][0].update(name="Darkness"), "edited after it was written", id="a-name"),
        pytest.param(lambda p: p["rows"][1]["why"].update(genre_works=1), "edited after", id="its-evidence"),
        pytest.param(lambda p: p["rows"].pop(), "edited after it was written", id="a-row-dropped"),
        pytest.param(lambda p: p["inputs"].update(min_works=1), "edited after it was written", id="the-inputs"),
        pytest.param(lambda p: p["rows"][0].update(operation="alias"), "operation 'alias'", id="the-operation"),
        pytest.param(lambda p: p.update(tool="retitle-works-300"), "not a trope clean-up report", id="tool"),
        pytest.param(lambda p: p["rows"].append(p["rows"][0]), "listed more than once", id="a-row-twice"),
    ],
)
def test_an_edited_report_is_refused(change, message):
    with pytest.raises(ReportError, match=message):
        tc.parse_report(_edited(change))


def test_an_operation_edited_with_its_fingerprint_recomputed_is_still_refused():
    def change(payload):
        payload["rows"][0]["operation"] = "alias"
        rows = [tc.Row.from_json(row, check_operation=False) for row in payload["rows"]]
        payload["fingerprint"] = tc.fingerprint(payload["inputs"], rows)

    with pytest.raises(ReportError, match="operation 'alias'"):
        tc.parse_report(_edited(change))


def test_two_plans_never_share_a_file_and_the_first_stays_as_written(tmp_path):
    _book, plan = _plan()
    where = str(tmp_path / "plan.json")
    tc.write_plan(plan, where, generated_at=GENERATED, database=DATABASE)
    first = (tmp_path / "plan.json").read_bytes(), (tmp_path / "plan.md").read_bytes()
    with pytest.raises(RepairRefusedError, match="already exists"):
        tc.write_plan(plan, where, generated_at="2026-12-29T12:00:00.5+00:00", database=DATABASE)
    assert ((tmp_path / "plan.json").read_bytes(), (tmp_path / "plan.md").read_bytes()) == first
    # The reading list is checked before the report is written: no report without its table.
    (tmp_path / "other.md").write_text("someone's notes", encoding="utf-8")
    with pytest.raises(RepairRefusedError, match="already exists"):
        tc.write_plan(plan, str(tmp_path / "other.json"), generated_at=GENERATED, database=DATABASE)
    assert not (tmp_path / "other.json").exists()


def test_the_reading_list_has_a_line_a_trope_with_its_counts_and_id():
    _book, plan = _plan()
    text = tc.reading_list(plan, generated_at=GENERATED, database=DATABASE)
    romance = next(row for row in plan.rows if row.name == "Romance")
    assert f"| Romance | 3 | 3 | 3 | 0 | 10 | 10 | d | {romance.trope_id} |" in text
    assert "Nothing was changed" in text and "genre or mood on 10 or more works" in text


# --- drift ----------------------------------------------------------------------------------------------


def _report_and_book() -> tuple[tc.Report, Book]:
    book, plan = _plan()
    return tc.parse_report(tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE)), book


def _drift(report: tc.Report, book: Book) -> str:
    with pytest.raises(DriftError) as refused:
        tc.check_apply(report, book.catalog())
    return str(refused.value)


def test_the_catalog_as_planned_is_no_drift():
    report, book = _report_and_book()
    assert [row.name for row in tc.check_apply(report, book.catalog())] == ["Dark", "Romance"]


def test_a_link_added_since_the_plan_is_drift_and_named():
    report, book = _report_and_book()
    romance = next(t for t in book.tropes.values() if t.name == "Romance")
    book.link(romance.id, book.works_with(1, genres=["Thriller"]))
    message = _drift(report, book)
    assert "'Romance'" in message and "links: 3 -> 4" in message
    assert "justified_links_on_works_without_the_word: 0 -> 1" in message


def test_a_renamed_trope_is_drift():
    report, book = _report_and_book()
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark!", dark.status, None, dark.description, True)
    assert "name: 'Dark' -> 'Dark!'" in _drift(report, book)


def test_a_trope_already_rejected_is_drift_not_a_no_op():
    report, book = _report_and_book()
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark", "rejected", None, dark.description, True)
    assert "status: 'approved' -> 'rejected'" in _drift(report, book)


def test_an_alias_or_a_description_changed_since_is_drift():
    report, book = _report_and_book()
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    other = uuid4()
    book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark", "approved", other, "new words", True)
    message = _drift(report, book)
    assert f"alias_to: None -> '{other}'" in message and "description: 'd' -> 'new words'" in message


def test_a_trope_gone_since_is_drift():
    report, book = _report_and_book()
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    del book.tropes[dark.id]
    book.links = [link for link in book.links if link[0] != dark.id]
    assert "no longer exists" in _drift(report, book)


def test_a_trope_the_rule_selects_now_and_did_not_then_is_drift():
    report, book = _report_and_book()
    book.trope("Romance!")
    assert "now selected, not in the report" in _drift(report, book) and "Romance!" in _drift(report, book)


def test_a_trope_the_rule_no_longer_selects_is_drift():
    report, book = _report_and_book()
    book.works = dict.fromkeys(book.works, (("Romance",), ()))  # nobody carries "Dark" any more
    assert "no longer selected" in _drift(report, book)


def test_a_list_entry_that_no_longer_resolves_is_drift():
    book = Book()
    psych = book.trope("Psychological")
    plan = tc.make_plan(book.catalog(), tc.list_inputs(("Psychological",)))
    report = tc.parse_report(tc.serialize_report(plan, generated_at=GENERATED, database=DATABASE))
    book.trope("psychological")  # the name is now ambiguous
    assert "the inputs no longer resolve" in _drift(report, book)
    assert psych


# --- undo -----------------------------------------------------------------------------------------------


def _applied(report: tc.Report, book: Book) -> dict[UUID, tuple[str, str, str]]:
    for row in report.rows:
        old = book.tropes[UUID(row.trope_id)]
        book.tropes[old.id] = tc.TropeFacts(old.id, old.name, "rejected", None, old.description, True)
    return {UUID(row.trope_id): ("remove", "owner", tc.removal_reason(report)) for row in report.rows}


def test_the_undo_takes_back_exactly_the_applied_rows():
    report, book = _report_and_book()
    last = _applied(report, book)
    plan = tc.check_undo(report, book.catalog(), last)
    assert [row.name for row in plan.rows] == ["Dark", "Romance"] and plan.left == [] and plan.grown == []


def test_links_and_a_description_gained_since_the_apply_are_reported_not_refused():
    """Review of #390, F2: the scout lookup and the fallback writer still link a removed row by its exact name,
    and fill its empty description; the first import after an apply must not make the undo refuse."""
    report, book = _report_and_book()
    last = _applied(report, book)
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark", "rejected", None, "a mood", True)
    book.link(dark.id, book.works_with(1))
    plan = tc.check_undo(report, book.catalog(), last)
    assert [row.name for row in plan.rows] == ["Dark", "Romance"] and plan.left == []
    (grown,) = plan.grown
    assert grown.startswith(f"'Dark' ({dark.id}):")
    assert "links: 2 -> 3" in grown and "description: 'd' -> 'a mood'" in grown


@pytest.mark.parametrize(
    ("change", "why"),
    [
        pytest.param(
            "accepted", "its last decision is not this report's removal (it is: accept by owner)", id="accepted"
        ),
        pytest.param("renamed", "renamed to 'Darkness'", id="renamed"),
        pytest.param("aliased", "is rejected with alias", id="aliased"),
        pytest.param(
            "removed-again",
            "its last decision is not this report's removal (it is: remove by owner)",
            id="other-removal",
        ),
        pytest.param("gone", "no longer exists", id="gone"),
    ],
)
def test_a_trope_that_fails_a_structural_fact_is_left_and_listed_and_the_rest_are_undone(change, why):
    report, book = _report_and_book()
    last = _applied(report, book)
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    if change == "accepted":
        book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark", "approved", None, "d", True)
        last[dark.id] = ("accept", "owner", "Back by hand.")
    elif change == "renamed":
        book.tropes[dark.id] = tc.TropeFacts(dark.id, "Darkness", "rejected", None, "d", True)
    elif change == "aliased":
        book.tropes[dark.id] = tc.TropeFacts(dark.id, "Dark", "rejected", uuid4(), "d", True)
    elif change == "removed-again":
        last[dark.id] = ("remove", "owner", "removed by hand for another reason")
    else:
        del book.tropes[dark.id]
    plan = tc.check_undo(report, book.catalog(), last)
    assert [row.name for row in plan.rows] == ["Romance"]
    assert [(row.name, reason) for row, reason in plan.left] == [("Dark", plan.left[0][1])]
    assert why in plan.left[0][1]


def test_the_undo_refuses_when_no_trope_can_be_re_approved():
    report, book = _report_and_book()
    last = _applied(report, book)
    for trope_id in list(last):
        last[trope_id] = ("accept", "owner", "Back by hand.")
    with pytest.raises(RepairRefusedError, match="no trope of the report can be re-approved"):
        tc.check_undo(report, book.catalog(), last)


def test_the_removal_reason_names_the_report_and_fits_the_log():
    report, _book = _report_and_book()
    reason = tc.removal_reason(report)
    assert report.fingerprint[:16] in reason and "GH #377" in reason
    assert len(reason) <= service.REASON_MAX


# --- the owner's exceptions to the rule, and the works it leaves bare (review of #390) -------------------


def test_the_rule_minus_the_owners_exceptions_is_a_file_and_a_fresh_plan():
    book = Book()
    book.works_with(10, genres=["Romance", "Magic"], moods=["Dark"])
    magic = book.trope("Magic")
    book.trope("Romance")
    book.trope("Dark")
    inputs = tc.genre_mood_inputs(10, tc.parse_list(f"# keep these\nRomance\n{magic}\n"))
    assert inputs == {"rule": "genre_mood_words", "min_works": 10, "except": ["Romance", str(magic)]}
    assert {row.name for row in tc.make_plan(book.catalog(), inputs).rows} == {"Dark"}
    assert tc.genre_mood_inputs(10) == {"rule": "genre_mood_words", "min_works": 10}


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        pytest.param(["Found Family"], "is not selected by the rule", id="not-selected"),
        pytest.param(["Romanse"], "no trope is named 'Romanse'", id="unknown"),
        pytest.param(["Romance", "Romance"], "listed twice", id="twice"),
    ],
)
def test_an_exception_that_does_not_name_a_selected_trope_refuses_the_plan(entries, message):
    book = Book()
    book.works_with(10, genres=["Romance"])
    book.trope("Romance")
    book.trope("Found Family")
    with pytest.raises(PlanError, match=message):
        tc.make_plan(book.catalog(), tc.genre_mood_inputs(10, entries))


def test_the_works_left_bare_are_counted_again_at_apply_and_any_change_refuses():
    """Review of #390, F4: the owner approves on this number."""
    book = Book()
    works = book.works_with(10, genres=["Romance"])
    book.link(book.trope("Romance"), works[:2])
    real = book.trope("Forbidden Love")
    book.link(real, works[:2])
    report = tc.parse_report(
        tc.serialize_report(
            tc.make_plan(book.catalog(), tc.genre_mood_inputs(10)), generated_at=GENERATED, database=DATABASE
        )
    )
    assert report.left_without_trope == ()
    book.links = [link for link in book.links if not (link[0] == real and link[1] == works[0])]
    assert "works left with no approved trope: 0 in the report, 1 now" in _drift(report, book)


def test_the_works_left_bare_are_in_the_fingerprint():
    payload = json.loads(_report_text())
    payload["works_left_without_an_approved_trope"] = [str(uuid4())]
    with pytest.raises(ReportError, match="edited after it was written"):
        tc.parse_report(json.dumps(payload))


def test_the_table_the_owner_reads_names_the_sha256_of_its_report(tmp_path):
    _book, plan = _plan()
    data = tc.write_plan(plan, str(tmp_path / "plan.json"), generated_at=GENERATED, database=DATABASE)
    first = (tmp_path / "plan.md").read_text(encoding="utf-8").splitlines()[:4]
    assert any(report_store.sha256(data) in line for line in first)


def test_a_report_is_not_left_without_its_table(tmp_path, monkeypatch):
    _book, plan = _plan()
    real = report_store.create

    def fail_on_table(where, data):
        if where.endswith(".md"):
            raise report_store.ReportStoreError("disk full")
        real(where, data)

    monkeypatch.setattr(report_store, "create", fail_on_table)
    with pytest.raises(RepairRefusedError, match="disk full"):
        tc.write_plan(plan, str(tmp_path / "plan.json"), generated_at=GENERATED, database=DATABASE)
    assert not (tmp_path / "plan.json").exists()


# --- PostgreSQL statements (executed in test_trope_cleanup_db.py) ---------------------------------------


def test_the_apply_locks_compile_to_the_statements_meant():
    dialect = postgresql.dialect()
    assert str(tc.LOCK_TABLES.compile(dialect=dialect)) == (
        "LOCK TABLE works, tropes, work_tropes IN SHARE ROW EXCLUSIVE MODE"
    )
    assert "pg_try_advisory_xact_lock(%(namespace)s, hashtext('trope-cleanup-apply'))" in str(
        tc.TOOL_LOCK.compile(dialect=dialect)
    )
    assert tc.LOCK_NAMESPACE not in (service.DECISION_LOCK_NAMESPACE, 301, 302, 303)


def test_the_last_decision_query_takes_one_row_a_trope_newest_first():
    sql = str(tc.last_decisions_select([uuid4()]).compile(dialect=postgresql.dialect()))
    assert "DISTINCT ON (trope_decisions.trope_id)" in sql
    assert "ORDER BY trope_decisions.trope_id, trope_decisions.decided_at DESC, trope_decisions.id DESC" in sql


# --- the command line -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        pytest.param(["apply", "--report", "r.json", "--backup-id", "1"], "--expect-report-sha256", id="no-pin"),
        pytest.param(
            ["apply", "--report", "r.json", "--expect-report-sha256", "a" * 64], "--backup-id", id="no-backup"
        ),
        pytest.param(
            ["apply", "--report", "r.json", "--expect-report-sha256", "a" * 64, "--backup-id", " "],
            "--backup-id",
            id="blank-backup",
        ),
        pytest.param(["undo", "--report", "r.json"], "--expect-report-sha256", id="undo-no-pin"),
    ],
)
def test_apply_and_undo_refuse_without_their_pins_before_reading_anything(argv, message, capsys):
    class NoDatabase:
        class engine:  # noqa: N801 - stands in for DatabaseManager.engine
            class dialect:  # noqa: N801
                name = "postgresql"

            @staticmethod
            def dispose() -> None:
                pass

        def get_session(self):  # pragma: no cover - must not be reached
            raise AssertionError("a refused run opened a session")

    assert tc.main(argv, db_manager=NoDatabase()) == 1
    assert message in capsys.readouterr().out


def test_plan_takes_a_rule_or_a_list_never_both():
    with pytest.raises(SystemExit):
        tc.build_parser().parse_args(["plan", "--report", "r.json", "--rule", "genre-mood-words", "--list", "f"])
    with pytest.raises(SystemExit):
        tc.build_parser().parse_args(["plan", "--report", "r.json"])


def test_the_pin_is_the_sha256_of_the_report_bytes():
    text = _report_text().encode("utf-8")
    assert report_store.sha256(text) != tc.parse_report(text.decode("utf-8")).fingerprint


# --- the apply's order of statements, and a commit whose outcome is unknown (review of #390, F5 and F6) ---


class _Result:
    def __init__(self, statement: str = "") -> None:
        self.statement = statement

    def scalar(self):
        return "on" if "transaction_read_only" in self.statement else True

    def scalar_one(self):
        return datetime(2026, 12, 29, tzinfo=UTC)


class _RecordingSession:
    """Counts what reaches the database, in order: the house probe (`test_two_phase_sessions.py`)."""

    def __init__(self, events: list[str]) -> None:
        self.events = events

    def get_bind(self):
        return SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def execute(self, statement, params=None):
        self.events.append(" ".join(str(statement).split()))
        return _Result(self.events[-1])

    def rollback(self) -> None:
        self.events.append("ROLLBACK")


class _RecordingManager:
    def __init__(self, events: list[str], commit_error: Exception | None = None) -> None:
        self.events, self.commit_error = events, commit_error
        self.engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)

    @contextmanager
    def get_session(self):
        yield _RecordingSession(self.events)
        if self.commit_error is not None:
            raise self.commit_error
        self.events.append("COMMIT")


def _wire_apply(monkeypatch, events: list[str]) -> tc.Report:
    report, book = _report_and_book()
    monkeypatch.setattr(tc, "_reviewed", lambda db_manager, args: (report, "a" * 64))
    monkeypatch.setattr(tc, "_refuse_taken", lambda where: None)
    monkeypatch.setattr(tc, "load_catalog", lambda session: events.append("LOAD") or book.catalog())
    monkeypatch.setattr(tc.service, "remove", lambda session, trope_id, reason: events.append("REMOVE"))
    monkeypatch.setattr(tc, "_read_back", lambda *args: events.append("READ BACK"))
    monkeypatch.setattr(tc, "_record", lambda where, payload: events.append("RECORD"))
    return report


_APPLY = ["apply", "--report", "r.json", "--expect-report-sha256", "a" * 64, "--backup-id", "1797247701269"]


def test_the_apply_locks_in_order_reads_back_and_only_then_commits(monkeypatch, capsys):
    events: list[str] = []
    report = _wire_apply(monkeypatch, events)
    assert tc.main(_APPLY, db_manager=_RecordingManager(events)) == 0

    def at(predicate) -> int:
        return next(i for i, event in enumerate(events) if predicate(event))

    timeout = at(lambda e: e == "SET LOCAL lock_timeout = '10s'")
    tool = at(lambda e: "trope-cleanup-apply" in e)
    decisions = at(lambda e: e.startswith("SELECT pg_advisory_xact_lock("))
    tables = at(lambda e: e == "LOCK TABLE works, tropes, work_tropes IN SHARE ROW EXCLUSIVE MODE")
    assert timeout < tool < decisions < tables < at(lambda e: e == "LOAD") < at(lambda e: e == "REMOVE")
    assert events[-4:] == ["REMOVE", "READ BACK", "COMMIT", "RECORD"]
    out = capsys.readouterr().out
    assert out.count("Backup id: 1797247701269") == 2 and out.count(f"Fingerprint: {report.fingerprint}") == 2
    assert out.index("Backup id") < out.index("APPLIED")


def test_an_error_at_commit_says_the_state_is_unknown_not_that_nothing_changed(monkeypatch, capsys):
    events: list[str] = []
    _wire_apply(monkeypatch, events)
    lost = OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))
    assert tc.main(_APPLY, db_manager=_RecordingManager(events, commit_error=lost)) == 2
    out = capsys.readouterr().out
    assert "state is unknown" in out and "plan" in out and "nothing was changed" not in out
    assert "RECORD" not in events and "Backup id: 1797247701269" in out


def test_an_error_before_the_commit_still_says_nothing_was_changed(monkeypatch, capsys):
    events: list[str] = []
    _wire_apply(monkeypatch, events)

    def broken(session, trope_id, reason):
        raise OperationalError("UPDATE", {}, Exception("deadlock detected"))

    monkeypatch.setattr(tc.service, "remove", broken)
    assert tc.main(_APPLY, db_manager=_RecordingManager(events)) == 1
    assert "nothing was changed" in capsys.readouterr().out and "COMMIT" not in events


def _wire_undo(monkeypatch, events: list[str]) -> tc.Report:
    report, book = _report_and_book()
    last = _applied(report, book)
    dark = next(t for t in book.tropes.values() if t.name == "Dark")
    book.link(dark.id, book.works_with(1))  # a link a later import added to the removed row
    romance = next(t for t in book.tropes.values() if t.name == "Romance")
    last[romance.id] = ("accept", "owner", "Back by hand.")
    monkeypatch.setattr(tc, "_reviewed", lambda db_manager, args: (report, "a" * 64))
    monkeypatch.setattr(tc, "_refuse_taken", lambda where: None)
    monkeypatch.setattr(tc, "load_catalog", lambda session: events.append("LOAD") or book.catalog())
    monkeypatch.setattr(tc, "load_last_decisions", lambda session, ids: events.append("LAST") or last)
    monkeypatch.setattr(tc.service, "decide", lambda session, trope_id, *a, **k: events.append("ACCEPT"))
    monkeypatch.setattr(tc, "_read_back", lambda *args: events.append("READ BACK"))
    monkeypatch.setattr(tc, "_record", lambda where, payload: events.append("RECORD"))
    return report


_UNDO = ["undo", "--report", "r.json", "--expect-report-sha256", "a" * 64]


def _lists(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("  ")]


def test_the_undo_locks_in_order_reads_back_and_only_then_commits(monkeypatch, capsys):
    """Review of #390, N3: the undo's read-back, like the apply's, runs before the commit."""
    events: list[str] = []
    _wire_undo(monkeypatch, events)
    assert tc.main(_UNDO, db_manager=_RecordingManager(events)) == 0

    def at(predicate) -> int:
        return next(i for i, event in enumerate(events) if predicate(event))

    timeout = at(lambda e: e == "SET LOCAL lock_timeout = '10s'")
    tool = at(lambda e: "trope-cleanup-apply" in e)
    decisions = at(lambda e: e.startswith("SELECT pg_advisory_xact_lock("))
    tables = at(lambda e: e == "LOCK TABLE works, tropes, work_tropes IN SHARE ROW EXCLUSIVE MODE")
    assert timeout < tool < decisions < tables < at(lambda e: e == "LOAD") < at(lambda e: e == "ACCEPT")
    assert events[-4:] == ["ACCEPT", "READ BACK", "COMMIT", "RECORD"]
    assert events.count("ACCEPT") == 1  # Romance was accepted by hand and is left


def test_an_undo_dry_run_prints_what_the_undo_would_and_changes_nothing(monkeypatch, capsys):
    """Review of #390, N2: a partial undo is seen before it commits."""
    events: list[str] = []
    _wire_undo(monkeypatch, events)
    assert tc.main([*_UNDO, "--dry-run"], db_manager=_RecordingManager(events)) == 0
    dry = capsys.readouterr().out
    assert events[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
    assert "SHOW transaction_read_only" in events and "ROLLBACK" in events
    assert not [e for e in events if "LOCK" in e or "advisory" in e or e in ("ACCEPT", "READ BACK", "RECORD")]
    assert "nothing was changed" in dry

    events.clear()
    assert tc.main(_UNDO, db_manager=_RecordingManager(events)) == 0
    real = capsys.readouterr().out
    assert _lists(dry) == _lists(real)
    assert any("approved again: 'Dark'" in line for line in _lists(real))
    assert any("'Romance'" in line and "accept by owner" in line for line in _lists(real))
    assert any("links: 2 -> 3" in line for line in _lists(real))


def test_an_except_file_with_no_entry_refuses_before_anything_is_read(tmp_path, capsys):
    """Review of #390, N1: an --except file of comments only must not plan the plain rule."""
    empty = tmp_path / "keep.txt"
    empty.write_text("# none yet\n\n", encoding="utf-8")

    class NoDatabase:
        engine = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"), dispose=lambda: None)

        def get_session(self):  # pragma: no cover - must not be reached
            raise AssertionError("a refused plan opened a session")

    argv = ["plan", "--rule", "genre-mood-words", "--except", str(empty), "--report", str(tmp_path / "p.json")]
    assert tc.main(argv, db_manager=NoDatabase()) == 1
    assert "names no trope" in capsys.readouterr().out
    assert not (tmp_path / "p.json").exists()


def test_an_undo_dry_run_refuses_a_transaction_that_is_not_read_only(monkeypatch, capsys):
    events: list[str] = []
    _wire_undo(monkeypatch, events)
    monkeypatch.setattr(_Result, "scalar", lambda self: "off" if "transaction_read_only" in self.statement else True)
    assert tc.main([*_UNDO, "--dry-run"], db_manager=_RecordingManager(events)) == 1
    assert "not READ ONLY" in capsys.readouterr().out and "LOAD" not in events


def test_an_unknown_commit_says_how_to_tell_for_each_operation_and_input(monkeypatch, capsys):
    """Codex review of #390: "0 tropes selected means it landed" is wrong for an undo (a landed undo makes
    them selectable again) and for a --list report (its re-plan refuses). The decisions log tells in every case."""
    lost = OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))
    events: list[str] = []
    report = _wire_undo(monkeypatch, events)
    assert tc.main(_UNDO, db_manager=_RecordingManager(events, commit_error=lost)) == 2
    undo = capsys.readouterr().out
    assert "state is unknown" in undo and tc.undo_reason(report) in undo and "accept" in undo
    assert "0 tropes selected means" not in undo

    events.clear()
    report = _wire_apply(monkeypatch, events)
    assert tc.main(_APPLY, db_manager=_RecordingManager(events, commit_error=lost)) == 2
    apply = capsys.readouterr().out
    assert f"report {report.fingerprint[:16]}:" in apply and "remove" in apply
    assert "--rule report" in apply and "--list report" in apply
