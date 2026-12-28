"""GH #300 against Postgres (CI): a book brings a new series, and the series gets its order
decision by itself.

The whole path is the real one: the fast pass stores the book and queues, the queued task is
delivered to the endpoint, the claim, the plan and the writes run on Postgres, and the order
report's command line finds what is left. Replaced: the fast pass's scouts, Cloud Tasks, the
queue's token check, Hardcover's series-side request (its recorded answers) and the model
behind the real scout. A usage row is written as the real provider writes it.

What the unit tests cannot say and these do: the claim's SQL (its lease by the database's
clock, two connections at once, what it leaves of the evidence), the reads of one series, and
that no pooled connection is checked out while a source is asked."""

from __future__ import annotations

import json
import threading
import time
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, text

from agentic_librarian.api import internal as internal_mod
from agentic_librarian.api.main import app
from agentic_librarian.core import budgets, usage
from agentic_librarian.core.user_context import DEFAULT_USER_ID, as_user
from agentic_librarian.db.session import DatabaseManager
from agentic_librarian.enrichment import new_series_order as nso
from agentic_librarian.enrichment import two_phase
from agentic_librarian.etl import report_store
from agentic_librarian.etl import series_order as tool
from agentic_librarian.scouts import grounded_llm
from agentic_librarian.scouts.grounded_llm import StructuredAnswer
from agentic_librarian.scouts.schemas import SeriesOrderAnswer
from agentic_librarian.scouts.series_order_scout import SeriesOrderScout
from agentic_librarian.series import order, service
from agentic_librarian.series.order import DATA, DOES_NOT_MATTER, MATTERS, OWNER, SCOUT
from test.integration.test_series_order_db import FakeHardcover

pytestmark = pytest.mark.db_integration

DISCWORLD = {"series_id": 1018, "name": "Discworld", "position": 8, "details": "8", "compilation": False,
             "primary_books_count": 41}  # fmt: skip
ELDERLINGS = {"series_id": 7744, "name": "The Realm of the Elderlings", "position": 1, "details": "1",
              "compilation": False, "primary_books_count": 16}  # fmt: skip
MODEL = "a-fake-model"


class Model:
    """The grounded model behind the real `SeriesOrderScout`: one answer a call, one usage row
    a call, as the provider writes it."""

    model_name = MODEL

    def __init__(self, manager: DatabaseManager) -> None:
        self.manager = manager
        self.prompts: list[str] = []
        self.connections: list[int] = []
        self.answer: object = DOES_NOT_MATTER
        self.meanwhile = lambda: None

    def generate_json(self, prompt, schema, grounded=True, caller=""):
        self.prompts.append(prompt)
        self.connections.append(self.manager.engine.pool.checkedout())
        self.meanwhile()
        grounded_llm.record_llm_call("gemini", MODEL, 400, 40)
        if isinstance(self.answer, Exception):
            raise self.answer
        data = None if self.answer is None else SeriesOrderAnswer(answer=self.answer, reason="The scout's reason.")
        return StructuredAnswer(data, True, ("a search",), ("https://example.org",), "present", "")


class Hardcover(FakeHardcover):
    def __init__(self, manager: DatabaseManager) -> None:
        super().__init__()
        self.manager = manager
        self.connections: list[int] = []
        self.down = False

    def _make_request(self, method, url, **kwargs):
        self.connections.append(self.manager.engine.pool.checkedout())
        answer = super()._make_request(method, url, **kwargs)
        return {} if self.down else answer


@pytest.fixture
def manager(db_url, monkeypatch):
    m = DatabaseManager(db_url)
    for module in (two_phase, usage, budgets):
        monkeypatch.setattr(module, "db_manager", m)
    monkeypatch.setenv("DATABASE_URL", db_url)  # the order report's command line
    yield m
    m.engine.dispose()


@pytest.fixture
def model(manager, monkeypatch) -> Model:
    fake = Model(manager)
    monkeypatch.setattr(
        tool, "_order_scout", lambda **_kwargs: SeriesOrderScout(api_key="fake", model_name=MODEL, llm=fake)
    )
    return fake


