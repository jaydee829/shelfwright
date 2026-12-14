"""Style tags in deep enrichment (GH #72): what each STYLE_SCOUT_MODE does, that the scout
runs with no session open, and that nothing here can fail or retry the enrichment task.
No database and no model call: sessions, the scout and the queue are fakes."""

from __future__ import annotations

from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from agentic_librarian.api import internal as internal_mod
from agentic_librarian.api.main import app
from agentic_librarian.enrichment import style_scout, tasks, two_phase
from agentic_librarian.orchestration import definitions
from agentic_librarian.scouts.metadata_scout import AudiobookScout, DirectKnowledgeScout, LLMTropeScout
from agentic_librarian.style_vocab import service
from agentic_librarian.style_vocab.pipeline import Deadline, Subject
from agentic_librarian.style_vocab.vocabulary import SEED_VOCABULARY, Entity
from test.style_fakes import ApiError, FakeScout

client = TestClient(app)


@pytest.fixture(autouse=True)
def _no_queue(monkeypatch):
    for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA", "STYLE_SCOUT_MODE"):
        monkeypatch.delenv(name, raising=False)


class CountingManager:
    """A db_manager whose sessions only count how many are open."""

    def __init__(self):
        self.open = 0
        self.opened = 0

    def get_session(self):
        manager = self

        class _Session:
            def __enter__(self):
                manager.open += 1
                manager.opened += 1
                return MagicMock()

            def __exit__(self, *exc):
                manager.open -= 1
                return False

        return _Session()


def _subjects():
    return [
        Subject(Entity.WORK, uuid4(), title="An Invented Book", authors=("Ann Author",)),
        Subject(Entity.EDITION, uuid4(), title="An Invented Book", authors=("Ann Author",), narrators=("Ned N",)),
        Subject(Entity.AUTHOR, uuid4(), name="Ann Author"),
        Subject(Entity.NARRATOR, uuid4(), name="Ned N"),
    ]


@pytest.fixture
def wired(monkeypatch):
    """run_for_work with the SQL replaced: four unscouted subjects, none scouted meanwhile,
    and stores and failure notes recorded instead of written."""
    subjects = _subjects()
    stored: list[tuple[Entity, object]] = []
    failures: list[tuple[Entity, str]] = []
    monkeypatch.setattr(style_scout, "unscouted_subjects", lambda session, work_id: list(subjects))
    monkeypatch.setattr(style_scout, "_scouted_ids", lambda session, entity, ids: set())

    def fake_store(session, entity, entity_id, merged, evidence, *, vocabulary):
        assert vocabulary is SEED_VOCABULARY  # the vocabulary read for this subject
        stored.append((entity, merged))
        return service.StoreResult(service.TAGGED if merged is not None else service.NOT_ENOUGH_EVIDENCE)

    def fake_failure(session, entity, entity_id, reason, **_):
        failures.append((entity, reason))
        return True

    monkeypatch.setattr(service, "store_scout", fake_store)
    monkeypatch.setattr(service, "record_scout_failure", fake_failure)
    monkeypatch.setattr(service, "load_vocabulary", lambda session: SEED_VOCABULARY)
    return subjects, stored, failures


def test_no_session_is_open_during_any_scout_call(wired):
    """The #94 rule for the new path: names are read, the session closes, the scout runs,
    and only then is a session opened to store."""
    manager = CountingManager()
    open_during_calls: list[int] = []
    scout = FakeScout(on_call=lambda method, key: open_during_calls.append(manager.open))

    summary = style_scout.run_for_work(uuid4(), db_manager=manager, scout=scout)

    assert len(open_during_calls) >= 4 * 5  # every subject made several calls
    assert max(open_during_calls) == 0  # THE assertion
    assert manager.open == 0
    assert len(summary.scouted) == 4
    assert summary.failed == {} and summary.remaining == 0 and not summary.outage


def test_every_unscouted_subject_is_scouted_and_stored_once(wired):
    subjects, stored, failures = wired
    scout = FakeScout()
    summary = style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=scout)

    assert [entity for entity, _merged in stored] == [Entity.WORK, Entity.EDITION, Entity.AUTHOR, Entity.NARRATOR]
    assert all(merged is not None for _entity, merged in stored)
    assert scout.count("research") == 4
    assert failures == []
    assert set(summary.scouted) == {f"{s.entity.value}:{s.entity_id}" for s in subjects}


