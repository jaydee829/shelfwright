import re
from datetime import UTC, datetime

import pytest

from agentic_librarian.enrichment import tasks


class _FakeClient:
    """Records each create_task call; `failures` are raised first, one per call."""

    def __init__(self, failures=()):
        self.created = []
        self.options = []
        self._failures = list(failures)

    def create_task(self, *, parent, task, **options):
        self.created.append((parent, task))
        self.options.append(options)
        if self._failures:
            raise self._failures.pop(0)
        return object()


def _set_env(monkeypatch):
    monkeypatch.setenv("CLOUD_TASKS_QUEUE", "projects/p/locations/us-central1/queues/enrich")
    monkeypatch.setenv("ENRICH_TARGET_BASE_URL", "https://librarian.example.run.app")
    monkeypatch.setenv("ENRICH_INVOKER_SA", "queue-invoker@p.iam.gserviceaccount.com")


def test_enqueue_builds_oidc_task_targeting_the_internal_route(monkeypatch):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_enrichment("11111111-1111-4111-8111-111111111111") is True

    parent, task = fake.created[0]
    assert parent == "projects/p/locations/us-central1/queues/enrich"
    http = task["http_request"]
    assert http["url"] == "https://librarian.example.run.app/internal/enrich/11111111-1111-4111-8111-111111111111"
    assert http["oidc_token"]["service_account_email"] == "queue-invoker@p.iam.gserviceaccount.com"


def test_enqueue_skips_when_queue_not_configured(monkeypatch):
    monkeypatch.delenv("CLOUD_TASKS_QUEUE", raising=False)
    called = {"n": 0}
    monkeypatch.setattr(tasks, "_client", lambda: called.__setitem__("n", called["n"] + 1))

    assert tasks.enqueue_enrichment("abc") is False  # local dev: no queue, fast pass still succeeds
    assert called["n"] == 0  # client never constructed


def test_enqueue_edition_completion_targets_the_completion_route(monkeypatch):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_edition_completion("11111111-1111-4111-8111-111111111111", "audiobook") is True

    parent, task = fake.created[0]
    assert parent == "projects/p/locations/us-central1/queues/enrich"
    http = task["http_request"]
    assert http["url"] == (
        "https://librarian.example.run.app/internal/complete-edition/"
        "11111111-1111-4111-8111-111111111111?format=audiobook"
    )
    assert http["oidc_token"]["service_account_email"] == "queue-invoker@p.iam.gserviceaccount.com"
    # Audience must NOT include the query string (a per-task audience would break a fixed
    # receiver-side ENRICH_OIDC_AUDIENCE check).
    assert http["oidc_token"]["audience"] == (
        "https://librarian.example.run.app/internal/complete-edition/11111111-1111-4111-8111-111111111111"
    )


def test_enqueue_edition_completion_skips_when_not_configured(monkeypatch):
    monkeypatch.delenv("CLOUD_TASKS_QUEUE", raising=False)
    called = {"n": 0}
    monkeypatch.setattr(tasks, "_client", lambda: called.__setitem__("n", called["n"] + 1))

    assert tasks.enqueue_edition_completion("abc", "audiobook") is False
    assert called["n"] == 0


@pytest.mark.parametrize(
    "user_id,expected_url",
    [
        (
            "22222222-2222-4222-8222-222222222222",
            "https://librarian.example.run.app/internal/enrich/"
            "11111111-1111-4111-8111-111111111111?user_id=22222222-2222-4222-8222-222222222222",
        ),
        (None, "https://librarian.example.run.app/internal/enrich/11111111-1111-4111-8111-111111111111"),
    ],
)
def test_enqueue_enrichment_appends_user_id_query_when_given(monkeypatch, user_id, expected_url):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_enrichment("11111111-1111-4111-8111-111111111111", user_id=user_id) is True

    _parent, task = fake.created[0]
    http = task["http_request"]
    assert http["url"] == expected_url
    # Audience is the bare path url regardless of user_id — a per-user audience would never
    # match the receiver's single fixed ENRICH_OIDC_AUDIENCE.
    assert http["oidc_token"]["audience"] == (
        "https://librarian.example.run.app/internal/enrich/11111111-1111-4111-8111-111111111111"
    )


@pytest.mark.parametrize(
    "user_id,expected_url",
    [
        (
            "22222222-2222-4222-8222-222222222222",
            "https://librarian.example.run.app/internal/complete-edition/"
            "11111111-1111-4111-8111-111111111111?format=audiobook"
            "&user_id=22222222-2222-4222-8222-222222222222",
        ),
        (
            None,
            "https://librarian.example.run.app/internal/complete-edition/"
            "11111111-1111-4111-8111-111111111111?format=audiobook",
        ),
    ],
)
def test_enqueue_edition_completion_appends_user_id_query_when_given(monkeypatch, user_id, expected_url):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert (
        tasks.enqueue_edition_completion("11111111-1111-4111-8111-111111111111", "audiobook", user_id=user_id) is True
    )

    _parent, task = fake.created[0]
    http = task["http_request"]
    assert http["url"] == expected_url
    assert http["oidc_token"]["audience"] == (
        "https://librarian.example.run.app/internal/complete-edition/11111111-1111-4111-8111-111111111111"
    )