@pytest.fixture
def hardcover(manager, monkeypatch) -> Hardcover:
    fake = Hardcover(manager)
    monkeypatch.setattr(tool, "_hardcover_scout", lambda: fake)
    return fake


@pytest.fixture
def queued(manager, monkeypatch) -> list[tuple[str, str | None]]:
    """The tasks queued, with the probe that each was queued with no connection checked out."""
    for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA"):
        monkeypatch.setenv(name, "set")
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    tasks: list[tuple[str, str | None]] = []
    open_when_queued: list[int] = []

    def _enqueue(series_id, schedule_time, user_id=None):
        open_when_queued.append(manager.engine.pool.checkedout())
        tasks.append((series_id, user_id))
        return True

    monkeypatch.setattr(nso, "enqueue_series_order", _enqueue)
    yield tasks
    assert set(open_when_queued) <= {0}


def _add_book(monkeypatch, title: str, author: str, *links: dict) -> UUID:
    """A reader adds a book no one has: the real fast pass over one fixed scouted record."""

    class Scouts:
        def enrich(self, title, author, format="Paperback", **kwargs):
            return {
                "title": title,
                "contributors": [{"name": author, "role": "Author"}],
                "genres": [],
                "moods": [],
                "source_priority": ["HardcoverScout"],
                "series_links": list(links),
            }

    monkeypatch.setattr(two_phase, "create_fast_scout_manager", Scouts)
    with as_user(DEFAULT_USER_ID):
        work_id, created = two_phase.enrich_fast(title, author, "ebook")
    assert created is True
    return work_id


def _deliver(task: tuple[str, str | None], *, retry_count: int = 0):
    series_id, user_id = task
    return TestClient(app).post(
        f"/internal/series-order/{series_id}",
        params={"user_id": user_id} if user_id else {},
        headers={"X-CloudTasks-TaskRetryCount": str(retry_count)},
    )


_TABLES = {
    "works": "SELECT id, title FROM works",
    "authors": "SELECT id, name FROM authors",
    "work_contributors": "SELECT work_id, author_id, role FROM work_contributors",
    "work_series": "SELECT work_id, series_id, position, position_text, source, agreed_with FROM work_series",
    # Every column the task must not touch.
    "series": (
        "SELECT id, name, match_key, alias_keys, hardcover_series_id, main_books_count, alias_hardcover_ids, "
        "owner_named_at, not_a_series_at, merged_series_ids FROM series"
    ),
}


def _all(manager, sql: str, **values) -> list[tuple]:
    with manager.engine.connect() as connection:
        return [tuple(row) for row in connection.execute(text(sql), values)]


def _catalog(manager) -> dict[str, list]:
    return {table: sorted(_all(manager, sql), key=str) for table, sql in _TABLES.items()}


def _flag(manager, series_id) -> tuple:
    """(order_matters, decided_by, decided?, reason, evidence)"""
    (row,) = _all(
        manager,
        "SELECT order_matters, order_decided_by, order_decided_at IS NOT NULL, order_reason, order_evidence "
        "FROM series WHERE id = :id",
        id=UUID(str(series_id)),
    )
    return row


def _usage(manager) -> list[tuple]:
    return _all(manager, "SELECT user_id, key_source, vendor, model, input_tokens, output_tokens FROM usage")


NEW_ROW = (True, None, False, None, None)
ONE_CALL = (DEFAULT_USER_ID, "app", "gemini", MODEL, 400, 40)


def _dry_run(tmp_path, name: str, *extra: str) -> dict:
    report = tmp_path / name
    arguments = ["--report", str(report), "--request-interval", "0", *extra]
    if "--rulings-only" not in extra:
        arguments += ["--checkpoint", str(tmp_path / "answers.jsonl")]
    assert tool.main(arguments) == 0
    return json.loads(report.read_text(encoding="utf-8"))


