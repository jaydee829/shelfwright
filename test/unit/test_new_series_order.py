"""GH #300: a series stored for the first time gets its order decision by itself, without a
database, a model or a request (enrichment/new_series_order.py).

The data rule, the deciders' table, the plan and the writes are the real ones; only the SQL
is replaced, by one in-memory series table that keeps each statement's own condition (a claim
takes only a free, undecided row; a model writes only an undecided one). Each test asserts
the WHOLE row afterwards, so a claim left behind or a changed owner's word fails it. The same
flow on Postgres: test/integration/test_new_series_order_db.py."""

from __future__ import annotations

import contextlib
import copy
import json
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from google.api_core.exceptions import AlreadyExists
from sqlalchemy.exc import OperationalError

from agentic_librarian.api import internal as internal_mod
from agentic_librarian.api.main import app
from agentic_librarian.core.user_context import as_user, current_user_id, get_required_user_id
from agentic_librarian.enrichment import new_series_order as nso
from agentic_librarian.enrichment import tasks, two_phase
from agentic_librarian.etl import series_order as tool
from agentic_librarian.etl.merge_repair import RepairRefusedError
from agentic_librarian.llm_retry import GENAI_TIMEOUT_MS, RETRY_OPTIONS, backoff_delay
from agentic_librarian.scouts.metadata_scout import HardcoverScout
from agentic_librarian.series import order, service
from agentic_librarian.series.order import DATA, DOES_NOT_MATTER, MATTERS, OWNER, SCOUT, UNSURE, ScoutAnswer

client = TestClient(app)

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "series_order_live"
RECORDED = {1018: "discworld", 11094: "city_watch", 7744: "the_realm_of_the_elderlings"}
SERIES_ID, READER, WORK_ID = UUID(int=1), UUID(int=77), UUID(int=101)
QUEUE_ENV = ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA")
TOMORROW = datetime(2026, 12, 29, 0, 5, tzinfo=UTC)
UNDECIDED = {"order_matters": True, "decided_by": None, "reason": None, "evidence": None}


def _holder(evidence: dict | None) -> str | None:
    return (evidence or {}).get(order.ASKING, {}).get("token")


class Table:
    """The series rows, the sessions open now, and what each statement of the writer does."""

    def __init__(self) -> None:
        self.rows: dict[UUID, dict] = {}
        self.open_sessions = 0
        self.sessions_opened = 0
        self.locked = False  # another transaction holds the table (55P03 after the bounded wait)
        self.locks: list = []  # what the write locked, in order
        self.due: list[datetime] = []  # when each queued question is to be asked

    def add(self, name="Discworld", hardcover_id: int | None = 1018, *, series_id=SERIES_ID, works=1, **more) -> dict:
        self.rows[series_id] = {
            "name": name,
            "hardcover_id": hardcover_id,
            "not_a_series": False,
            "works": works,
            **copy.deepcopy(UNDECIDED),
            **more,
        }
        return self.rows[series_id]

    def flag(self, series_id=SERIES_ID) -> dict:
        return {key: self.rows[series_id][key] for key in UNDECIDED}

    @contextlib.contextmanager
    def get_session(self):
        before = copy.deepcopy(self.rows)
        session = MagicMock()

        def rollback():
            self.rows = copy.deepcopy(before)

        session.rollback.side_effect = rollback
        session.execute.side_effect = self._locked_row
        self.open_sessions += 1
        self.sessions_opened += 1
        try:
            yield session
        except Exception:
            rollback()
            raise
        finally:
            self.open_sessions -= 1

    def _wait(self) -> None:
        if self.locked:
            raise OperationalError("UPDATE series", {}, SimpleNamespace(pgcode="55P03"))

    def _locked_row(self, statement):  # `order.lock_rows_statement` is patched to give its ids
        self.locks.append(statement)
        self._wait()
        return SimpleNamespace(all=lambda: [])

    def _undecided(self, series_id) -> dict | None:
        row = self.rows.get(series_id)
        return row if row is not None and row["decided_by"] is None and not row["not_a_series"] else None

    def claim(self, session, series_id, token) -> bool:
        self._wait()
        row = self._undecided(series_id)
        if row is None or _holder(row["evidence"]) is not None:
            return False
        row["evidence"] = {**(row["evidence"] or {}), order.ASKING: {"token": token, "at": "now"}}
        return True

    def release(self, session, series_id, token) -> int:
        self._wait()
        row = self._undecided(series_id)
        if row is None or _holder(row["evidence"]) != token:
            return 0
        row["evidence"] = order.without_claim(row["evidence"])
        return 1

    def decide(self, session, series_id, *, order_matters, decided_by, reason, evidence, was_decided_by=None) -> int:
        row = self._undecided(series_id)
        if row is None:
            return 0
        row.update(order_matters=order_matters, decided_by=decided_by, reason=reason, evidence=dict(evidence))
        return 1

    def answers(self, session, series_id, evidence) -> int:
        row = self._undecided(series_id)
        if row is None:
            return 0
        row["evidence"] = dict(evidence)
        return 1

    def catalog(self, session=None, series_ids=None) -> tool.Catalog:
        found = {}
        for series_id, row in self.rows.items():
            if series_ids is not None and series_id not in series_ids:
                continue
            work = tool.WorkInSeries(WORK_ID, f"A book of {row['name']}", Decimal(1), "1", False)
            found[str(series_id)] = tool.SeriesState(
                id=series_id,
                name=row["name"],
                hardcover_series_id=row["hardcover_id"],
                alias_hardcover_ids=(),
                not_a_series=row["not_a_series"],
                order_matters=row["order_matters"],
                decided_by=row["decided_by"],
                reason=row["reason"],
                evidence=order.without_claim(row["evidence"]),
                works=(work,) * row["works"],
                authors=("An Author",),
            )
        return tool.Catalog(found)