def test_a_subject_scouted_by_another_task_meanwhile_is_skipped(wired, monkeypatch):
    subjects, stored, _failures = wired
    author = subjects[2]
    monkeypatch.setattr(
        style_scout,
        "_scouted_ids",
        lambda session, entity, ids: {author.entity_id} if entity is Entity.AUTHOR else set(),
    )
    scout = FakeScout()
    style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=scout)

    assert Entity.AUTHOR not in [entity for entity, _merged in stored]
    assert "Ann Author" not in scout.researched()


def test_a_failed_subject_is_noted_on_its_record_and_the_others_still_run(wired):
    _subjects_, stored, failures = wired
    scout = FakeScout({"Ann Author": ValueError("blocked response")})
    summary = style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=scout)

    assert [entity for entity, _merged in stored] == [Entity.WORK, Entity.EDITION, Entity.NARRATOR]
    assert [entity for entity, _reason in failures] == [Entity.AUTHOR]
    assert "blocked response" in failures[0][1]
    assert list(summary.failed.values()) == ["research failed"]


def test_a_provider_outage_is_noted_and_stops_the_rest_without_raising(wired):
    subjects, stored, failures = wired
    # The edition is the second subject; its title is the work's, so key the outage on a call count.
    calls = {"n": 0}

    class Down(FakeScout):
        def research_edition_style(self, title, authors, narrators, *, before_retry=None):
            calls["n"] += 1
            raise ApiError(429, "quota exceeded")

    scout = Down()
    summary = style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=scout)

    assert [entity for entity, _merged in stored] == [Entity.WORK]
    assert [entity for entity, _reason in failures] == [Entity.EDITION]
    assert failures[0][1].startswith("provider outage")
    assert summary.outage is True
    assert summary.remaining == 2  # the author and the narrator were not started
    assert "Ann Author" not in scout.researched()


def test_the_time_budget_stops_between_subjects_and_leaves_no_failure_note(wired):
    _subjects_, stored, failures = wired
    now = [0.0]
    deadline = Deadline(10, clock=lambda: now[0])

    def tick(method, key):
        now[0] += 1  # every model call takes a second; a subject is six calls

    summary = style_scout.run_for_work(
        uuid4(), db_manager=CountingManager(), scout=FakeScout(on_call=tick), deadline=deadline
    )

    assert [entity for entity, _merged in stored] == [Entity.WORK]
    assert failures == []  # half a scout is not a failed scout
    assert summary.remaining == 3
    assert summary.outage is False


def test_a_subject_started_before_the_budget_may_finish_inside_the_grace(wired):
    """The edition starts at 6 s, inside the 10 s budget, and needs calls until 11 s: with a
    call deadline of 20 s it finishes instead of being abandoned after its paid research
    call. The author would start at 11 s, past the budget, so it is left for a new round."""
    _subjects_, stored, failures = wired
    now = [0.0]

    def tick(method, key):
        now[0] += 1

    summary = style_scout.run_for_work(
        uuid4(),
        db_manager=CountingManager(),
        scout=FakeScout(on_call=tick),
        deadline=Deadline(10, clock=lambda: now[0]),
        call_deadline=Deadline(20, clock=lambda: now[0]),
    )

    assert [entity for entity, _merged in stored] == [Entity.WORK, Entity.EDITION]
    assert failures == []
    assert summary.remaining == 2


def test_the_default_call_deadline_is_the_budget_plus_the_grace(monkeypatch):
    seen = {}

    def fake_scout_subject(scout, subject, *, vocabulary, deadline):
        seen["deadline"] = deadline
        raise style_scout.TimeBudgetExceededError("stop")

    monkeypatch.setattr(style_scout, "unscouted_subjects", lambda session, work_id: _subjects()[:1])
    monkeypatch.setattr(style_scout, "_scouted_ids", lambda session, entity, ids: set())
    monkeypatch.setattr(style_scout.pipeline, "scout_subject", fake_scout_subject)
    monkeypatch.setattr(service, "load_vocabulary", lambda session: SEED_VOCABULARY)
    monkeypatch.setenv("STYLE_SCOUT_TIME_BUDGET_SECONDS", "100")
    clock = {"now": 0.0}
    monkeypatch.setattr(style_scout, "Deadline", lambda seconds: Deadline(seconds, clock=lambda: clock["now"]))

    style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=FakeScout())

    clock["now"] = 100 + style_scout.SUBJECT_GRACE_SECONDS - 1
    assert not seen["deadline"].expired()
    clock["now"] = 100 + style_scout.SUBJECT_GRACE_SECONDS
    assert seen["deadline"].expired()