def _apply(tmp_path, name: str) -> int:
    report = tmp_path / name
    pin = report_store.sha256(report.read_bytes())
    return tool.main(["--apply", "--report", str(report), "--expect-report-sha256", pin])


# --- the whole path -------------------------------------------------------------------------------------


def test_the_first_book_of_a_series_gets_the_series_decided(
    manager, queued, hardcover, model, monkeypatch, tmp_path, capsys
):
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)

    ((series_id, reader),) = queued
    assert reader == str(DEFAULT_USER_ID)
    assert _flag(manager, series_id) == NEW_ROW and _usage(manager) == [], "the add asked nothing"
    before = _catalog(manager)

    response = _deliver(queued[0])

    assert (response.status_code, response.json()["status"]) == (200, nso.DECIDED)
    matters, decided_by, decided, reason, evidence = _flag(manager, series_id)
    assert (matters, decided_by, decided) == (False, DATA, True)
    assert reason == "40 of 41 main volumes are in smaller series"
    assert set(evidence) == {"data", "scout"}
    assert evidence["scout"]["asked_by"] == tool.NEW_SERIES_TASK and evidence["scout"]["prompt_version"] == 1
    assert _catalog(manager) == before, "only the order columns of that row changed"
    assert _usage(manager) == [ONE_CALL]
    assert hardcover.asked == [1018] and len(model.prompts) == 1
    assert hardcover.connections == [0] and model.connections == [0], "a connection was held during a call"

    # Delivered again, and a second book of the series: nothing more is asked, queued or paid.
    assert _deliver(queued[0], retry_count=1).json()["status"] == nso.ALREADY_DECIDED
    _add_book(monkeypatch, "Mort", "Terry Pratchett", {**DISCWORLD, "position": 4, "details": "4"})
    assert len(queued) == 1 and len(model.prompts) == 1 and _usage(manager) == [ONE_CALL]

    # The owner reads it in the next order report, which asks nothing.
    report = _dry_run(tmp_path, "later.json")
    (listed,) = report["decided_by_new_series_tasks"]
    assert (listed["series_id"], listed["order_matters"], listed["decided_by"]) == (series_id, False, DATA)
    assert report["operations"] == [] and len(model.prompts) == 1 and hardcover.asked == [1018]


def test_a_series_that_needs_the_owner_is_found_by_the_report_and_ruled_on(
    manager, queued, hardcover, model, monkeypatch, tmp_path
):
    """The rule calls the umbrella a universe list and the scout says its order matters."""
    model.answer = MATTERS
    _add_book(monkeypatch, "Assassin's Apprentice", "Robin Hobb", ELDERLINGS)
    ((series_id, _reader),) = queued

    assert _deliver(queued[0]).json() == {"series_id": series_id, "status": nso.FOR_OWNER, "reason": order.DISAGREE}

    matters, decided_by, decided, reason, evidence = _flag(manager, series_id)
    assert (matters, decided_by, decided, reason) == (True, None, False, None)
    assert (evidence["data"]["verdict"], evidence["scout"]["answer"]) == (order.UNIVERSE_LIST, MATTERS)
    report = _dry_run(tmp_path, "waiting.json")
    assert [e["series_id"] for e in report["waiting_from_earlier_runs"]] == [series_id]
    assert len(model.prompts) == 1

    _dry_run(tmp_path, "ruling.json", "--rulings-only", "--set-order", series_id, "on", "The trilogies in order.")
    assert _apply(tmp_path, "ruling.json") == 0
    ruled = _flag(manager, series_id)
    assert ruled[:4] == (True, OWNER, True, "The trilogies in order.")

    # His word stands against the task, delivered once more, and against the series' next book.
    assert _deliver(queued[0], retry_count=2).json()["status"] == nso.ALREADY_DECIDED
    _add_book(monkeypatch, "Royal Assassin", "Robin Hobb", {**ELDERLINGS, "position": 2, "details": "2"})
    assert _flag(manager, series_id) == ruled and len(queued) == 1 and len(model.prompts) == 1