class Sources:
    """Hardcover's series-side request (its recorded answers, through the real scout's request
    code) and the scout, with the sessions open at each call."""

    def __init__(self, table: Table) -> None:
        self.table = table
        self.requests: list[int] = []
        self.questions: list[tuple] = []
        self.open_sessions: list[int] = []
        self.readers: list[UUID] = []
        self.hardcover_says: dict | None = None  # {} is what the request seam answers for an outage
        self.answer: object = DOES_NOT_MATTER
        self.meanwhile = lambda: None  # what happens elsewhere while the model answers

    def hardcover(self):
        sources = self

        class Hardcover:
            source_name, api_key = "HardcoverScout", "replayed"

            def _make_request(self, method, url, **kwargs):
                series_id = kwargs["json"]["variables"]["id"]
                sources.requests.append(series_id)
                sources.open_sessions.append(sources.table.open_sessions)
                if sources.hardcover_says is not None:
                    return sources.hardcover_says
                raw = json.loads((FIXTURES / f"{RECORDED[series_id]}.json").read_text(encoding="utf-8"))
                return raw["hardcover_response"]

            def _graphql(self, query, variables, *, light=False):
                return HardcoverScout._graphql(self, query, variables)

        return Hardcover()

    def scout(self, **_kwargs):
        sources = self

        class Scout:
            def question_key(self, name, authors, volumes):
                return f"{name}|{authors}|{volumes}"

            def ask(self, name, authors, volumes):
                sources.questions.append((name, tuple(authors), [(v.position, v.title) for v in volumes]))
                sources.open_sessions.append(sources.table.open_sessions)
                with contextlib.suppress(Exception):
                    sources.readers.append(get_required_user_id())
                sources.meanwhile()
                if isinstance(sources.answer, Exception):
                    raise sources.answer
                if sources.answer is None:
                    return None
                return ScoutAnswer(sources.answer, f"The scout on {name}.", {"model": "fake", "prompt_version": 1})

        return Scout()


@pytest.fixture
def table(monkeypatch) -> Table:
    t = Table()
    monkeypatch.setattr(order, "claim", t.claim)
    monkeypatch.setattr(order, "release_claim", t.release)
    monkeypatch.setattr(order, "record_decision", t.decide)
    monkeypatch.setattr(order, "record_answers", t.answers)
    monkeypatch.setattr(order, "lock_rows_statement", lambda series_ids: list(series_ids))
    monkeypatch.setattr(tool, "load_catalog", t.catalog)
    return t


@pytest.fixture
def sources(monkeypatch, table) -> Sources:
    s = Sources(table)
    monkeypatch.setattr(tool, "_hardcover_scout", s.hardcover)
    monkeypatch.setattr(tool, "_order_scout", s.scout)
    return s


def _decide(table, **kwargs) -> nso.Outcome:
    return nso.decide(SERIES_ID, db_manager=table, **kwargs)


# --- the decision -------------------------------------------------------------------------------------


def test_a_new_series_is_decided_by_the_rule_and_the_scout_with_no_session_open(table, sources):
    table.add("Discworld", 1018)

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.DECIDED, False)
    flag = table.flag()
    assert (flag["order_matters"], flag["decided_by"]) == (False, DATA)
    assert flag["reason"] == "40 of 41 main volumes are in smaller series"
    assert set(flag["evidence"]) == {"data", "scout"}, "both answers are kept and the claim is gone"
    assert flag["evidence"]["data"]["hardcover_series_id"] == 1018
    assert flag["evidence"]["scout"]["answer"] == DOES_NOT_MATTER
    assert flag["evidence"]["scout"]["asked_by"] == tool.NEW_SERIES_TASK
    # One request, one question, Hardcover's own list shown (not our one book), and the house
    # probe: no session open during either call (ADR-059).
    assert sources.requests == [1018] and len(sources.questions) == 1
    assert len(sources.questions[0][2]) > 1
    assert sources.open_sessions == [0, 0]
    assert table.open_sessions == 0


def test_the_write_locks_the_table_before_the_row_like_every_other_writer(table, sources):
    """Row first, table second is a deadlock with the links backfill's apply, which holds the
    table and then updates rows: Postgres would abort one of the two, perhaps the operator's
    (etl/series_order.py, LOCK_SERIES)."""
    table.add("Discworld", 1018)

    _decide(table)

    assert table.locks == [tool.LOCK_SERIES, [SERIES_ID]]