def test_run_for_work_never_raises_even_when_the_database_is_down():
    class Broken:
        def get_session(self):
            raise RuntimeError("database is down")

    summary = style_scout.run_for_work(uuid4(), db_manager=Broken(), scout=FakeScout())
    assert summary.to_dict() == {"scouted": {}, "failed": {}, "remaining": 0, "outage": False}


def test_a_store_that_refuses_is_not_a_failure_of_the_request(wired, monkeypatch):
    def refuse(session, entity, entity_id, merged, evidence, **_):
        raise service.StyleStoreError("no work")

    monkeypatch.setattr(service, "store_scout", refuse)
    summary = style_scout.run_for_work(uuid4(), db_manager=CountingManager(), scout=FakeScout())
    assert summary.scouted == {} and summary.failed == {}


# --- request: enqueue, inline, off --------------------------------------------------------------------


def test_request_does_nothing_in_off_mode(monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "off")
    monkeypatch.setattr(tasks, "enqueue_style_scout", lambda *a, **k: pytest.fail("enqueued in off mode"))
    monkeypatch.setattr(style_scout, "run_for_work", lambda *a, **k: pytest.fail("scouted in off mode"))
    assert style_scout.request(uuid4(), db_manager=MagicMock()) == "off"


@pytest.mark.parametrize("mode", [None, "tags"], ids=["unset-means-tags", "tags"])
def test_request_enqueues_its_own_task_when_the_mode_writes_tags(monkeypatch, mode):
    if mode is not None:
        monkeypatch.setenv("STYLE_SCOUT_MODE", mode)
    seen = {}
    monkeypatch.setattr(
        tasks, "enqueue_style_scout", lambda work_id, user_id=None: seen.update(w=work_id, u=user_id) or True
    )
    monkeypatch.setattr(style_scout, "run_for_work", lambda *a, **k: pytest.fail("ran inline though enqueued"))
    work_id, user_id = uuid4(), uuid4()
    assert style_scout.request(work_id, db_manager=MagicMock(), user_id=user_id) == "enqueued"
    assert seen == {"w": str(work_id), "u": str(user_id)}


