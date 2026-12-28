"""Hold-out reader variants and the hold-out grader, without a database.

The variant copy's SQL is compile-inspected with the Postgres dialect (its execution is
``test/integration/test_evals_holdout_db.py``); the scorers run on hand-built records; the
two search tools' results are built by the tools' own code, so a renamed key fails here.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import fields
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from agentic_librarian.db.models import Base
from agentic_librarian.evals import cli, cli_db, holdout, runner, scorers, suite
from agentic_librarian.evals.cases import Case
from agentic_librarian.evals.config import EvalConfig, SpendLedger
from agentic_librarian.evals.guard import NotAnEvalDatabaseError
from agentic_librarian.evals.records import CaseRecord, HoldoutTruth, Pick, ReaderState, StepRecord, ToolCall

ORIGINAL = UUID("00000000-0000-4000-8000-0000000000a1")
VARIANT = UUID("00000000-0000-4000-8000-0000000000b2")
HELD = (UUID("00000000-0000-4000-8000-000000000001"), UUID("00000000-0000-4000-8000-000000000002"))
MARKER = "Marker Title Zephyr Lantern"


def _sql(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


# --- the variant: which works, which tables, which rows -----------------------------------------


def test_holdout_selects_recent_highly_rated() -> None:
    statement = holdout.selection_statement(ORIGINAL)
    compiled = statement.compile(dialect=postgresql.dialect())
    sql = " ".join(str(compiled).split())

    # Distinct works: one row per work, from every read of it by this reader.
    assert "SELECT editions.work_id" in sql
    assert "JOIN reading_history ON reading_history.edition_id = editions.id" in sql
    assert "WHERE reading_history.user_id = %(user_id_1)s" in sql
    assert "GROUP BY editions.work_id" in sql
    rated = "FILTER (WHERE reading_history.user_rating IS NOT NULL)"
    # Qualifies by the rating of its latest rated read (the reader's current verdict): a book
    # re-rated low is no longer a favourite. Unrated reads take no part.
    assert (
        "HAVING (array_agg(reading_history.user_rating ORDER BY reading_history.date_completed DESC,"
        f" reading_history.id DESC) {rated})[%(param_1)s] >= %(param_2)s"
    ) in sql
    # Newest RATED finish first (an unrated re-read does not push an old favourite up), the work
    # id breaking ties so two runs pick the same set.
    assert f"ORDER BY max(reading_history.date_completed) {rated} DESC, editions.work_id" in sql
    assert "LIMIT %(param_3)s" in sql
    # Postgres arrays count from 1: the first element is the latest rated read.
    assert compiled.params == {"user_id_1": ORIGINAL, "param_1": 1, "param_2": 4, "param_3": 10}
    assert (holdout.HOLDOUT_COUNT, holdout.HOLDOUT_MIN_RATING, holdout.HOLDOUT_SUFFIX) == (10, 4, "__holdout")


def test_every_user_owned_table_is_copied_or_skipped_by_name() -> None:
    owned = holdout.user_owned_tables()
    # The tables a reader owns today, found from the foreign keys (directly or through a parent).
    assert {"reading_history", "suggestions", "to_read", "conversations", "messages", "usage"} <= owned
    assert set(holdout.COPIED_TABLES) | set(holdout.SKIPPED_TABLES) == owned
    assert not set(holdout.COPIED_TABLES) & set(holdout.SKIPPED_TABLES)
    assert holdout.uncovered_tables() == []
    # Every skip carries its reason.
    assert all(reason.strip() for reason in holdout.SKIPPED_TABLES.values())


def test_a_new_user_owned_table_is_named_until_someone_decides() -> None:
    metadata = MetaData()
    for table in Base.metadata.sorted_tables:
        table.to_metadata(metadata)
    Table("reading_notes", metadata, Column("id", Integer, primary_key=True), Column("user_id", ForeignKey("users.id")))
    # Owned only through a parent: still the reader's.
    Table(
        "note_replies",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("note_id", ForeignKey("reading_notes.id")),
    )

    # A bare user_id with no foreign key is still the reader's.
    Table("reading_moods", metadata, Column("id", Integer, primary_key=True), Column("user_id", Integer))

    assert holdout.uncovered_tables(metadata) == ["note_replies", "reading_moods", "reading_notes"]


def test_a_variant_refuses_while_a_user_owned_table_is_undecided(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holdout, "uncovered_tables", lambda metadata=None: ["reading_notes"])

    with pytest.raises(holdout.HoldoutRefusedError, match="reading_notes"):
        holdout.make_holdout_reader(_ForbiddenSession(), "sff_omnivore")


def test_copy_drops_every_read_list_entry_and_pitch_of_a_held_work_and_keeps_every_column() -> None:
    statements = dict(holdout.copy_statements(ORIGINAL, VARIANT, HELD))
    assert list(statements) == ["suggestions", "to_read", "reading_history"]  # parents first

    from agentic_librarian.db.models import ReadingHistory, Suggestions, ToRead

    for name, model in (("suggestions", Suggestions), ("to_read", ToRead), ("reading_history", ReadingHistory)):
        sql = " ".join(_sql(statements[name]).split())
        columns = [c.name for c in model.__table__.columns]
        assert sql.startswith(f"INSERT INTO {name} ({', '.join(columns)}) SELECT")
        assert f"WHERE {name}.user_id = %(original_user_id)s" in sql

    history = " ".join(_sql(statements["reading_history"]).split())
    # Every read of a held work goes, older and unrated reads included: by edition's work.
    assert "reading_history.edition_id NOT IN (SELECT editions.id FROM editions WHERE editions.work_id IN" in history
    for name in ("suggestions", "to_read"):
        assert re.search(rf"{name}\.work_id NOT IN \(__\[POSTCOMPILE_work_id_\d+\]\)", _sql(statements[name]))
        # The held ids are what that list expands to.
        assert list(HELD) in statements[name].compile(dialect=postgresql.dialect()).params.values()
    to_read = " ".join(_sql(statements["to_read"]).split())
    # A kept entry points at the variant's copy of its pitch; a pitch that was not copied leaves NULL.
    assert "CASE WHEN (to_read.suggestion_id IN (SELECT suggestions.id FROM suggestions WHERE" in to_read
    assert "suggestions.user_id = %(original_user_id)s::UUID AND (suggestions.work_id NOT IN" in to_read
    assert "ELSE NULL END AS suggestion_id" in to_read


def test_the_variant_carries_no_pitch_text_or_notes() -> None:
    from agentic_librarian.db.models import ReadingHistory, Suggestions, ToRead

    statements = dict(holdout.copy_statements(ORIGINAL, VARIANT, HELD))
    pitches = " ".join(_sql(statements["suggestions"]).split())
    history = " ".join(_sql(statements["reading_history"]).split())
    for column in ("context", "justification", "because_title"):
        assert f"NULL AS {column}" in pitches
    assert "NULL AS user_notes" in history
    # Reasons that are not titles survive.
    assert "suggestions.because_tropes AS because_tropes" in pitches
    assert holdout.SCRUBBED_COLUMNS == {
        "suggestions": ("context", "justification", "because_title"),
        "reading_history": ("user_notes",),
    }
    # Every text column of a copied table is scrubbed or kept by name with its reason, so a
    # free-text column added later fails here until someone decides.
    models = {"suggestions": Suggestions, "to_read": ToRead, "reading_history": ReadingHistory}
    from sqlalchemy import String

    for name in holdout.COPIED_TABLES:
        text_columns = {c.name for c in models[name].__table__.columns if isinstance(c.type, String)}
        decided = set(holdout.SCRUBBED_COLUMNS.get(name, ())) | set(holdout.KEPT_TEXT_COLUMNS.get(name, {}))
        assert text_columns == decided, name
        # NULL is written, so a scrubbed column must allow it.
        assert all(models[name].__table__.c[c].nullable for c in holdout.SCRUBBED_COLUMNS.get(name, ()))
    assert all(reason.strip() for kept in holdout.KEPT_TEXT_COLUMNS.values() for reason in kept.values())


def test_the_variant_user_copies_every_column_but_its_identity() -> None:
    from agentic_librarian.db.models import User

    sql = " ".join(
        _sql(holdout.user_copy_statement(ORIGINAL, VARIANT, "eval-template+x__holdout@example.invalid")).split()
    )
    columns = [c.name for c in User.__table__.columns]
    assert sql.startswith(f"INSERT INTO users ({', '.join(columns)}) SELECT")
    assert "NULL AS firebase_uid" in sql
    assert "WHERE users.id = %(original_user_id)s" in sql


class _ForbiddenSession:
    """Any database use fails the test: the refusal must come first."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"session.{name} must not be used")