def test_the_rule_says_nothing_so_the_scout_decides_alone(table, sources):
    table.add("City Watch", 11094)
    sources.answer = MATTERS

    assert _decide(table).status == nso.DECIDED

    flag = table.flag()
    assert (flag["order_matters"], flag["decided_by"], flag["reason"]) == (True, SCOUT, "The scout on City Watch.")


def test_a_series_known_only_from_a_title_label_is_decided_on_its_one_book(table, sources, monkeypatch):
    """The least there can be: no Hardcover id and the first book. The rule has nothing to read,
    so Hardcover is not asked (nor its key needed) and the scout is shown the one title."""
    table.add("Tide Tales", None)
    monkeypatch.setattr(tool, "_hardcover_scout", lambda: pytest.fail("Hardcover was asked about a series it lacks"))

    assert _decide(table).status == nso.DECIDED

    flag = table.flag()
    assert (flag["order_matters"], flag["decided_by"]) == (False, SCOUT)
    assert flag["evidence"]["data"]["reason"] == "the series has no Hardcover id"
    assert flag["evidence"]["data"]["hardcover_series_id"] is None
    assert sources.questions == [("Tide Tales", ("An Author",), [("1", "A book of Tide Tales")])]


@pytest.mark.parametrize(
    ("name", "hardcover_id", "answer", "why"),
    [
        ("The Realm of the Elderlings", 7744, MATTERS, order.DISAGREE),
        ("City Watch", 11094, UNSURE, order.SCOUT_UNSURE),
    ],
)
def test_a_series_that_needs_the_owner_keeps_both_answers_and_the_order_tool_lists_it(
    table, sources, name, hardcover_id, answer, why
):
    table.add(name, hardcover_id)
    sources.answer = answer

    outcome = _decide(table)

    assert (outcome.status, outcome.reason, outcome.retry) == (nso.FOR_OWNER, why, False)
    flag = table.flag()
    assert (flag["order_matters"], flag["decided_by"], flag["reason"]) == (True, None, None)
    assert set(flag["evidence"]) == {"data", "scout"}
    # Where the owner finds it without a log: any later dry run of the order tool.
    plan = tool.plan_order(table.catalog(), tool.PlanInputs())
    assert [e["series_id"] for e in plan.sections["waiting_from_earlier_runs"]] == [str(SERIES_ID)]
    # And the next book of the series does not ask again.
    assert _decide(table).status == nso.ANSWERS_KEPT
    assert len(sources.questions) == 1


# --- a failure decides nothing and leaves the row as it was ---------------------------------------------

KEPT_WITHOUT_AN_ID = {
    "data": {"verdict": None, "main_volumes": 0, "in_smaller": 0, "reason": "r", "hardcover_series_id": None},
    "scout": {"answer": UNSURE, "reason": "r"},
}


@pytest.mark.parametrize("evidence", [None, KEPT_WITHOUT_AN_ID], ids=["a_new_row", "a_row_that_keeps_something"])
def test_when_hardcover_does_not_answer_the_model_is_not_paid_and_the_task_comes_back(table, sources, evidence):
    table.add("Discworld", 1018, evidence=copy.deepcopy(evidence))
    sources.hardcover_says = {}

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.HARDCOVER_UNAVAILABLE, True)
    assert sources.questions == []
    assert table.flag() == {**UNDECIDED, "evidence": evidence}
    # The claim went with the failure: the redelivery can ask at once.
    sources.hardcover_says = None
    assert _decide(table).status == nso.DECIDED


def test_when_the_scout_fails_the_task_ends_and_its_error_text_is_not_logged(table, sources, caplog):
    """The provider was tried five times inside the call, and a call that timed out may be
    billed: the queue must not ask again."""
    table.add("Discworld", 1018)
    sources.answer = RuntimeError("quota for key AIza-secret")

    with caplog.at_level(logging.WARNING):
        outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.SCOUT_FAILED, False)
    assert table.flag() == UNDECIDED
    assert str(SERIES_ID) in caplog.text and "RuntimeError" in caplog.text and "AIza" not in caplog.text


def test_no_valid_answer_is_not_asked_again_by_the_queue(table, sources):
    """The call itself asked twice; a redelivery would pay for the same silence again."""
    table.add("Discworld", 1018)
    sources.answer = None

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.NO_VALID_ANSWER, False)
    assert table.flag() == UNDECIDED
    assert table.catalog().series[str(SERIES_ID)].needs_asking(), "the order tool still finds it"


def test_a_backend_or_key_that_cannot_ask_leaves_the_series_undecided(table, sources, monkeypatch):
    table.add("Discworld", 1018)

    def refuse(**_kwargs):
        raise RepairRefusedError("the scout's backend (claude) does not enforce the answer shape")

    monkeypatch.setattr(tool, "_order_scout", refuse)

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.NOT_CONFIGURED, False)
    assert table.flag() == UNDECIDED and sources.requests == []


def test_an_unforeseen_error_is_raised_and_the_claim_does_not_outlive_it(table, sources, monkeypatch):
    table.add("Discworld", 1018)
    monkeypatch.setattr(tool, "scout_volumes", MagicMock(side_effect=TypeError("a bug")))

    with pytest.raises(TypeError):
        _decide(table)

    assert table.flag() == UNDECIDED