def test_a_label_row_with_no_hardcover_id_is_decided_by_the_scout_on_one_book(
    manager, queued, hardcover, model, monkeypatch
):
    model.answer = MATTERS
    _add_book(monkeypatch, "Unsouled (Cradle, #1)", "Will Wight")
    ((series_id, _reader),) = queued

    assert _deliver(queued[0]).json()["status"] == nso.DECIDED

    matters, decided_by, decided, _reason, evidence = _flag(manager, series_id)
    assert (matters, decided_by, decided) == (True, SCOUT, True)
    assert evidence["data"]["hardcover_series_id"] is None
    assert hardcover.asked == [] and "- #1 Unsouled (Cradle, #1)" in model.prompts[0]


# --- failures ---------------------------------------------------------------------------------------------


def test_an_outage_leaves_the_row_as_it_was_and_the_order_report_picks_the_series_up(
    manager, queued, hardcover, model, monkeypatch, tmp_path
):
    hardcover.down = True
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    ((series_id, _reader),) = queued

    assert _deliver(queued[0]).status_code == 503
    assert _deliver(queued[0], retry_count=5).json() == {
        "series_id": series_id,
        "status": "gave_up",
        "reason": nso.HARDCOVER_UNAVAILABLE,
    }

    # SQL NULL again, not an empty object: exactly a new row.
    assert _flag(manager, series_id) == NEW_ROW
    assert model.prompts == [] and _usage(manager) == []

    # Lost to the queue; found by a second book of the series, and by the operator's report.
    _add_book(monkeypatch, "Mort", "Terry Pratchett", {**DISCWORLD, "position": 4, "details": "4"})
    assert [task[0] for task in queued] == [series_id, series_id]
    hardcover.down = False
    report = _dry_run(tmp_path, "sweep.json")
    assert [(token[0], token[1]) for token in report["operations"]] == [(tool.SET_ORDER, series_id)]
    assert _apply(tmp_path, "sweep.json") == 0
    assert _flag(manager, series_id)[:3] == (False, DATA, True)


@pytest.mark.parametrize(
    ("answer", "status"),
    [(None, nso.NO_VALID_ANSWER), (RuntimeError("quota"), nso.SCOUT_FAILED)],
    ids=["no_valid_answer", "scout_down"],
)
def test_a_scout_without_an_answer_stores_nothing_and_is_metered(
    manager, queued, hardcover, model, monkeypatch, answer, status
):
    model.answer = answer
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)

    response = _deliver(queued[0])

    # 200: the queue must not bring back a question that was paid for.
    assert (response.status_code, response.json()["status"]) == (200, status)
    assert _flag(manager, queued[0][0]) == NEW_ROW
    assert _usage(manager) == [ONE_CALL]


def test_an_apply_that_holds_the_table_brings_the_task_back_within_seconds(
    manager, queued, hardcover, model, monkeypatch
):
    """The links backfill's apply takes this lock: the task must not hold a pooled connection
    for as long as that takes."""
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    ((series_id, _reader),) = queued

    with manager.engine.begin() as apply:
        apply.execute(text("LOCK TABLE series IN SHARE ROW EXCLUSIVE MODE"))
        assert nso.decide(UUID(series_id), db_manager=manager) == nso.Outcome(nso.SERIES_LOCKED, retry=True)

    assert _flag(manager, series_id) == NEW_ROW and model.prompts == [] and hardcover.asked == []