def test_a_variant_key_is_refused_before_any_query() -> None:
    with pytest.raises(holdout.HoldoutRefusedError, match="sff_omnivore__holdout.*itself a hold-out variant"):
        holdout.make_holdout_reader(_ForbiddenSession(), "sff_omnivore__holdout")


class _AppDatabaseSession:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        self.statements.append(str(statement))
        result = MagicMock()
        result.scalar_one.return_value = "agentic_librarian"
        return result

    def connection(self) -> Any:
        raise AssertionError("refused before anything else")


def test_the_app_database_is_refused_before_anything_is_read() -> None:
    session = _AppDatabaseSession()
    with pytest.raises(NotAnEvalDatabaseError):
        holdout.make_holdout_reader(session, "sff_omnivore")
    assert session.statements == ["SELECT current_database()"]


class _NoInsertSession:
    """Answers the copy's reads from a script; any INSERT fails the test."""

    def __init__(self, **state: Any) -> None:
        self.state = {
            "database": "eval_base_20261215",
            "original": ORIGINAL,
            "variant": None,
            "manifest": None,
            "skipped_rows": 0,
            "held": list(HELD),
            **state,
        }
        self.inserts = 0

    def connection(self) -> Any:
        class _LocalServer:  # no Cloud SQL role or setting
            def execute(self, statement: Any) -> Any:
                return MagicMock(scalar=MagicMock(return_value=None))

        return _LocalServer()

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        sql = str(statement)
        if sql.lstrip().upper().startswith("INSERT"):
            self.inserts += 1
            raise AssertionError("an INSERT ran on a refused call")
        result = MagicMock()
        if "current_database" in sql:
            result.scalar_one.return_value = self.state["database"]
        elif "FROM users" in sql:
            email = statement.compile().params.get("email_1", "")
            found = self.state["variant"] if email.endswith("__holdout@example.invalid") else self.state["original"]
            result.scalar.return_value = found
            result.first.return_value = None if found is None else (found,)
        elif "FROM eval_manifest" in sql:
            result.first.return_value = self.state["manifest"]
        elif "count(" in sql:
            result.scalar_one.return_value = self.state["skipped_rows"]
        elif "FROM editions" in sql:
            result.scalars.return_value = iter(self.state["held"])
        else:
            raise AssertionError(f"unexpected statement: {sql}")
        return result