def test_a_table_locked_by_an_operators_apply_brings_the_task_back(table, sources):
    table.add("Discworld", 1018)
    table.locked = True

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.SERIES_LOCKED, True)
    assert sources.requests == [] and sources.questions == []
    assert table.flag() == UNDECIDED


def test_a_lost_connection_is_not_reported_as_a_lock(table, sources, monkeypatch):
    """Raised, it is a 500 with its trace, and the queue brings the task back all the same."""
    table.add("Discworld", 1018)
    lost = OperationalError("UPDATE series", {}, SimpleNamespace(pgcode="57P01"))
    monkeypatch.setattr(order, "claim", MagicMock(side_effect=lost))

    with pytest.raises(OperationalError):
        _decide(table)

    assert table.flag() == UNDECIDED and sources.requests == [] and sources.questions == []


@pytest.mark.parametrize("fault", ["locked", "broken"])
def test_an_answer_that_cannot_be_written_is_final_and_says_so(table, sources, monkeypatch, caplog, fault):
    """It was paid for. Brought back, the task would ask, and pay, on each of six runs."""
    table.add("Discworld", 1018)
    if fault == "locked":
        sources.meanwhile = lambda: setattr(table, "locked", True)
    else:
        monkeypatch.setattr(tool, "execute_plan", MagicMock(side_effect=RuntimeError("the connection is gone")))

    with caplog.at_level(logging.ERROR):
        outcome = _decide(table)

    kind = "OperationalError" if fault == "locked" else "RuntimeError"
    assert (outcome.status, outcome.reason, outcome.retry) == (nso.NOT_STORED, kind, False)
    assert str(SERIES_ID) in caplog.text
    flag = table.flag()
    assert {**flag, "evidence": order.without_claim(flag["evidence"])} == UNDECIDED
    assert len(sources.questions) == 1


def test_the_write_waits_for_its_locks_no_longer_than_every_other_writer(table, sources, monkeypatch):
    """Unbounded, the task would hold a pooled connection (of seven) for as long as an
    operator's apply holds the table."""
    table.add("Discworld", 1018)
    bounded: list[int] = []

    @contextlib.contextmanager
    def bound(session):
        before = len(table.locks)
        yield
        bounded.append(len(table.locks) - before)

    monkeypatch.setattr(service, "bounded_lock_wait", bound)

    assert _decide(table).status == nso.DECIDED

    # The claim's (its lock is the statement's own), then both of the write's.
    assert bounded == [0, 2] and len(table.locks) == 2


# --- once: redelivery, two workers, and what others do meanwhile ---------------------------------------


def test_a_task_delivered_again_after_it_finished_asks_nothing(table, sources):
    table.add("Discworld", 1018)
    _decide(table)
    decided = table.flag()

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.ALREADY_DECIDED, False)
    assert len(sources.questions) == 1 and sources.requests == [1018]
    assert table.flag() == decided


def test_two_workers_at_once_ask_one_question(table, sources):
    """Two books of one new series are imported together: each queued a task. The second worker
    starts while the first waits for the model."""
    table.add("Discworld", 1018)
    second: list[nso.Outcome] = []

    def another_worker():
        sources.meanwhile = lambda: None
        second.append(_decide(table))

    sources.meanwhile = another_worker

    first = _decide(table)

    assert first.status == nso.DECIDED
    assert [(o.status, o.retry) for o in second] == [(nso.BEING_ASKED, False)]
    assert len(sources.questions) == 1 and sources.requests == [1018]
    assert table.flag()["decided_by"] == DATA


def test_no_second_task_can_ask_while_the_first_may_still_be_answered():
    """A request is cut off at 300 s and its task delivered again some 10 s later, but the call
    goes on: by the code's own timeouts a model that hangs on every try is given up only after
    20 minutes. The claim must stand for all of it, or each delivery asks once more."""
    tries = RETRY_OPTIONS.attempts
    one_call = tries * GENAI_TIMEOUT_MS / 1000 + sum(backoff_delay(n, jitter=0) for n in range(tries - 1))
    hardcover = 4 * 10 + 6  # four tries of 10 s, and the waits between them

    longest = hardcover + tool.WORST_CALLS_PER_QUESTION * one_call

    assert longest > 300, "a question can outlast its request"
    assert longest < order.CLAIM_LEASE_SECONDS


def test_the_owners_ruling_made_while_the_model_answered_stands(table, sources):
    table.add("Discworld", 1018)
    ruling = {"order_matters": True, "decided_by": OWNER, "reason": "Mine.", "evidence": {"owner": {"value": "on"}}}
    sources.meanwhile = lambda: table.rows[SERIES_ID].update(copy.deepcopy(ruling))

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.CHANGED_MEANWHILE, False)
    assert table.flag() == ruling