def test_a_write_that_finds_the_table_locked_gives_up_within_seconds_and_for_good(
    manager, queued, hardcover, model, monkeypatch
):
    """The apply starts while the model answers. Without the limit the task would hold one of the
    service's seven connections until the apply is over; here it holds the lock for 30 s."""
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    ((series_id, _reader),) = queued
    apply = manager.engine.connect()
    release = threading.Timer(30, apply.rollback)
    model.meanwhile = lambda: apply.execute(text("LOCK TABLE series IN SHARE ROW EXCLUSIVE MODE"))
    started = time.monotonic()
    release.start()
    try:
        response = _deliver(queued[0])
        waited = time.monotonic() - started
    finally:
        release.cancel()
        apply.rollback()
        apply.close()

    # Two waits of `service.SERIES_LOCK_WAIT`, 3 s: the write's, and the release's after it.
    assert waited < 20
    said = {"series_id": series_id, "status": nso.NOT_STORED, "reason": "OperationalError"}
    assert (response.status_code, response.json()) == (200, said)
    matters, decided_by, decided, reason, evidence = _flag(manager, series_id)
    assert (matters, decided_by, decided, reason) == (True, None, False, None)
    assert order.without_claim(evidence) is None and _holder(evidence) is not None
    # Its claim is left. Delivered again it asks nothing; the operator's report still can.
    assert _deliver(queued[0], retry_count=1).json()["status"] == nso.BEING_ASKED
    assert len(model.prompts) == 1 and _usage(manager) == [ONE_CALL]


# --- once ---------------------------------------------------------------------------------------------------


def test_two_workers_at_once_ask_one_question(manager, queued, hardcover, model, monkeypatch):
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    series_id = UUID(queued[0][0])
    asking, answer_now = threading.Event(), threading.Event()

    def hold():
        asking.set()
        assert answer_now.wait(timeout=30)

    model.meanwhile = hold
    first: list[nso.Outcome] = []

    def worker():
        with as_user(DEFAULT_USER_ID):
            first.append(nso.decide(series_id, db_manager=manager))

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert asking.wait(timeout=30)
        assert nso.decide(series_id, db_manager=manager) == nso.Outcome(nso.BEING_ASKED)
    finally:
        answer_now.set()
        thread.join(timeout=30)

    assert first == [nso.Outcome(nso.DECIDED)]
    assert len(model.prompts) == 1 and hardcover.asked == [1018] and _usage(manager) == [ONE_CALL]
    assert _flag(manager, series_id)[:3] == (False, DATA, True)


def test_a_reviewed_ruling_applies_while_the_model_is_answering_and_wins(
    manager, queued, hardcover, model, monkeypatch, tmp_path
):
    """The claim is not drift: the owner's report was made before the task took it."""
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    ((series_id, _reader),) = queued
    _dry_run(tmp_path, "ruling.json", "--rulings-only", "--set-order", series_id, "on", "Mine.")
    applied: list[int] = []
    model.meanwhile = lambda: applied.append(_apply(tmp_path, "ruling.json"))

    assert _deliver(queued[0]).json()["status"] == nso.CHANGED_MEANWHILE

    assert applied == [0]
    assert _flag(manager, series_id) == (True, OWNER, True, "Mine.", {"owner": {"value": "on", "reason": "Mine."}})
    assert _deliver(queued[0], retry_count=1).json()["status"] == nso.ALREADY_DECIDED


def test_a_series_the_owner_cleared_waits_for_his_report(manager, queued, hardcover, model, monkeypatch, tmp_path):
    """He undid the decision on purpose: a new book must not bring another one unreviewed."""
    _add_book(monkeypatch, "Guards! Guards!", "Terry Pratchett", DISCWORLD)
    ((series_id, _reader),) = queued
    assert _deliver(queued[0]).json()["status"] == nso.DECIDED
    _dry_run(tmp_path, "clear.json", "--rulings-only", "--set-order", series_id, "clear", "I want to see it again.")
    assert _apply(tmp_path, "clear.json") == 0
    cleared = _flag(manager, series_id)
    assert cleared[:4] == NEW_ROW[:4] and set(cleared[4]) == {order.CLEARED_AT}

    _add_book(monkeypatch, "Mort", "Terry Pratchett", {**DISCWORLD, "position": 4, "details": "4"})
    assert len(queued) == 1
    assert _deliver(queued[0], retry_count=1).json()["status"] == nso.CLEARED
    assert _flag(manager, series_id) == cleared and len(model.prompts) == 1

    report = _dry_run(tmp_path, "review.json")
    assert [(token[0], token[1]) for token in report["operations"]] == [(tool.SET_ORDER, series_id)]
    assert _flag(manager, series_id) == cleared, "nothing is decided before he approves the report"
    assert _apply(tmp_path, "review.json") == 0
    assert _flag(manager, series_id)[:3] == (False, DATA, True)