def test_enqueue_enrichment_sets_schedule_time_on_task(monkeypatch):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)
    when = datetime(2026, 8, 1, tzinfo=UTC)

    assert tasks.enqueue_enrichment("11111111-1111-4111-8111-111111111111", schedule_time=when) is True

    _parent, task = fake.created[0]
    assert task["schedule_time"] == when


def test_enqueue_edition_completion_sets_schedule_time_on_task(monkeypatch):
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)
    when = datetime(2026, 8, 1, tzinfo=UTC)

    assert (
        tasks.enqueue_edition_completion("11111111-1111-4111-8111-111111111111", "audiobook", schedule_time=when)
        is True
    )

    _parent, task = fake.created[0]
    assert task["schedule_time"] == when


# --- PR #307 review: the completion enqueue has a short deadline and one more try -----------------
#
# A fill is queued once, from inside the reader's request, and nothing queues it again. The
# pass only merges, so a second task for one edition is harmless: one more try is safe.

WORK = "11111111-1111-4111-8111-111111111111"


def _unavailable():
    from google.api_core.exceptions import ServiceUnavailable

    return ServiceUnavailable("Cloud Tasks is unavailable")


def test_enqueue_edition_completion_gives_create_task_a_short_explicit_deadline(monkeypatch):
    """The installed client's own default for create_task is 20 s, and the call runs before
    the reader's response."""
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_edition_completion(WORK, "audiobook") is True

    assert fake.options == [{"timeout": tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS}]
    assert 0 < tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS <= 5


def test_enqueue_edition_completion_tries_once_more_when_cloud_tasks_is_unavailable(monkeypatch):
    _set_env(monkeypatch)
    fake = _FakeClient(failures=[_unavailable()])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_edition_completion(WORK, "audiobook", user_id="u-1") is True

    (first, second) = fake.created
    assert first == second  # the same task to the same queue, not a rebuilt one
    assert first[1]["http_request"]["url"].endswith(f"/internal/complete-edition/{WORK}?format=audiobook&user_id=u-1")
    assert fake.options == [{"timeout": tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS}] * 2


def test_enqueue_edition_completion_gives_up_when_cloud_tasks_is_unavailable_twice(monkeypatch):
    """One more try, not a loop: the caller (edition_fill.request, the history edit) logs it."""
    from google.api_core.exceptions import ServiceUnavailable

    _set_env(monkeypatch)
    fake = _FakeClient(failures=[_unavailable(), _unavailable(), _unavailable()])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    with pytest.raises(ServiceUnavailable):
        tasks.enqueue_edition_completion(WORK, "audiobook")

    assert len(fake.created) == 2


def _other_failures():
    from google.api_core.exceptions import DeadlineExceeded, PermissionDenied

    return [DeadlineExceeded("no answer in time"), PermissionDenied("not allowed"), RuntimeError("boom")]


@pytest.mark.parametrize("failure", _other_failures(), ids=lambda failure: type(failure).__name__)
def test_enqueue_edition_completion_does_not_retry_any_other_failure(monkeypatch, failure):
    """A deadline that passed is not retried: the reader is already waiting, and the task may
    have been created."""
    _set_env(monkeypatch)
    fake = _FakeClient(failures=[failure])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    with pytest.raises(type(failure)):
        tasks.enqueue_edition_completion(WORK, "audiobook")

    assert len(fake.created) == 1


def test_the_deep_enrichment_enqueue_is_one_call_with_the_clients_own_defaults(monkeypatch):
    """The retry is the completion enqueue's only: a deep pass is paid, and two of them for
    one work are not harmless."""
    _set_env(monkeypatch)
    fake = _FakeClient(failures=[_unavailable()])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    with pytest.raises(Exception, match="unavailable"):
        tasks.enqueue_enrichment(WORK)

    assert fake.options == [{}]


# --- GH #304: the sweep schedules its fills; the app's own task is what it was ---------------------


def _completion_task(monkeypatch, **kwargs) -> dict:
    _set_env(monkeypatch)
    monkeypatch.setenv("ENRICH_OIDC_AUDIENCE", "https://librarian.example.run.app")
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)
    assert tasks.enqueue_edition_completion(WORK, "audiobook", **kwargs) is True
    ((parent, task),) = fake.created
    assert parent == "projects/p/locations/us-central1/queues/enrich"
    assert fake.options == [{"timeout": tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS}]
    return task


APP_TASK = {
    "http_request": {
        "http_method": "POST",
        "url": f"https://librarian.example.run.app/internal/complete-edition/{WORK}?format=audiobook",
        "oidc_token": {
            "service_account_email": "queue-invoker@p.iam.gserviceaccount.com",
            "audience": "https://librarian.example.run.app",
        },
    }
}


@pytest.mark.parametrize("kwargs", [{}, {"schedule_time": None}], ids=["not_named", "none"])
def test_with_no_schedule_asked_for_the_completion_task_is_exactly_the_apps_own(monkeypatch, kwargs):
    """Whole-task equality: no `schedule_time` key at all, not one that is None."""
    assert _completion_task(monkeypatch, **kwargs) == APP_TASK