def test_a_run_slower_than_its_claim_does_not_overwrite_the_one_that_took_over(table, sources):
    """Cut off at 300 s, a request's code can still be running when the redelivery asks."""
    table.add("Discworld", 1018)

    def taken_over():
        sources.meanwhile = lambda: None
        table.rows[SERIES_ID]["evidence"] = None  # the lease ended
        assert _decide(table).status == nso.DECIDED
        sources.answer = MATTERS  # the slow run's own answer, a disagreement

    sources.meanwhile = taken_over

    assert _decide(table).status == nso.CHANGED_MEANWHILE
    flag = table.flag()
    assert (flag["order_matters"], flag["decided_by"]) == (False, DATA)
    assert flag["evidence"]["scout"]["answer"] == DOES_NOT_MATTER


def test_an_answer_asked_before_the_owners_clear_is_not_stored(table, sources):
    table.add("Discworld", 1018)
    cleared = {**UNDECIDED, "evidence": {order.CLEARED_AT: "2026-12-28T10:00:00+00:00"}}

    sources.meanwhile = lambda: table.rows[SERIES_ID].update(copy.deepcopy(cleared))

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.CHANGED_MEANWHILE, False)
    assert table.flag() == cleared


def test_an_answer_about_another_hardcover_id_is_not_stored(table, sources):
    """A label's row took a Hardcover id while the scout answered: the rule could speak now."""
    table.add("Tide Tales", None)
    sources.meanwhile = lambda: table.rows[SERIES_ID].update(hardcover_id=1018)

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.CHANGED_MEANWHILE, False)
    assert table.flag() == UNDECIDED
    assert table.catalog().series[str(SERIES_ID)].needs_asking(), "the order tool still finds it"


def test_a_series_merged_away_while_the_model_answered_is_gone(table, sources):
    table.add("Discworld", 1018)
    sources.meanwhile = lambda: table.rows.clear()

    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (nso.GONE, False)
    assert table.rows == {}


SETTLED = [
    ({"decided_by": OWNER, "order_matters": False, "reason": "Mine."}, nso.ALREADY_DECIDED),
    ({"decided_by": SCOUT, "reason": "r"}, nso.ALREADY_DECIDED),
    ({"not_a_series": True}, nso.NOT_A_SERIES),
    ({"works": 0}, nso.NO_WORKS),
    ({"evidence": {"data": {"hardcover_series_id": 1018}, "scout": {}}}, nso.ANSWERS_KEPT),
    # The owner undid a decision on purpose: the new one waits for a report he reviews.
    ({"evidence": {order.CLEARED_AT: "2026-12-28T10:00:00+00:00"}}, nso.CLEARED),
]


@pytest.mark.parametrize(("row", "status"), SETTLED)
def test_a_series_with_nothing_to_ask_is_left_exactly_as_it_is(table, sources, row, status):
    table.add("Discworld", 1018, **row)
    before = copy.deepcopy(table.rows)

    assert nso.settled(SERIES_ID, db_manager=table) == status
    outcome = _decide(table)

    assert (outcome.status, outcome.retry) == (status, False)
    assert table.rows == before
    assert sources.requests == [] and sources.questions == []


def test_a_series_that_is_not_there_is_gone_and_one_to_ask_about_is_not_settled(table):
    assert nso.settled(SERIES_ID, db_manager=table) == nso.GONE
    table.add("Discworld", 1018)
    assert nso.settled(SERIES_ID, db_manager=table) is None


# --- asking for it, after the pass that stored the series ------------------------------------------------


@pytest.fixture
def queue(monkeypatch, table):
    for name in QUEUE_ENV:
        monkeypatch.setenv(name, "set")
    queued: list[tuple] = []

    def _enqueue(series_id, schedule_time, user_id=None):
        queued.append((series_id, user_id, table.open_sessions))
        table.due.append(schedule_time)
        return True

    monkeypatch.setattr(nso, "enqueue_series_order", _enqueue)
    monkeypatch.setattr(nso, "_series_of", lambda session, work_id: list(table.rows))
    return queued


def test_only_the_works_series_that_need_an_answer_are_queued_for_the_reader(table, queue):
    new, kept, decided = UUID(int=1), UUID(int=2), UUID(int=3)
    lost = UUID(int=4)  # stored by an earlier book whose task was lost
    cleared = UUID(int=5)
    table.add("New", 1018, series_id=new)
    table.add("Waits", 7744, series_id=kept, evidence={"data": {}, "scout": {}})
    table.add("Decided", 11094, series_id=decided, decided_by=OWNER)
    table.add("Lost", None, series_id=lost)
    table.add("Cleared", 1157, series_id=cleared, evidence={order.CLEARED_AT: "t"})

    assert nso.request_for_work(WORK_ID, db_manager=table, user_id=READER) == 2

    # With no session open: the enqueue is a network call.
    assert queue == [(str(new), str(READER), 0), (str(lost), str(READER), 0)]


def test_the_question_waits_until_an_import_is_over_and_a_large_one_is_spread_out(table, queue):
    """An import of 330 books takes minutes and needs Hardcover's whole allowance of 60 requests
    a minute; its questions must come after it, and not together."""
    table.add()
    before = datetime.now(UTC)

    for _ in range(200):
        nso.request_for_work(WORK_ID, db_manager=table)

    after = datetime.now(UTC)
    assert min(table.due) >= before + timedelta(hours=1)
    assert max(table.due) <= after + timedelta(hours=2)
    assert max(table.due) - min(table.due) > timedelta(minutes=30)