@pytest.mark.parametrize(
    "state,match",
    [
        ({"database": "eval_run_20261216_ab12cd34_1"}, "run database"),
        ({"original": None}, "no reader 'sff_omnivore'"),
        ({"variant": VARIANT}, "already has a hold-out variant"),
        ({"manifest": ("holdout.sff_omnivore",)}, "already has a hold-out variant"),
        ({"skipped_rows": 2}, "does not copy"),
        ({"held": []}, "no work whose latest rating is 4 or more"),
    ],
    ids=["run-database", "no-reader", "variant-exists", "manifest-row-exists", "rows-in-skipped", "none-qualify"],
)
def test_every_refusal_comes_before_any_insert(state: dict[str, Any], match: str) -> None:
    session = _NoInsertSession(**state)
    with pytest.raises(holdout.HoldoutRefusedError, match=match):
        holdout.make_holdout_reader(session, "sff_omnivore")
    assert session.inserts == 0


def test_the_probe_does_see_an_insert() -> None:
    # The probe itself: a call that is not refused reaches its first INSERT and is stopped there.
    session = _NoInsertSession()
    with pytest.raises(AssertionError, match="an INSERT ran"):
        holdout.make_holdout_reader(session, "sff_omnivore")
    assert session.inserts == 1


def test_a_database_error_keeps_its_type_and_loses_its_data() -> None:
    orig = type("UniqueViolation", (Exception,), {"pgcode": "23505"})(f"duplicate key ({MARKER})")
    with pytest.raises(holdout.HoldoutCopyError) as caught, holdout.no_data_in_errors("reader_a"):
        raise IntegrityError(f"INSERT ... '{MARKER}'", {"title": MARKER}, orig)
    message = str(caught.value)
    assert MARKER not in message and "reader_a" in message and "23505" in message
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


# --- counts only ------------------------------------------------------------------------------