def test_a_scheduled_completion_task_is_the_apps_own_task_and_a_time_that_cloud_tasks_accepts(monkeypatch):
    from google.cloud import tasks_v2

    when = datetime(2026, 12, 25, 2, 9, 30, tzinfo=UTC)

    task = _completion_task(monkeypatch, schedule_time=when)

    assert task == {**APP_TASK, "schedule_time": when}
    # The installed client library takes the dict as it is (no request is sent).
    message = tasks_v2.Task(task)
    assert message.schedule_time == when
    assert message.http_request.url == APP_TASK["http_request"]["url"]
    assert "schedule_time" not in tasks_v2.Task(APP_TASK)


# --- the order question of a new series (GH #300, enrichment/new_series_order.py) ---------------------

SERIES_ID = "22222222-2222-4222-8222-222222222222"


DUE = datetime(2026, 12, 29, 0, 5, tzinfo=UTC)


def test_enqueue_series_order_targets_its_route_once_with_a_short_deadline(monkeypatch):
    """It runs inside a reader's request (a book added in chat), so it gets the completion
    enqueue's short deadline, and no second try: a lost question is asked for by a later book
    of the series or by the order tool."""
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_series_order(SERIES_ID, DUE) is True
    assert tasks.enqueue_series_order(SERIES_ID, DUE, user_id="reader-1") is True

    path = f"https://librarian.example.run.app/internal/series-order/{SERIES_ID}"
    (first_queue, first), (_queue, second) = fake.created
    assert first_queue == "projects/p/locations/us-central1/queues/enrich"
    assert first == {
        "name": f"projects/p/locations/us-central1/queues/enrich/tasks/{SERIES_ID}-order-20261229",
        "schedule_time": DUE,
        "http_request": {
            "http_method": "POST",
            "url": path,
            "oidc_token": {
                "service_account_email": "queue-invoker@p.iam.gserviceaccount.com",
                "audience": path,
            },
        },
    }
    assert second["http_request"]["url"] == f"{path}?user_id=reader-1"
    assert second["http_request"]["oidc_token"]["audience"] == path  # never the query string
    assert second["name"] == first["name"], "one task a series, whoever's book it is"
    assert fake.options == [{"timeout": tasks.COMPLETION_ENQUEUE_TIMEOUT_SECONDS}] * 2


def test_a_series_that_has_a_task_for_the_day_needs_no_second_one(monkeypatch):
    from google.api_core.exceptions import AlreadyExists

    _set_env(monkeypatch)
    fake = _FakeClient([AlreadyExists("the task's name is in use")])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    assert tasks.enqueue_series_order(SERIES_ID, DUE) is True
    assert len(fake.created) == 1


def test_a_question_put_off_to_the_next_day_does_not_collide_with_the_task_that_puts_it_off(monkeypatch):
    """Cloud Tasks refuses a name while its task runs and for up to 24 hours after. Named by the
    series alone, a deferral would be refused by its own task, read as "already queued", and
    lost."""
    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    tasks.enqueue_series_order(SERIES_ID, datetime(2026, 12, 28, 23, 59, tzinfo=UTC))
    tasks.enqueue_series_order(SERIES_ID, DUE)

    (_q, today), (_q, tomorrow) = fake.created
    assert today["name"] != tomorrow["name"]


def test_the_named_task_is_one_cloud_tasks_accepts(monkeypatch):
    from google.cloud import tasks_v2

    _set_env(monkeypatch)
    fake = _FakeClient()
    monkeypatch.setattr(tasks, "_client", lambda: fake)
    tasks.enqueue_series_order(SERIES_ID, DUE)

    built = tasks_v2.CreateTaskRequest(parent=fake.created[0][0], task=fake.created[0][1]).task

    # Letters, digits, hyphens and underscores, at most 500 (the client's own documentation).
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,500}", built.name.rsplit("/tasks/", 1)[1])
    assert built.schedule_time == DUE


def test_enqueue_series_order_raises_what_the_queue_raised_after_one_try(monkeypatch):
    from google.api_core.exceptions import ServiceUnavailable

    _set_env(monkeypatch)
    fake = _FakeClient([ServiceUnavailable("down")])
    monkeypatch.setattr(tasks, "_client", lambda: fake)

    with pytest.raises(ServiceUnavailable):
        tasks.enqueue_series_order(SERIES_ID, DUE)
    assert len(fake.created) == 1


@pytest.mark.parametrize("missing", ["CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA"])
def test_with_any_part_of_the_queue_unset_nothing_is_queued(monkeypatch, missing):
    _set_env(monkeypatch)
    assert tasks.enrichment_queue_configured() is True
    monkeypatch.delenv(missing)
    monkeypatch.setattr(tasks, "_client", lambda: pytest.fail("a client was built with no queue configured"))

    assert tasks.enrichment_queue_configured() is False
    assert tasks.enqueue_series_order(SERIES_ID, DUE) is False
