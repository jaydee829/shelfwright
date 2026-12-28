"""Cloud Tasks enqueue for the deep-enrichment pass (Lift 2 Stage 3).

The fast /books pass enqueues a task that re-enters the service as POST
/internal/enrich/{work_id} with the queue's OIDC token. Cloud Run throttles CPU after a
response, so an in-process background thread is unreliable; a queued task runs as a fresh
request with full CPU + long timeout.

Config (wired in prod in Stage 4; absent in local dev → enqueue is a logged no-op):
  CLOUD_TASKS_QUEUE     full queue path projects/<p>/locations/<loc>/queues/<q>
  ENRICH_TARGET_BASE_URL  the Cloud Run base URL (no trailing slash)
  ENRICH_INVOKER_SA     service-account email the queue signs the OIDC token as
  ENRICH_OIDC_AUDIENCE  the OIDC audience. The enqueue side defaults it to the full task
                        URL, but the receiver (api/internal.py) hard-requires it and 403s
                        when unset — so in prod it must be set to match on both sides.

The same config env vars now also drive POST /internal/complete-edition/{work_id} (the
edition-completion pass, enqueue_edition_completion: queued after a history format change,
and since GH #304 by enrichment/edition_fill.py for an edition a Start reading or a logged
read created, and re-queued by the endpoint itself when it defers an over-budget task),
POST /internal/style-scout/{work_id} (the evidence style scout, enqueue_style_scout) and
POST /internal/series-order/{series_id} (whether a new series' order matters,
enqueue_series_order; GH #300, enrichment/new_series_order.py)."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from urllib.parse import quote

logger = logging.getLogger(__name__)


_client_cached = None
_client_lock = threading.Lock()

# The completion enqueue runs inside a reader's request, before the response, and nothing
# queues a lost fill again (GH #304). So it gets a deadline shorter than the client's own
# 20 s default for create_task (google-cloud-tasks 2.26), and one more try when Cloud Tasks
# answers UNAVAILABLE. Worst case before the caller is told: two deadlines.
COMPLETION_ENQUEUE_TIMEOUT_SECONDS = 5.0
COMPLETION_ENQUEUE_ATTEMPTS = 2


def _client():
    """Seam for tests. Cached (GH #93): CloudTasksClient opens a gRPC channel + auth —
    building one per enqueued row made a 2000-row commit open 2000 channels. Lazily
    imports google-cloud-tasks so the dependency is only needed where enqueue runs."""
    global _client_cached
    if _client_cached is None:
        with _client_lock:
            if _client_cached is None:
                from google.cloud import tasks_v2

                _client_cached = tasks_v2.CloudTasksClient()
    return _client_cached


def enqueue_enrichment(work_id: str, user_id: str | None = None, schedule_time: datetime | None = None) -> bool:
    """Enqueue the deep-enrichment task for work_id. Returns True if enqueued, False if
    Cloud Tasks is not configured (local dev) — the caller treats a False/raised result as
    non-fatal so the fast add still succeeds.

    user_id (#100) attributes the eventual /internal/enrich metering to the requesting user;
    omitted for pre-#100 callers, which run un-attributed exactly as before. schedule_time is
    added here (used starting Task 4) so tasks.py is touched once for the arc."""
    queue = os.environ.get("CLOUD_TASKS_QUEUE")
    base = os.environ.get("ENRICH_TARGET_BASE_URL")
    sa = os.environ.get("ENRICH_INVOKER_SA")
    if not (queue and base and sa):
        logger.info("enrichment enqueue skipped — Cloud Tasks not configured (work %s)", work_id)
        return False

    # Audience is bound to the bare PATH url on purpose — see enqueue_edition_completion's
    # comment: a per-call query string (user_id here, format there) must never leak into the
    # audience the receiver checks against a single fixed ENRICH_OIDC_AUDIENCE.
    audience_url = f"{base.rstrip('/')}/internal/enrich/{work_id}"
    url = audience_url
    if user_id:
        url += f"?user_id={quote(user_id)}"
    audience = os.environ.get("ENRICH_OIDC_AUDIENCE") or audience_url
    task = {
        "http_request": {
            # String, not tasks_v2.HttpMethod.POST, on purpose: proto-plus coerces it, and
            # keeping tasks_v2 out of here contains the google-cloud-tasks import to _client()
            # so enqueue_enrichment (and its unit tests) need no such dependency installed.
            "http_method": "POST",
            "url": url,
            "oidc_token": {"service_account_email": sa, "audience": audience},
        }
    }
    if schedule_time is not None:
        task["schedule_time"] = schedule_time  # proto-plus coerces datetime -> Timestamp
    _client().create_task(parent=queue, task=task)
    logger.info("enqueued deep enrichment for work %s", work_id)
    return True


def enqueue_edition_completion(
    work_id: str, fmt: str, user_id: str | None = None, schedule_time: datetime | None = None
) -> bool:
    """Enqueue the format-completion pass for (work_id, fmt) — history-format-edit spec.
    Returns True if enqueued, False if Cloud Tasks is not configured (local dev). Every
    caller treats False/raised as non-fatal, because what the reader did is already saved:
    PATCH /history, enrichment/edition_fill.py (GH #304) and the endpoint's own over-budget
    deferral.

    create_task gets COMPLETION_ENQUEUE_TIMEOUT_SECONDS, and one more try when Cloud Tasks
    answers UNAVAILABLE (PR #307 review). The retry can leave two tasks for one edition
    (the first attempt may have been accepted); the pass only merges, so the second is a
    repeat, not a conflict. No other failure is retried: a passed deadline has already cost
    the reader its full length.

    user_id (#100) attributes the eventual /internal/complete-edition metering to the
    requesting user; omitted for pre-#100 callers. schedule_time added for Task 4: the
    over-budget deferral's next-day time, and each fill's start time in an operator sweep
    (etl/edition_fill_sweep.py, GH #304). With None the task has no `schedule_time` key and
    is the one every other caller has always sent (pinned in test_enqueue_enrichment.py)."""
    queue = os.environ.get("CLOUD_TASKS_QUEUE")
    base = os.environ.get("ENRICH_TARGET_BASE_URL")
    sa = os.environ.get("ENRICH_INVOKER_SA")
    if not (queue and base and sa):
        logger.info("edition-completion enqueue skipped — Cloud Tasks not configured (work %s)", work_id)
        return False

    path_url = f"{base.rstrip('/')}/internal/complete-edition/{work_id}"
    url = f"{path_url}?format={quote(fmt)}"
    if user_id:
        url += f"&user_id={quote(user_id)}"
    # Audience deliberately excludes the query string: the receiver verifies against a
    # single fixed ENRICH_OIDC_AUDIENCE, so a per-format/per-user audience would never match.
    audience = os.environ.get("ENRICH_OIDC_AUDIENCE") or path_url
    task = {
        "http_request": {
            "http_method": "POST",
            "url": url,
            "oidc_token": {"service_account_email": sa, "audience": audience},
        }
    }
    if schedule_time is not None:
        task["schedule_time"] = schedule_time  # proto-plus coerces datetime -> Timestamp
    # Imported here for the reason tasks_v2 is imported in _client(): only where enqueue runs.
    from google.api_core.exceptions import ServiceUnavailable

    for attempt in range(1, COMPLETION_ENQUEUE_ATTEMPTS + 1):
        try:
            _client().create_task(parent=queue, task=task, timeout=COMPLETION_ENQUEUE_TIMEOUT_SECONDS)
            break
        except ServiceUnavailable:
            if attempt == COMPLETION_ENQUEUE_ATTEMPTS:
                raise
            logger.warning(
                "Cloud Tasks unavailable for edition completion of work %s format %s; trying once more", work_id, fmt
            )
    logger.info("enqueued edition completion for work %s format %s", work_id, fmt)
    return True


def enqueue_style_scout(
    work_id: str, user_id: str | None = None, round_number: int = 1, schedule_time: datetime | None = None
) -> bool:
    """Enqueue the evidence style scout for a work (GH #72; enrichment/style_scout.py).
    Returns True if enqueued, False if Cloud Tasks is not configured (local dev).

    Its own task, on the enrichment queue, so that its time and its failures are not the
    deep pass's. round_number counts the re-enqueues a request makes to finish subjects its
    time budget cut off; the receiver stops re-enqueueing at a fixed bound."""
    queue = os.environ.get("CLOUD_TASKS_QUEUE")
    base = os.environ.get("ENRICH_TARGET_BASE_URL")
    sa = os.environ.get("ENRICH_INVOKER_SA")
    if not (queue and base and sa):
        logger.info("style-scout enqueue skipped — Cloud Tasks not configured (work %s)", work_id)
        return False

    path_url = f"{base.rstrip('/')}/internal/style-scout/{work_id}"
    url = f"{path_url}?round={int(round_number)}"
    if user_id:
        url += f"&user_id={quote(user_id)}"
    # Audience excludes the query string, as for the other two tasks.
    audience = os.environ.get("ENRICH_OIDC_AUDIENCE") or path_url
    task = {
        "http_request": {
            "http_method": "POST",
            "url": url,
            "oidc_token": {"service_account_email": sa, "audience": audience},
        }
    }
    if schedule_time is not None:
        task["schedule_time"] = schedule_time
    _client().create_task(parent=queue, task=task)
    logger.info("enqueued style scout for work %s (round %s)", work_id, round_number)
    return True


def enrichment_queue_configured() -> bool:
    """Whether the enrichment queue's settings are present (they are not in local dev)."""
    return all(os.environ.get(name) for name in ("CLOUD_TASKS_QUEUE", "ENRICH_TARGET_BASE_URL", "ENRICH_INVOKER_SA"))


def enqueue_series_order(series_id: str, schedule_time: datetime, user_id: str | None = None) -> bool:
    """Queue the one-time question whether a series' order matters, to be asked at
    `schedule_time` (GH #300; enrichment/new_series_order.py). Returns True when the series has
    a task for that day, this one or an earlier one; False if Cloud Tasks is not configured
    (local dev). Whatever else the client raises, the caller handles.

    ONE TASK A SERIES A DAY. The task is named by the series and the UTC day it is due, and
    Cloud Tasks refuses a name that is in use, and keeps it for up to 24 hours after its task
    ended (its CreateTaskRequest documentation, read 2026-12-28): the twentieth book of a new
    series adds nothing. The day is in the name so that a question put off to tomorrow is not
    refused by the very task that puts it off, and so that a series left without an answer can
    be asked about again on a later day. The same page says that a named create is slower,
    without saying how much, and asks for a random prefix, which a series id is.

    create_task gets COMPLETION_ENQUEUE_TIMEOUT_SECONDS, because the fast pass calls this
    inside a reader's request, and one try: a question that is not queued is not lost
    (new_series_order, HOW A LOST QUESTION IS FOUND)."""
    if not enrichment_queue_configured():
        logger.info("series-order enqueue skipped — Cloud Tasks not configured (series %s)", series_id)
        return False

    path_url = f"{os.environ['ENRICH_TARGET_BASE_URL'].rstrip('/')}/internal/series-order/{series_id}"
    url = f"{path_url}?user_id={quote(user_id)}" if user_id else path_url
    # Audience excludes the query string, as for the other tasks.
    audience = os.environ.get("ENRICH_OIDC_AUDIENCE") or path_url
    queue = os.environ["CLOUD_TASKS_QUEUE"]
    task = {
        "name": f"{queue}/tasks/{series_id}-order-{schedule_time:%Y%m%d}",
        "schedule_time": schedule_time,
        "http_request": {
            "http_method": "POST",
            "url": url,
            "oidc_token": {"service_account_email": os.environ["ENRICH_INVOKER_SA"], "audience": audience},
        },
    }
    # Imported here for the reason tasks_v2 is imported in _client(): only where enqueue runs.
    from google.api_core.exceptions import AlreadyExists

    try:
        _client().create_task(parent=queue, task=task, timeout=COMPLETION_ENQUEUE_TIMEOUT_SECONDS)
    except AlreadyExists:
        logger.info("the order question for series %s has its task for the day", series_id)
        return True
    logger.info("enqueued the order question for series %s", series_id)
    return True