def test_request_runs_inline_where_cloud_tasks_is_not_configured(monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    ran = []
    monkeypatch.setattr(style_scout, "run_for_work", lambda work_id, db_manager: ran.append(work_id))
    work_id = uuid4()
    assert style_scout.request(work_id, db_manager=MagicMock()) == "inline"
    assert ran == [work_id]


def test_request_swallows_an_enqueue_failure(monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")

    def boom(*a, **k):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(tasks, "enqueue_style_scout", boom)
    assert style_scout.request(uuid4(), db_manager=MagicMock()) == "failed"


def test_enqueue_style_scout_builds_its_own_task(monkeypatch):
    monkeypatch.setenv("CLOUD_TASKS_QUEUE", "projects/p/locations/l/queues/q")
    monkeypatch.setenv("ENRICH_TARGET_BASE_URL", "https://api.example.test/")
    monkeypatch.setenv("ENRICH_INVOKER_SA", "invoker@example.test")
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://api.example.test")
    fake = MagicMock()
    monkeypatch.setattr(tasks, "_client", lambda: fake)
    work_id, user_id = str(uuid4()), str(uuid4())

    assert tasks.enqueue_style_scout(work_id, user_id=user_id, round_number=2) is True

    kwargs = fake.create_task.call_args.kwargs
    assert kwargs["parent"] == "projects/p/locations/l/queues/q"
    request = kwargs["task"]["http_request"]
    assert request["url"] == f"https://api.example.test/internal/style-scout/{work_id}?round=2&user_id={user_id}"
    assert request["http_method"] == "POST"
    assert request["oidc_token"] == {
        "service_account_email": "invoker@example.test",
        "audience": "https://api.example.test",
    }
    assert "schedule_time" not in kwargs["task"]


def test_enqueue_style_scout_is_a_no_op_without_cloud_tasks():
    assert tasks.enqueue_style_scout(str(uuid4())) is False


# --- the deep pass in each mode -----------------------------------------------------------------------


def _deep_pass(monkeypatch, mode: str | None, row=None):
    """Run enrich_deep with fake sessions and scout results but the real deep scout manager;
    returns (result, the scout types of each manager the pass ran, requests, work id)."""
    if mode is not None:
        monkeypatch.setenv("STYLE_SCOUT_MODE", mode)
    # The LLM scouts need a key at construction; none of them is called.
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    work_id = uuid4()
    work = MagicMock()
    work.id = work_id
    work.title = "An Invented Book"
    contributor = MagicMock(role="Author")
    contributor.author.name = "Ann Author"
    work.contributors = [contributor]
    work.editions = []
    state = {"open": 0}

    class FakeSession:
        def __enter__(self):
            state["open"] += 1
            session = MagicMock()
            session.get.return_value = work
            return session

        def __exit__(self, *exc):
            state["open"] -= 1
            return False

    manager = MagicMock()
    manager.get_session = lambda: FakeSession()
    monkeypatch.setattr(two_phase, "db_manager", manager)
    scouts_run = []

    def fake_run_scouts(manager, **kwargs):
        scouts_run.append([type(scout) for scout, _priority in manager.scouts])
        return row

    monkeypatch.setattr(two_phase, "_run_scouts", fake_run_scouts)
    monkeypatch.setattr(two_phase, "_warm_embeddings", lambda row: None)
    monkeypatch.setattr(two_phase, "_persist_row", lambda session, row: work)
    requests = []

    def fake_request(target, *, db_manager, user_id=None):
        requests.append((target, state["open"]))
        return "enqueued"

    monkeypatch.setattr(style_scout, "request", fake_request)
    return two_phase.enrich_deep(work_id), scouts_run, requests, work_id


# The deep tier after GH #72: no legacy free-text style scout in any mode.
DEEP_SCOUTS = [AudiobookScout, DirectKnowledgeScout, LLMTropeScout]


@pytest.mark.parametrize(
    ("mode", "requested"),
    [
        pytest.param(None, True, id="unset-means-tags"),
        pytest.param("tags", True, id="tags"),
        pytest.param("off", False, id="off"),
    ],
)
def test_the_deep_pass_runs_no_legacy_style_scout_and_requests_tags_only_in_tags_mode(monkeypatch, mode, requested):
    result, scouts_run, requests, work_id = _deep_pass(monkeypatch, mode, row={"Title": "An Invented Book"})
    assert result == "done"
    assert scouts_run == [DEEP_SCOUTS]
    # Requested once, with every session of the pass closed.
    assert requests == ([(work_id, 0)] if requested else [])


def test_an_empty_pass_requests_nothing_because_it_may_be_redelivered(monkeypatch):
    """An empty pass on a work with no real trope is answered 503 and redelivered up to
    eight times; requesting the style scout from each delivery would queue overlapping
    paid scouts of the same work. The re-scout tool finds the work as never scouted."""
    result, _scouts_run, requests, _work_id = _deep_pass(monkeypatch, "tags", row=None)
    assert result == "empty"
    assert requests == []


def test_a_failing_style_request_does_not_change_the_result_of_the_pass(monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    result, _scouts_run, _requests, _work_id = _deep_pass(monkeypatch, "tags", row={"Title": "An Invented Book"})

    def boom(target, *, db_manager, user_id=None):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(style_scout, "request", boom)
    two_phase._request_style_scout(uuid4())  # does not raise
    assert result == "done"


@pytest.mark.parametrize("mode", ["legacy", "both", "nonsense"])
def test_a_retired_or_unknown_mode_does_not_fail_a_committed_pass(monkeypatch, mode):
    """The API refuses these modes at startup; a pass that runs anyway has already
    committed, so it reports its own result and requests no style scout."""
    result, scouts_run, requests, _work_id = _deep_pass(monkeypatch, mode, row={"Title": "An Invented Book"})
    assert result == "done"
    assert scouts_run == [DEEP_SCOUTS]
    assert requests == []


@pytest.mark.parametrize(
    "factory",
    [
        definitions.create_scout_manager,
        definitions.create_fast_scout_manager,
        definitions.create_deep_scout_manager,
        definitions.create_completion_scout_manager,
    ],
)
def test_no_scout_manager_carries_a_legacy_style_scout(monkeypatch, factory):
    monkeypatch.setenv("GOOGLE_SEARCH_API_KEY", "dummy-key-for-construction")
    names = {type(scout).__name__ for scout, _priority in factory().scouts}
    assert "StyleScout" not in names


# --- the task endpoint ----------------------------------------------------------------------------------


@pytest.fixture
def endpoint(monkeypatch):
    monkeypatch.setattr(internal_mod, "_require_queue_caller", lambda authorization: None)
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (True, ""))
    monkeypatch.setenv("STYLE_SCOUT_MODE", "tags")
    state = {"runs": [], "enqueued": [], "summary": style_scout.StyleScoutSummary()}

    def fake_run(work_id, *, db_manager):
        state["runs"].append(work_id)
        return state["summary"]

    def fake_enqueue(work_id, user_id=None, round_number=1, schedule_time=None):
        state["enqueued"].append({"work_id": work_id, "round": round_number, "scheduled": schedule_time is not None})
        return True

    monkeypatch.setattr(style_scout, "run_for_work", fake_run)
    monkeypatch.setattr(tasks, "enqueue_style_scout", fake_enqueue)
    return state


def _post(work_id, **params):
    headers = {"Authorization": "Bearer x"}
    retry = params.pop("retry", None)
    if retry is not None:
        headers["X-CloudTasks-TaskRetryCount"] = str(retry)
    return client.post(f"/internal/style-scout/{work_id}", headers=headers, params=params)


def test_the_endpoint_requires_the_queue_caller():
    assert client.post(f"/internal/style-scout/{uuid4()}").status_code == 401


def test_the_endpoint_runs_the_scout_and_answers_200(endpoint):
    work_id = uuid4()
    endpoint["summary"] = style_scout.StyleScoutSummary(scouted={f"work:{work_id}": "tagged"})
    response = _post(work_id)
    assert response.status_code == 200
    assert response.json() == {
        "work_id": str(work_id),
        "round": 1,
        "status": "done",
        "requeued": False,
        "scouted": {f"work:{work_id}": "tagged"},
        "failed": {},
        "remaining": 0,
        "outage": False,
    }
    assert endpoint["runs"] == [work_id]
    assert endpoint["enqueued"] == []


def test_the_endpoint_does_nothing_once_the_mode_is_switched_off(endpoint, monkeypatch):
    monkeypatch.setenv("STYLE_SCOUT_MODE", "off")
    response = _post(uuid4())
    assert (response.status_code, response.json()["status"]) == (200, "mode_off")
    assert endpoint["runs"] == []


def test_subjects_cut_off_by_the_time_budget_are_finished_by_a_new_round(endpoint):
    endpoint["summary"] = style_scout.StyleScoutSummary(remaining=2)
    work_id = uuid4()
    response = _post(work_id, round=1)
    assert response.json()["requeued"] is True
    assert endpoint["enqueued"] == [{"work_id": str(work_id), "round": 2, "scheduled": False}]


def test_rounds_are_bounded(endpoint):
    endpoint["summary"] = style_scout.StyleScoutSummary(remaining=2)
    response = _post(uuid4(), round=style_scout.MAX_ROUNDS)
    assert response.json()["requeued"] is False
    assert endpoint["enqueued"] == []


def test_an_outage_is_not_re_enqueued(endpoint):
    endpoint["summary"] = style_scout.StyleScoutSummary(remaining=3, outage=True)
    response = _post(uuid4())
    assert (response.status_code, response.json()["requeued"]) == (200, False)
    assert endpoint["enqueued"] == []


@pytest.mark.parametrize(("retry", "runs"), [(0, 1), (2, 1), (3, 0), ("junk", 1)])
def test_a_request_that_keeps_crashing_gives_up_instead_of_being_paid_for_twelve_times(endpoint, retry, runs):
    response = _post(uuid4(), retry=retry)
    assert response.status_code == 200
    assert len(endpoint["runs"]) == runs
    assert response.json()["status"] == ("done" if runs else "gave_up")


def test_over_budget_defers_to_the_next_day_instead_of_scouting(endpoint, monkeypatch):
    monkeypatch.setattr(internal_mod.budgets, "enrichment_allowed", lambda user_id: (False, "governor reached"))
    work_id = uuid4()
    response = _post(work_id, round=2)
    assert (response.status_code, response.json()["status"]) == (200, "deferred")
    assert endpoint["runs"] == []
    assert endpoint["enqueued"] == [{"work_id": str(work_id), "round": 2, "scheduled": True}]