# --- the claim's SQL ------------------------------------------------------------------------------------------


def _series(manager, **columns) -> UUID:
    series_id = uuid4()
    with manager.get_session() as session:
        session.execute(insert(service.SERIES).values(id=series_id, name="A", match_key="a", **columns))
    return series_id


def _claim(manager, series_id, token: str) -> bool:
    with manager.get_session() as session:
        return order.claim(session, series_id, token)


def _holder(evidence: dict | None) -> str | None:
    return (evidence or {}).get(order.ASKING, {}).get("token")


def _release(manager, series_id, token: str) -> int:
    with manager.get_session() as session:
        return order.release_claim(session, series_id, token)


KEPT = {"data": {"hardcover_series_id": None}, "scout": {"answer": "unsure"}, order.CLEARED_AT: "2026-12-28"}


@pytest.mark.parametrize("evidence", [None, KEPT], ids=["a_new_row", "a_row_that_keeps_something"])
def test_a_claim_adds_to_the_evidence_and_its_release_takes_only_itself(manager, evidence):
    series_id = _series(manager, **({} if evidence is None else {"order_evidence": evidence}))
    before = _flag(manager, series_id)

    assert _claim(manager, series_id, "mine") is True

    claimed = _flag(manager, series_id)
    assert claimed[:4] == before[:4]
    assert _holder(claimed[4]) == "mine" and order.without_claim(claimed[4]) == evidence
    assert _claim(manager, series_id, "another") is False
    assert _release(manager, series_id, "another") == 0 and _flag(manager, series_id) == claimed
    assert _release(manager, series_id, "mine") == 1
    assert _flag(manager, series_id) == before


@pytest.mark.parametrize(
    ("age", "taken"), [(order.CLAIM_LEASE_SECONDS - 30, False), (order.CLAIM_LEASE_SECONDS + 1, True)]
)
def test_a_claim_ends_when_its_lease_does(manager, age, taken):
    series_id = _series(manager)
    assert _claim(manager, series_id, "a run that died") is True
    with manager.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE series SET order_evidence = jsonb_set(order_evidence, '{asking,at}', "
                "to_jsonb(now() - make_interval(secs => :age))) WHERE id = :id"
            ),
            {"age": age, "id": series_id},
        )

    assert _claim(manager, series_id, "the next run") is taken

    holder = "the next run" if taken else "a run that died"
    assert _holder(_flag(manager, series_id)[4]) == holder


def test_a_decided_or_dismissed_row_cannot_be_claimed(manager):
    owned = _series(manager, order_decided_by=OWNER, order_matters=False, order_reason="Mine.")
    dismissed = _series(manager, not_a_series_at=text("now()"))
    before = [_flag(manager, series_id) for series_id in (owned, dismissed)]

    assert [_claim(manager, series_id, "t") for series_id in (owned, dismissed)] == [False, False]

    assert [_flag(manager, series_id) for series_id in (owned, dismissed)] == before


def test_the_second_of_two_claims_waits_for_the_first_to_commit_and_loses(manager):
    series_id = _series(manager)
    finished, second = threading.Event(), []

    def claim_second():
        second.append(_claim(manager, series_id, "second"))
        finished.set()

    with manager.get_session() as session:
        assert order.claim(session, series_id, "first") is True
        thread = threading.Thread(target=claim_second)
        thread.start()
        assert not finished.wait(timeout=1.0)
    thread.join(timeout=30)

    assert second == [False]
    assert _holder(_flag(manager, series_id)[4]) == "first"