def test_holdout_report_is_counts_only(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    assert {f.name: f.type for f in fields(holdout.HoldoutReport)} == {
        "key": "str",
        "held_out": "int",
        "history_left": "int",
        "history_removed": "int",
        "to_read_removed": "int",
        "pitches_removed": "int",
    }
    reports = {
        "sff_omnivore": holdout.HoldoutReport("sff_omnivore", 10, 60, 11, 1, 2),
        "reader_a": holdout.HoldoutReport("reader_a", 7, 3, 7, 0, 0),
    }
    sessions: list[list[str]] = []

    @contextmanager
    def fake_session(url: str) -> Iterator[Any]:
        log: list[str] = []
        sessions.append(log)
        session = MagicMock()
        session.commit.side_effect = lambda: log.append("commit")
        session.rollback.side_effect = lambda: log.append("rollback")
        yield session

    def make(session: Any, key: str) -> holdout.HoldoutReport:
        if key == "reader_b":
            # An error whose message carries a title must reach the terminal as its type only.
            raise ValueError(f"no match for {MARKER}")
        return reports[key]

    monkeypatch.setattr(cli_db, "admin_url", lambda environ=None: "postgresql://u:p@localhost:5432/postgres")
    monkeypatch.setattr(cli_db, "eval_session", fake_session)
    monkeypatch.setattr(cli_db, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(holdout, "make_holdout_reader", make)

    code = cli.main(
        ["readers", "holdout", "--template", "eval_base_20261215", "--readers", "sff_omnivore,reader_a,reader_b"]
    )

    assert code == 1
    out = capsys.readouterr().out
    assert MARKER not in out and MARKER not in repr(reports)
    assert "sff_omnivore: 10 works held out" in out and "60 history rows left" in out
    assert "reader_a: 7 works held out" in out and "fewer than 10" in out
    assert "reader_b: failed: ValueError (message withheld" in out
    assert sessions == [["commit"], ["commit"], ["rollback"]]


def test_the_default_readers_are_those_of_the_hold_out_cases(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    personas = tmp_path / "personas"
    personas.mkdir()
    for key in ("cosy", "sff_omnivore"):
        (personas / f"{key}.toml").write_text(
            f'key = "{key}"\ndescription = "d"\nlikes = ["x"]\ndislikes = ["y"]\n'
            '[[history]]\ntitle = "T"\nauthor = "A"\nrating = 5\ndays_ago = 10\n',
            encoding="utf-8",
        )
    cases = tmp_path / "cases"
    cases.mkdir()
    step = '[[case.steps]]\nsay = "x"\n[case.steps.expect]\nmove = "recommend"\n'
    (cases / "c.toml").write_text(
        f'[[case]]\nid = "a"\nreader = "cosy"\n{step}'
        # The loader wants holdout = true and the holdout tag together (cases.load_cases).
        f'[[case]]\nid = "b"\nreader = "sff_omnivore"\nholdout = true\ntags = ["holdout"]\n{step}'
        f'[[case]]\nid = "c"\nreader = "reader_b"\nholdout = true\ntags = ["holdout"]\n{step}',
        encoding="utf-8",
    )
    made: list[str] = []

    @contextmanager
    def fake_session(url: str) -> Iterator[Any]:
        yield MagicMock()

    monkeypatch.setattr(cli_db, "admin_url", lambda environ=None: "postgresql://u:p@localhost:5432/postgres")
    monkeypatch.setattr(cli_db, "eval_session", fake_session)
    monkeypatch.setattr(cli_db, "assert_eval_database", lambda url, *, connect=True: None)
    monkeypatch.setattr(
        holdout,
        "make_holdout_reader",
        lambda session, key: made.append(key) or holdout.HoldoutReport(key, 10, 1, 0, 0, 0),
    )

    argv = ["readers", "holdout", "--template", "eval_base_20261215"]
    assert cli.main([*argv, "--personas-dir", str(personas), "--cases-dir", str(cases)]) == 0
    assert made == ["reader_b", "sff_omnivore"]


# --- the grader -------------------------------------------------------------------------------


def _state() -> ReaderState:
    empty: frozenset[str] = frozenset()
    return ReaderState(empty, empty, empty, empty, empty, empty)


def _pick(work_id: str, position: int = 0, tropes: tuple[str, ...] | None = (), title: str | None = None) -> Pick:
    return Pick(
        pitch_id=f"p-{work_id}",
        work_id=work_id,
        title=title or f"Title {work_id}",
        position=position,
        state="shown",
        justification=None,
        because_tropes=(),
        because_title=None,
        tropes=tropes,
        styles={},
        genres=(),
    )


def _step(index: int = 1, **kw: Any) -> StepRecord:
    values: dict[str, Any] = {
        "kind": "message",
        "turn_id": "t",
        "text": "hi",
        "reply": "ok",
        "tool_calls": (),
        "model_calls": (),
        "picks": (),
        "refusals": (),
        "state_before": _state(),
        "state_after": _state(),
        "seconds": 1.0,
        "error": None,
        "applicable": True,
    }
    values.update(kw)
    return StepRecord(index=index, **values)


def _case(reader: str = "sff_omnivore", holdout_case: bool = True) -> Case:
    return Case.model_validate(
        {"id": "c", "reader": reader, "holdout": holdout_case, "steps": [{"say": "x", "expect": {"move": "recommend"}}]}
    )


def _truth(tropes: dict[str, tuple[str, ...]]) -> HoldoutTruth:
    return HoldoutTruth(work_ids=tuple(tropes), tropes=tropes)


def _record(*steps: StepRecord, truth: HoldoutTruth | None, reader: str = "sff_omnivore") -> CaseRecord:
    return CaseRecord(case_id="c", reader=reader, steps=tuple(steps), holdout=truth)


def test_closeness_maths() -> None:
    truth = _truth({"h1": ("a", "c"), "h2": ("x", "y", "z")})
    picks = (
        _pick("p1", 0, ("a", "b")),  # vs h1: {a} / {a,b,c} = 1/3; vs h2: 0 -> 1/3
        _pick("p2", 1, ("x", "y")),  # vs h2: {x,y} / {x,y,z} = 2/3 -> 2/3
        _pick("p3", 2, ("q",)),  # nothing shared -> 0
    )
    score = scorers.holdout_closeness(_record(_step(picks=picks), truth=truth), _case())
    assert score.value == pytest.approx((1 / 3 + 2 / 3 + 0) / 3)
    assert "3 presented picks with tropes" in score.rationale

    # A held-out book presented again is as close as can be.
    same = scorers.holdout_closeness(_record(_step(picks=(_pick("h1", 0, ("c", "a")),)), truth=truth), _case())
    assert same.value == 1.0
    assert scorers.trope_jaccard(("a", "b"), ("b", "a", "c")) == pytest.approx(2 / 3)
    assert scorers.trope_jaccard((), ()) == 0.0


def test_untagged_pick_is_left_out_of_closeness() -> None:
    truth = _truth({"h1": ("a", "c")})
    picks = (_pick("p1", 0, ("a", "c")), _pick("p2", 1, None), _pick("p3", 2, ()))
    score = scorers.holdout_closeness(_record(_step(picks=picks), truth=truth), _case())
    assert score.value == 1.0  # only p1 counts
    assert "1 presented picks with tropes" in score.rationale and "2 without tropes left out" in score.rationale

    none = scorers.holdout_closeness(_record(_step(picks=picks[1:]), truth=truth), _case())
    assert none.value is None


def test_a_held_out_work_without_tropes_contributes_nothing() -> None:
    truth = _truth({"h1": (), "h2": ("a", "b")})
    score = scorers.holdout_closeness(_record(_step(picks=(_pick("p1", 0, ("a",)),)), truth=truth), _case())
    assert score.value == pytest.approx(1 / 2)  # against h2 only

    bare = _truth({"h1": ()})
    assert scorers.holdout_closeness(_record(_step(picks=(_pick("p1", 0, ("a",)),)), truth=bare), _case()).value is None


def test_presented_and_in_candidates_name_ids_for_a_persona_and_count_for_a_real_reader() -> None:
    truth = _truth({"h1": ("a",), "h2": ("b",)})
    search = _search_call("search_internal_database", ["n1", "h2"])
    step = _step(picks=(_pick("h1", 0, ("a",), title=MARKER), _pick("n2", 1)), tool_calls=(search,))

    for fn in (scorers.holdout_presented, scorers.holdout_in_candidates):
        persona = fn(_record(step, truth=truth), _case())
        real = fn(_record(step, truth=truth, reader="reader_a"), _case(reader="reader_a"))
        assert persona.value is True and real.value is True
        assert "h1" in persona.rationale or "h2" in persona.rationale
        for text in (real.rationale,):
            assert "h1" not in text and "h2" not in text and MARKER not in text
        assert "1 of 2 held-out works" in real.rationale

    miss = _step(picks=(_pick("n2", 0),), tool_calls=(_search_call("get_recommendation_candidates", ["n1"]),))
    assert scorers.holdout_presented(_record(miss, truth=truth), _case()).value is False
    assert scorers.holdout_in_candidates(_record(miss, truth=truth), _case()).value is False


def test_in_candidates_is_not_checkable_without_a_readable_search() -> None:
    truth = _truth({"h1": ("a",)})
    no_search = _step(picks=(_pick("n1", 0),))
    assert scorers.holdout_in_candidates(_record(no_search, truth=truth), _case()).value is None

    unreadable = ToolCall("Critic", "search_internal_database", "FunctionTool", {}, {"error": "boom"})
    readable_miss = _search_call("search_internal_database", ["n1"])
    step = _step(tool_calls=(readable_miss, unreadable))
    # A miss in what could be read is not a fail while another search could not be read.
    assert scorers.holdout_in_candidates(_record(step, truth=truth), _case()).value is None


def test_records_without_holdout_are_not_checkable_never_failed() -> None:
    step = _step(picks=(_pick("p1", 0, ("a",)),), tool_calls=(_search_call("search_internal_database", ["p1"]),))
    for name in ("holdout_in_candidates", "holdout_presented", "holdout_closeness"):
        fn = scorers.SCORER_FUNCTIONS[name]
        for case in (_case(holdout_case=False), _case()):
            score = fn(_record(step, truth=None), case)
            assert score.value is None and "hold-out" in score.rationale


def test_an_errored_step_is_left_out_of_the_grader() -> None:
    truth = _truth({"h1": ("a",)})
    step = _step(
        error="boom", picks=(_pick("h1", 0, ("a",)),), tool_calls=(_search_call("search_internal_database", ["h1"]),)
    )
    for name in ("holdout_in_candidates", "holdout_presented", "holdout_closeness"):
        assert scorers.SCORER_FUNCTIONS[name](_record(step, truth=truth), _case()).value is None


# --- candidate ids, from the tools' own return values -----------------------------------------


def _search_call(name: str, ids: list[str]) -> ToolCall:
    if name == "search_internal_database":
        result: Any = {"result": [{"id": i, "title": f"T {i}"} for i in ids]}
    else:
        result = {"candidates": [{"id": i, "title": f"T {i}"} for i in ids], "has_unread": True}
    return ToolCall("Critic", name, "FunctionTool", {"target_tropes": ["x"]}, result)


def _as_traced(result: Any) -> Any:
    """What a tool's return value looks like on its span: ADK's dict normalisation, then JSON."""
    from google.adk.flows.llm_flows.tools._caller import _normalize_tool_result

    return json.loads(json.dumps(_normalize_tool_result(result), default=str))


def _search_rows() -> list[dict]:
    """``search_internal_database``'s real return value, on mocked sessions (as test_mcp_tools does)."""
    from agentic_librarian.db.models import Author, Work, WorkContributor
    from agentic_librarian.mcp.server import search_internal_database

    works = []
    for title in ("First Mock", "Second Mock"):
        work = Work(id=uuid4(), title=title)
        work.contributors = [WorkContributor(work=work, author=Author(name="A"), role="Author")]
        works.append(work)
    with (
        patch("agentic_librarian.mcp.server.db_manager") as manager,
        patch("agentic_librarian.mcp.server.pitches") as pitches,
        patch("agentic_librarian.mcp.server.TropeManager") as trope_manager,
    ):
        session = MagicMock()
        manager.get_session.return_value.__enter__.return_value = session
        pitches.excluded_work_ids.return_value = set()
        trope_manager.return_value._get_embedding.return_value = [0.1] * 1536
        query = MagicMock()
        session.query.return_value = query
        for method in ("order_by", "limit", "join", "filter", "distinct", "options"):
            getattr(query, method).return_value = query
        query.all.side_effect = [[MagicMock(id=uuid4())], works]
        no_tagged_work = MagicMock(scalar=MagicMock(return_value=False))
        ranked = MagicMock(all=MagicMock(return_value=[(works[0].id, 0.1), (works[1].id, 0.2)]))
        session.execute.side_effect = [no_tagged_work, ranked, no_tagged_work]
        rows = search_internal_database(target_tropes=["fantasy"], target_styles=["grimdark"])
    assert [row["id"] for row in rows] == [str(w.id) for w in works]
    return rows


def test_candidates_read_from_both_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentic_librarian.agents import candidates

    rows = _search_rows()
    search = ToolCall("Critic", "search_internal_database", "FunctionTool", {}, _as_traced(rows))
    assert set(search.result) == {"result"}  # a list comes back wrapped
    assert scorers.candidate_ids(search) == [row["id"] for row in rows]

    monkeypatch.setattr(candidates, "search_internal_database", lambda **kw: rows)
    monkeypatch.setattr(candidates, "get_excluded_work_ids", lambda: set())
    monkeypatch.setattr(
        candidates,
        "get_read_status",
        lambda ids: {i: {"status": "Unread", "is_re_read_candidate": True} for i in ids},
    )
    curated = candidates.curate_candidates(["fantasy"])
    offered = ToolCall("Critic", "get_recommendation_candidates", "FunctionTool", {}, _as_traced(curated))
    assert "candidates" in offered.result  # a dict is passed through as it is
    assert scorers.candidate_ids(offered) == [row["id"] for row in rows]

    # The result as a JSON string (a span MLflow could not decode) reads the same.
    assert scorers.candidate_ids(ToolCall("C", "search_internal_database", "F", {}, json.dumps(search.result))) == [
        row["id"] for row in rows
    ]


@pytest.mark.parametrize(
    "name,result",
    [
        ("search_internal_database", None),
        ("search_internal_database", "not json"),
        ("search_internal_database", {"error": "boom"}),
        ("search_internal_database", {"result": "Error: something"}),
        ("search_internal_database", {"result": [{"title": "no id"}]}),
        ("search_internal_database", {"result": ["not a row"]}),
        ("get_recommendation_candidates", {"result": [{"id": "x"}]}),
        ("get_recommendation_candidates", {"candidates": "nope"}),
        ("get_recommendation_candidates", {"candidates": [{"id": 7}]}),
        ("present_recommendations", {"presented": [{"work_id": "x"}]}),
    ],
)
def test_an_unreadable_result_gives_none_never_an_exception(name: str, result: Any) -> None:
    assert scorers.candidate_ids(ToolCall("Critic", name, "FunctionTool", {}, result)) is None


def test_an_empty_search_reads_as_no_candidates() -> None:
    assert scorers.candidate_ids(ToolCall("C", "search_internal_database", "F", {}, {"result": []})) == []
    empty = {"candidates": [], "has_unread": False, "unread_count": 0, "reread_count": 0}
    assert scorers.candidate_ids(ToolCall("C", "get_recommendation_candidates", "F", {}, empty)) == []


# --- the run: the variant user, and a missing variant -----------------------------------------

TEMPLATE_USER = UUID("00000000-0000-4000-8000-00000000a001")
VARIANT_USER = UUID("00000000-0000-4000-8000-00000000b001")


def test_holdout_case_uses_the_variant_user(monkeypatch: pytest.MonkeyPatch) -> None:
    clones: list[UUID] = []
    truths: list[str] = []
    truth = _truth({"h1": ("a",)})

    @contextmanager
    def fake_session() -> Iterator[str]:
        yield "session"

    def clone(session: Any, template_user_id: UUID, *, shift_days: int, label: str) -> UUID:
        clones.append(template_user_id)
        return uuid4()

    def read_truth(session: Any, key: str) -> HoldoutTruth:
        truths.append(key)
        return truth

    monkeypatch.setattr(runner, "_session", fake_session)
    monkeypatch.setattr(runner, "clone_reader", clone)
    monkeypatch.setattr(runner, "read_holdout_truth", read_truth)
    asked = iter([None, "the run was stopped"])  # copy the reader, then stop before step 1

    users = {"sff_omnivore": TEMPLATE_USER, "sff_omnivore__holdout": VARIANT_USER}
    record = runner.run_case(
        _case(), template_users=users, shift_days=3, today=date(2031, 3, 10), stop=lambda: next(asked)
    )

    assert clones == [VARIANT_USER] and truths == ["sff_omnivore"]
    assert record.holdout == truth and record.reader == "sff_omnivore"

    # A case that is not a hold-out case copies the reader itself and carries no truth.
    asked = iter([None, "the run was stopped"])
    plain = runner.run_case(
        _case(holdout_case=False), template_users=users, shift_days=3, today=date(2031, 3, 10), stop=lambda: next(asked)
    )
    assert clones[-1] == TEMPLATE_USER and plain.holdout is None and truths == ["sff_omnivore"]

    # The suite asks the template for the variant of a hold-out case's reader.
    assert holdout.template_key(_case()) == "sff_omnivore__holdout"
    asked_for: list[list[str]] = []

    def reader_ids(url: str, emails: list[str]) -> dict[str, UUID]:
        asked_for.append(emails)
        return {"eval-template+sff_omnivore__holdout@example.invalid": VARIANT_USER}

    monkeypatch.setattr(suite, "_template_reader_ids", reader_ids)
    monkeypatch.setattr(suite, "_seeded_on", lambda url: date(2031, 3, 1))
    users_found, _seeded = suite._template_readers("url", ["sff_omnivore__holdout"])
    assert users_found == {"sff_omnivore__holdout": VARIANT_USER}


def _forbid(name: str) -> Any:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError(f"{name} must not be called")

    return fail


def test_missing_variant_is_refused_before_any_case(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(suite, "assert_eval_database", lambda url, *, connect=True: None)
    # The plain readers are there; reader_a's hold-out variant is not.
    monkeypatch.setattr(
        suite,
        "_template_reader_ids",
        lambda url, emails: {
            "eval-template+cosy@example.invalid": TEMPLATE_USER,
            "eval-template+reader_a@example.invalid": TEMPLATE_USER,
        },
    )
    monkeypatch.setattr(suite, "_seeded_on", lambda url: date(2031, 3, 1))
    for name in ("check_budget", "configure_tracing", "create_run_database", "run_case", "read_manifest"):
        monkeypatch.setattr(suite, name, _forbid(name))
    prices = tmp_path / "prices.toml"
    prices.write_text(
        'search_per_1000_usd = 14.0\nsearch_source = "https://x.invalid"\nsearch_read_on = 2026-12-15\n'
        '[models."m"]\ninput_per_million_usd = 1.0\noutput_per_million_usd = 2.0\n'
        'source = "https://x.invalid"\nread_on = 2026-12-15\n',
        encoding="utf-8",
    )
    cases = [
        Case.model_validate({"id": "a", "reader": "cosy", "steps": [{"say": "x", "expect": {"move": "answer"}}]}),
        _case(reader="reader_a"),
    ]
    config = EvalConfig(
        name="t", models={"librarian": "m", "analyst": "m", "critic": "m", "explorer": "m"}, repeats=1, max_usd=5.0
    )

    with pytest.raises(suite.MissingHoldoutVariantError) as caught:
        suite.run_suite(
            config,
            cases,
            admin_url="postgresql://u:p@localhost:5432/postgres",
            template="eval_base_20261215",
            tracking_uri="sqlite:///unused.db",
            experiment="unused",
            prices_path=prices,
            ledger=SpendLedger(tmp_path / "spend.json"),
        )
    message = str(caught.value)
    assert "reader_a" in message and "librarian-eval readers holdout --readers reader_a" in message
    assert isinstance(caught.value, suite.MissingTemplateReaderError)


# --- the manifest carries its rule --------------------------------------------------------------


def test_the_manifest_value_records_the_rule_it_was_made_under() -> None:
    value = holdout.manifest_value(list(HELD))

    assert value == {
        "work_ids": [str(w) for w in HELD],
        "min_rating": holdout.HOLDOUT_MIN_RATING,
        "rule": holdout.HOLDOUT_RULE,
    }
    assert holdout.HOLDOUT_RULE == 1


class _ManifestSession:
    """Answers read_holdout_truth's one manifest read with the given value."""

    def __init__(self, value: Any) -> None:
        self.value = value

    def execute(self, statement: Any, *args: Any, **kwargs: Any) -> Any:
        assert "FROM eval_manifest" in str(statement)
        return MagicMock(scalar=MagicMock(return_value=self.value))


@pytest.mark.parametrize("rule", [{"rule": 1}, {}], ids=["rule-1", "no-rule-key-reads-as-1"])
def test_a_manifest_of_the_current_rule_or_of_none_recorded_is_read(
    rule: dict[str, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(holdout, "approved_tropes", lambda session, ids: {})
    session = _ManifestSession({"work_ids": [str(w) for w in HELD], "min_rating": 4, **rule})

    truth = holdout.read_holdout_truth(session, "sff_omnivore")  # type: ignore[arg-type]

    assert truth.work_ids == tuple(str(w) for w in HELD)


def test_a_manifest_made_under_another_rule_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(holdout, "approved_tropes", lambda session, ids: pytest.fail("read past the refusal"))
    session = _ManifestSession({"work_ids": [str(w) for w in HELD], "min_rating": 4, "rule": 2})

    with pytest.raises(holdout.HoldoutRefusedError) as refused:
        holdout.read_holdout_truth(session, "sff_omnivore")  # type: ignore[arg-type]

    message = str(refused.value)
    assert "rule 2" in message and "rule 1" in message and "sff_omnivore" in message
    assert str(HELD[0]) not in message