def test_twenty_books_of_a_new_series_are_one_task_and_a_second_series_is_not_held_back(table, queue, monkeypatch):
    """Through the real enqueue, against a queue that keeps a used name as Cloud Tasks does."""
    monkeypatch.setattr(nso, "enqueue_series_order", tasks.enqueue_series_order)
    monkeypatch.setattr(nso, "_ask_after", lambda: TOMORROW)
    held: dict[str, dict] = {}

    class Queue:
        def create_task(self, *, parent, task, timeout):
            if task["name"] in held:
                raise AlreadyExists("the task's name is in use")
            held[task["name"]] = task

    monkeypatch.setattr(tasks, "_client", Queue)
    first, second = UUID(int=1), UUID(int=2)
    table.add(series_id=first)
    for _ in range(19):
        nso.request_for_work(WORK_ID, db_manager=table, user_id=READER)
    table.add("Other", None, series_id=second)

    nso.request_for_work(WORK_ID, db_manager=table, user_id=READER)

    assert [task["http_request"]["url"].rsplit("/", 1)[1] for task in held.values()] == [
        f"{first}?user_id={READER}",
        f"{second}?user_id={READER}",
    ]


def test_with_no_queue_configured_nothing_is_read_and_the_question_is_never_asked_in_process(
    table, sources, queue, monkeypatch
):
    """Local dev, and the eval. The style scout runs in-process there; this must not: the pass
    runs inside chat turns."""
    monkeypatch.delenv("CLOUD_TASKS_QUEUE")
    table.add()

    assert nso.request_for_work(WORK_ID, db_manager=table, user_id=READER) == 0

    assert table.sessions_opened == 0 and queue == [] and sources.questions == []


def test_a_queue_that_fails_is_tried_once_and_never_fails_the_book(table, queue, monkeypatch, caplog):
    """Each try can cost the reader the enqueue's 5 s deadline, so the first failure ends it."""
    table.add(series_id=UUID(int=1))
    table.add("Other", None, series_id=UUID(int=2))
    tried = []

    def boom(series_id, schedule_time, user_id=None):
        tried.append(series_id)
        raise RuntimeError("Cloud Tasks is down")

    monkeypatch.setattr(nso, "enqueue_series_order", boom)

    with caplog.at_level(logging.ERROR):
        assert nso.request_for_work(WORK_ID, db_manager=table, user_id=READER) == 0

    assert tried == [str(UUID(int=1))]
    assert str(WORK_ID) in caplog.text and str(READER) not in caplog.text


def test_a_database_that_fails_here_never_fails_the_book(queue, caplog):
    broken = MagicMock()
    broken.get_session.side_effect = OperationalError("SELECT", {}, Exception("gone"))

    with caplog.at_level(logging.ERROR):
        assert nso.request_for_work(WORK_ID, db_manager=broken, user_id=READER) == 0

    assert queue == [] and str(WORK_ID) in caplog.text


class _FastPass:
    """`enrich_fast` with its scouts and SQL replaced, and every request for an order decision
    recorded with the sessions open and whether the book was committed."""

    def __init__(self, monkeypatch, *, series_links, existing=None):
        self.open_sessions = self.commits = 0
        self.requested: list[dict] = []
        fast = self

        @contextlib.contextmanager
        def get_session():
            fast.open_sessions += 1
            try:
                yield MagicMock()
                fast.commits += 1
            finally:
                fast.open_sessions -= 1

        monkeypatch.setattr(two_phase, "db_manager", SimpleNamespace(get_session=get_session))
        monkeypatch.setattr(two_phase, "find_existing_work", lambda session, title, author: existing)
        monkeypatch.setattr(two_phase, "create_fast_scout_manager", MagicMock())
        monkeypatch.setattr(two_phase, "_run_scouts", lambda manager, **kwargs: {"Title": kwargs["title"]})
        monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
        monkeypatch.setattr(two_phase, "_plan_series", lambda row: row.update(work_series=list(series_links)))
        monkeypatch.setattr(two_phase, "_persist_row", lambda session, row: SimpleNamespace(id=WORK_ID))
        monkeypatch.setattr(nso, "request_for_work", self._request)

    def _request(self, work_id, *, db_manager, user_id):
        self.requested.append(
            {"work_id": work_id, "user_id": user_id, "open": self.open_sessions, "commits": self.commits}
        )
        return 1


def test_the_fast_pass_asks_once_the_book_is_committed_with_no_session_open(monkeypatch):
    fast = _FastPass(monkeypatch, series_links=["a link"])

    with as_user(READER):
        assert two_phase.enrich_fast("Mort", "Terry Pratchett") == (WORK_ID, True)

    # Two commits before it: the lookup's and the book's.
    assert fast.requested == [{"work_id": WORK_ID, "user_id": READER, "open": 0, "commits": 2}]


@pytest.mark.parametrize(
    ("series_links", "existing", "result"),
    [([], None, (WORK_ID, True)), (["a link"], UUID(int=9), (UUID(int=9), False))],
    ids=["a_book_in_no_series", "a_book_already_there"],
)
def test_a_book_that_stores_no_series_asks_nothing(monkeypatch, series_links, existing, result):
    fast = _FastPass(monkeypatch, series_links=series_links, existing=existing)

    assert two_phase.enrich_fast("Mort", "Terry Pratchett") == result
    assert fast.requested == []


def test_a_request_that_breaks_does_not_fail_the_book(monkeypatch, caplog):
    _FastPass(monkeypatch, series_links=["a link"])
    monkeypatch.setattr(nso, "request_for_work", MagicMock(side_effect=ImportError("a broken deploy")))

    with caplog.at_level(logging.ERROR):
        assert two_phase.enrich_fast("Mort", "Terry Pratchett") == (WORK_ID, True)

    assert str(WORK_ID) in caplog.text


# --- the endpoint: what each outcome tells the queue ----------------------------------------------------


@pytest.fixture
def as_queue(monkeypatch):
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (True, ""))


@pytest.fixture
def live(monkeypatch, table, sources, as_queue):
    """The endpoint over the in-memory table: nothing between them is replaced."""
    monkeypatch.setattr(two_phase, "db_manager", table)
    return table


def _post(series_id=SERIES_ID, *, retry_count: str | None = None, user_id=None):
    headers = {"Authorization": "Bearer x"}
    if retry_count is not None:
        headers["X-CloudTasks-TaskRetryCount"] = retry_count
    query = f"?user_id={user_id}" if user_id is not None else ""
    return client.post(f"/internal/series-order/{series_id}{query}", headers=headers)


def _lines(out: str) -> list[dict]:
    lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return [
        {key: value for key, value in line.items() if key not in ("message", "severity")}
        for line in lines
        if line.get("message") == "series_order"
    ]


def test_the_endpoint_is_closed_to_everyone_but_the_queue(table, sources, monkeypatch):
    monkeypatch.setattr(two_phase, "db_manager", table)
    monkeypatch.setenv("ENRICH_INVOKER_SA", "queue@example.iam")
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://example.run.app")
    monkeypatch.setattr(
        internal_mod, "_verify_oidc", lambda token, audience: {"email": "someone@else", "email_verified": True}
    )
    table.add()

    assert client.post(f"/internal/series-order/{SERIES_ID}").status_code == 401
    assert _post().status_code == 403
    assert table.flag() == UNDECIDED and sources.questions == []


def test_a_task_decides_the_series_and_its_usage_is_the_readers(live, sources, capsys):
    live.add("Discworld", 1018)

    response = _post(user_id=READER)

    assert (response.status_code, response.json()) == (200, {"series_id": str(SERIES_ID), "status": nso.DECIDED})
    assert live.flag()["decided_by"] == DATA
    # Usage rows are written for the user in context (core/usage.py).
    assert sources.readers == [READER]
    out = capsys.readouterr().out
    assert _lines(out) == [{"series_id": str(SERIES_ID), "status": nso.DECIDED}]
    assert str(READER) not in out


def test_a_task_without_a_reader_runs_unattributed(live, sources):
    live.add("Discworld", 1018)
    nobody = current_user_id.set(None)  # the suite's conftest signs a default reader in
    try:
        assert _post().status_code == 200
    finally:
        current_user_id.reset(nobody)

    assert sources.readers == [] and live.flag()["decided_by"] == DATA


def test_a_series_for_the_owner_is_done_for_the_queue_and_says_why(live, sources, capsys):
    live.add("The Realm of the Elderlings", 7744)
    sources.answer = MATTERS

    response = _post()

    answer = {"series_id": str(SERIES_ID), "status": nso.FOR_OWNER, "reason": order.DISAGREE}
    assert (response.status_code, response.json()) == (200, answer)
    assert _lines(capsys.readouterr().out) == [answer]


@pytest.mark.parametrize("retry_count", [None, "0", "4", "many"])
def test_an_outage_brings_the_task_back(live, sources, capsys, retry_count):
    live.add("Discworld", 1018)
    sources.hardcover_says = {}

    response = _post(retry_count=retry_count)

    assert response.status_code == 503
    assert _lines(capsys.readouterr().out) == [{"series_id": str(SERIES_ID), "status": nso.HARDCOVER_UNAVAILABLE}]
    assert live.flag() == UNDECIDED


@pytest.mark.parametrize("retry_count", [None, "1"])
def test_a_task_that_finds_the_series_being_asked_about_ends_and_pays_nothing(live, sources, capsys, retry_count):
    """Delivered again after its request was cut off, a task finds its own claim. The call it
    left may still be answered, and is paid for: the queue is told the task is done."""
    claimed = {order.ASKING: {"token": "the run that was cut off", "at": "now"}}
    live.add("Discworld", 1018, evidence=copy.deepcopy(claimed))

    response = _post(retry_count=retry_count, user_id=READER)

    answer = {"series_id": str(SERIES_ID), "status": nso.BEING_ASKED}
    assert (response.status_code, response.json()) == (200, answer)
    assert _lines(capsys.readouterr().out) == [answer]
    assert sources.requests == [] and sources.questions == []
    assert live.flag() == {**UNDECIDED, "evidence": claimed}


@pytest.mark.parametrize(
    ("answer", "breaks", "status", "reason"),
    [
        (None, False, nso.NO_VALID_ANSWER, None),
        (RuntimeError("quota"), False, nso.SCOUT_FAILED, None),
        (DOES_NOT_MATTER, True, nso.NOT_STORED, "RuntimeError"),
    ],
)
def test_one_task_pays_for_one_question_whatever_follows_it(
    live, sources, monkeypatch, capsys, answer, breaks, status, reason
):
    live.add("Discworld", 1018)
    sources.answer = answer
    if breaks:
        monkeypatch.setattr(tool, "execute_plan", MagicMock(side_effect=RuntimeError("gone")))

    response = _post()

    # 200 is what stops the queue; the line is what an operator can find it by.
    said = {"series_id": str(SERIES_ID), "status": status, **({"reason": reason} if reason else {})}
    assert (response.status_code, response.json()) == (200, said)
    assert _lines(capsys.readouterr().out) == [said]
    assert len(sources.questions) == 1 and live.flag() == UNDECIDED


def test_the_last_run_of_an_outage_ends_the_task_and_says_why(live, sources, capsys):
    live.add("Discworld", 1018)
    sources.hardcover_says = {}

    response = _post(retry_count="5")

    answer = {"series_id": str(SERIES_ID), "status": "gave_up", "reason": nso.HARDCOVER_UNAVAILABLE}
    assert (response.status_code, response.json()) == (200, answer)
    assert _lines(capsys.readouterr().out) == [answer]
    # Lost to the queue, not to us: still what the order tool asks about.
    assert live.flag() == UNDECIDED
    assert tool.choose_scope(live.catalog())[0] == [str(SERIES_ID)]


def test_a_task_that_keeps_crashing_is_not_run_a_seventh_time(live, sources, monkeypatch, capsys):
    live.add("Discworld", 1018)
    monkeypatch.setattr(
        internal_mod.budgets, "enrichment_allowed", lambda user_id: pytest.fail("a given-up task read the budget")
    )

    response = _post(retry_count="6")

    assert (response.status_code, response.json()["status"]) == (200, "gave_up")
    assert _lines(capsys.readouterr().out) == [{"series_id": str(SERIES_ID), "status": "gave_up"}]
    assert sources.requests == [] and live.flag() == UNDECIDED


def test_a_finished_task_delivered_again_reads_no_budget_and_is_never_put_off(live, sources, monkeypatch, capsys):
    """Over budget, a task with nothing left to ask must not be put back for tomorrow."""
    live.add("Discworld", 1018, decided_by=SCOUT, reason="r")
    monkeypatch.setattr(
        internal_mod.budgets, "enrichment_allowed", lambda user_id: pytest.fail("nothing to ask, nothing to pay")
    )

    response = _post(user_id=READER)

    assert (response.status_code, response.json()["status"]) == (200, nso.ALREADY_DECIDED)
    assert _lines(capsys.readouterr().out) == []


def test_over_budget_the_question_is_put_off_until_the_budget_is_new(live, sources, monkeypatch, capsys):
    live.add("Discworld", 1018)
    asked_for = []
    monkeypatch.setattr(
        internal_mod.budgets, "enrichment_allowed", lambda user_id: (asked_for.append(user_id), (False, "over"))[1]
    )
    monkeypatch.setattr(internal_mod.budgets, "next_utc_day_start_with_jitter", lambda: TOMORROW)
    queued = []
    monkeypatch.setattr(tasks, "enqueue_series_order", lambda *args, **kwargs: queued.append((args, kwargs)) or True)

    response = _post(user_id=READER)

    assert (response.status_code, response.json()) == (
        200,
        {"series_id": str(SERIES_ID), "status": "deferred", "until": TOMORROW.isoformat()},
    )
    assert asked_for == [READER]
    assert queued == [((str(SERIES_ID), TOMORROW), {"user_id": str(READER)})]
    assert sources.requests == [] and sources.questions == [] and live.flag() == UNDECIDED
    assert _lines(capsys.readouterr().out) == []


def test_a_question_that_cannot_be_put_off_is_left_to_the_order_tool(live, sources, monkeypatch, caplog):
    live.add("Discworld", 1018)
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (False, "over"))
    monkeypatch.setattr(tasks, "enqueue_series_order", MagicMock(side_effect=RuntimeError("down")))

    with caplog.at_level(logging.WARNING):
        response = _post(series_id=SERIES_ID, user_id=READER)

    assert (response.status_code, response.json()["status"]) == (200, "deferred_enqueue_failed")
    assert live.flag() == UNDECIDED and sources.questions == []
    assert str(READER) not in caplog.text


def test_the_endpoint_answers_for_a_series_that_is_not_there(live):
    response = _post(series_id=uuid4())

    # 200: a 404 would only be delivered again, and a retry does not bring the row back.
    assert (response.status_code, response.json()["status"]) == (200, nso.GONE)
