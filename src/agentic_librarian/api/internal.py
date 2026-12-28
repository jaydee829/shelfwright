"""Internal deep-enrichment endpoint (Lift 2 Stage 3) — the Cloud Tasks target.

POST /internal/enrich/{work_id} runs the slow LLM scouts and updates the Work. It is NOT
Firebase-gated: it sits behind the (Stage-4) open IAM gate and is protected instead by the
OIDC token the Cloud Tasks queue attaches — only the queue's service account may call it.
Idempotent: Cloud Tasks may redeliver, and two_phase.enrich_deep is retry-safe."""

from __future__ import annotations

import contextlib
import logging
import os
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query

from agentic_librarian.core import budgets, search_log
from agentic_librarian.core.user_context import as_user
from agentic_librarian.enrichment import two_phase
from agentic_librarian.enrichment.tasks import enqueue_edition_completion, enqueue_enrichment
from agentic_librarian.etl.trope_predicate import is_fallback_trope_name

logger = logging.getLogger(__name__)
router = APIRouter()


def _verify_oidc(token: str, audience: str) -> dict:
    """Seam for tests: monkeypatch THIS to fake the queue's OIDC token. Verifies the
    Google-signed ID token's signature, expiry, issuer, and audience, returning its claims."""
    from google.auth.transport import requests as ga_requests
    from google.oauth2 import id_token

    return id_token.verify_oauth2_token(token, ga_requests.Request(), audience=audience)


def _require_queue_caller(authorization: str | None) -> None:
    """Fail-closed OIDC gate: 401 if no bearer token, 403 if it isn't a valid token from
    the configured queue service account."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Missing bearer token.")
    expected_sa = os.environ.get("ENRICH_INVOKER_SA")
    audience = os.environ.get("ENRICH_OIDC_AUDIENCE")
    if not expected_sa or not audience:
        # Misconfigured deployment — fail closed, never open. A missing audience would make
        # google-auth SKIP audience verification (defense-in-depth loss), so require it.
        logger.error("ENRICH_INVOKER_SA/ENRICH_OIDC_AUDIENCE unset; refusing internal enrichment call")
        raise HTTPException(status_code=403, detail="Internal endpoint not configured.")
    try:
        claims = _verify_oidc(token, audience)
    except Exception as e:  # noqa: BLE001 - any verification failure is a rejection
        logger.info("internal OIDC verification rejected: %s: %s", type(e).__name__, e)
        raise HTTPException(status_code=403, detail="Caller is not the enrichment queue.") from e
    if claims.get("email") != expected_sa or not claims.get("email_verified", False):
        logger.info("internal call from unexpected principal: %s", claims.get("email"))
        raise HTTPException(status_code=403, detail="Caller is not the enrichment queue.")


def _has_real_trope(work_id: UUID) -> bool:
    """True if work_id has >=1 genuine narrative trope link (shared #111 predicate over
    its linked trope names + its own genres/moods). False for zero links, or links that
    are ALL fallback (re-encoded genre/mood) or junk."""
    from agentic_librarian.db.models import Trope, Work, WorkTrope

    with two_phase.db_manager.get_session() as session:
        work = session.get(Work, work_id)
        if work is None:
            return False
        # Every status counts, deliberately (ADR-088): a deep pass whose tropes are proposed, or
        # were rejected, did produce real tropes; another paid pass would link the same rows.
        names = (
            session.query(Trope.name)
            .join(WorkTrope, WorkTrope.trope_id == Trope.id)
            .filter(WorkTrope.work_id == work_id)
        ).all()
        return any(is_fallback_trope_name(name, work.genres, work.moods) is False for (name,) in names)


def _is_web_identified(work_id: UUID) -> bool:
    """GH #201: whether the work was created from a verified web-search record
    (`works.metadata_source`), read column-explicitly.

    Against a database that has not run migration 6878bf489d84 the column does not exist, and
    no work there can carry the marker: an undefined column (SQLSTATE 42703) reads as "not
    web-identified", so an empty pass still reaches its bounded retry handling (rule 11).
    Every other database error propagates."""
    from sqlalchemy import select
    from sqlalchemy.exc import ProgrammingError

    from agentic_librarian.db.models import Work
    from agentic_librarian.enrichment.web_fallback import WEB_SEARCH

    try:
        with two_phase.db_manager.get_session() as session:
            return session.execute(select(Work.metadata_source).where(Work.id == work_id)).scalar() == WEB_SEARCH
    except ProgrammingError as error:
        if getattr(error.orig, "pgcode", None) == "42703":
            return False
        raise


# Cloud Tasks' own retry-count header (set by the queue on every redelivery, 0 on the first
# attempt) — https://cloud.google.com/tasks/docs/creating-http-target-tasks#handler. Cloud
# Tasks' default maxAttempts is 100 with backoff maxing out around an hour between attempts, so
# an unbounded empty-pass-503 loop on a genuinely poison book (bad title/author, scouts will
# NEVER find a real trope for it) would otherwise cost ~100 PAID deep-LLM passes before anyone
# notices. Giving up loudly at a bounded retry count is cheap insurance: the operator's
# --requeue-unenriched sweep (etl/enrichment_sweep.py) is the documented backstop for works that
# gave up here, so nothing is silently lost — it's just no longer an unbounded retry bill.
GIVE_UP_AFTER_RETRIES = 8


@router.post("/internal/enrich/{work_id}")
def enrich(
    work_id: UUID,
    authorization: str | None = Header(None),  # noqa: B008
    x_cloudtasks_taskretrycount: str | None = Header(None),  # noqa: B008
    user_id: UUID | None = Query(None),  # noqa: B008
):
    _require_queue_caller(authorization)
    allowed, why = budgets.enrichment_allowed(user_id)
    if not allowed:
        when = budgets.next_utc_day_start_with_jitter()
        try:
            requeued = enqueue_enrichment(
                str(work_id), user_id=str(user_id) if user_id is not None else None, schedule_time=when
            )
        except Exception:  # noqa: BLE001 - deferral is best-effort; the sweep is the backstop
            logger.exception("deferral re-enqueue failed for work %s", work_id)
            requeued = False
        if not requeued:
            logger.warning("over budget and could not defer work %s (%s) — dropping to the requeue sweep", work_id, why)
            return {"work_id": str(work_id), "status": "deferred_enqueue_failed"}
        logger.info("deferred enrichment of work %s to %s (%s)", work_id, when.isoformat(), why)
        # 200 on purpose: the ORIGINAL task is consumed; the deferred copy is a NEW task,
        # so the #97 give-up retry count does not accumulate across days.
        return {"work_id": str(work_id), "status": "deferred", "until": when.isoformat()}
    # Pre-#100 tasks carry no user_id — run un-attributed exactly as before (metering
    # skips; nothing crashes). Attributed tasks bill the requesting user.
    ctx = as_user(user_id) if user_id is not None else contextlib.nullcontext()
    with ctx:
        result = two_phase.enrich_deep(work_id)
    if result == "missing":
        # Nothing a retry would change: the work is gone, or the pass stored nothing. The 404
        # does NOT stop the queue, though: Cloud Tasks retries every response outside 200-299
        # (its HttpRequest documentation; not observed on this queue), up to the queue's
        # --max-attempts=12 (infra/08-cloud-tasks.sh). A gone work answers each redelivery
        # from one short read; a pass whose persist stored nothing runs its scouts each time.
        raise HTTPException(status_code=404, detail="work not found")
    if result == "redirected":
        # GH #141: the pass completed but persist landed its data on a different (twin) work
        # — a detected_duplicates row now records it for the works-merge tool. Non-retryable
        # success: the invoked work IS stamped, and retrying would only burn another paid
        # deep pass for data that already lives on the twin.
        return {"work_id": str(work_id), "status": "redirected"}
    if result == "empty":
        if _has_real_trope(work_id):
            # The work already has a real fingerprint from a prior pass; this empty pass
            # added nothing new but isn't a failure — don't make Cloud Tasks retry forever.
            return {"work_id": str(work_id), "status": "already_enriched"}
        if _is_web_identified(work_id):
            # GH #201: a book no catalog source has (small indie, very old) is exactly the one
            # the trope scout cannot place; retrying would buy up to GIVE_UP_AFTER_RETRIES more
            # paid deep passes for the same empty answer. Final, not retried.
            logger.info("empty deep pass on a web-identified work is final: work_id=%s", work_id)
            return {"work_id": str(work_id), "status": "empty_web_identified"}
        try:
            retry_count = int(x_cloudtasks_taskretrycount) if x_cloudtasks_taskretrycount is not None else 0
        except ValueError:
            retry_count = 0
        if retry_count >= GIVE_UP_AFTER_RETRIES:
            # Retry bound reached with still no real trope: this is the poison-task end state,
            # not a transient failure. Return 200 (not 503) so Cloud Tasks STOPS retrying —
            # the --requeue-unenriched sweep is the operator's backstop for these, not another
            # 92 paid deep passes at ~hourly backoff.
            logger.warning("empty deep pass gave up after %d retries (no real trope): work_id=%s", retry_count, work_id)
            return {"work_id": str(work_id), "status": "empty_deep_pass_gave_up"}
        # No real trope AND this pass found nothing, and we haven't hit the give-up bound yet:
        # retryable. Cloud Tasks retries with backoff; the requeue sweep is also the backstop
        # for works that exhaust retries or were never queued at all.
        raise HTTPException(status_code=503, detail={"work_id": str(work_id), "status": "empty_deep_pass"})
    return {"work_id": str(work_id), "status": "enriched"}


# A fill is redelivered when it answers outside 200-299 ('missing', a persist or database
# error, or 'source_unavailable': see EDITION_FILL_OUTAGE_REASON below) or outruns the
# request timeout. Each redelivery runs its scouts again, for an
# audiobook the model call too (not after 'source_unavailable': that run ended at Hardcover,
# before the model), and a pass that always overruns would do so on every attempt
# the queue allows. Five redeliveries are allowed (six runs); after that the task is given
# up. A reader-chosen edition that is still empty is planned the next time an operator runs
# the edition sweep (etl/edition_fill_sweep.py); nothing else queues it.
#
# Why five and not the style scout's two (review of PR #318). The live queue, as the owner's
# session read it on 2026-12-24: minBackoff 0.1 s, maxDoublings 16, maxBackoff 3600 s,
# maxAttempts 100. Redeliveries came 0.1, 0.2, 0.4, 0.8 and 1.6 s apart: a bound of
# two was spent inside one second of a database restart or a deploy, and six failed
# deliveries could pass in about three seconds. On 2026-12-25 the owner's session set the
# live queue to `--min-backoff=10s` and 12 attempts, as infra/08-cloud-tasks.sh does (GH
# #304's comment of that day; not read from the queue here): six deliveries now take about
# five minutes (10+20+40+80+160 s). A queue recreated without the script would be back at
# Cloud Tasks' 0.1 s. As far as is
# known, the retry-count header also counts deliveries that failed before reaching this
# handler (an instance that was not up); not verified here.
#
# Six quick deliveries do not race the edition's own commit: every caller queues the task
# AFTER the transaction that made the edition has committed (enrichment/edition_fill.py, the
# history edit in api/main.py, the sweep), so a 'missing' is a work or edition that is gone,
# which more attempts would not bring back.
EDITION_FILL_GIVE_UP_AFTER_RETRIES = 5

# GH #304 (the sweep of 2026-12-25). The pass answers `two_phase.SOURCE_UNAVAILABLE` when
# Hardcover, the one source it cannot do without, did not answer; it has then stored
# nothing and asked no other source and no model (two_phase.EDITION_FILL_MUST_ANSWER has
# the reasons, and the time one such run takes). This endpoint answers 503, the queue
# delivers the task again, and the completion line carries this reason.
#
# The runs, with the live queue's settings as the owner's session set them on 2026-12-25
# (minBackoff 10 s, maxAttempts 12): redeliveries come 10, 20, 40, 80 and 160 s after the
# run before at the soonest (see the last paragraph), so the six runs this endpoint allows
# span at least 310 s plus the runs themselves: about 6 s each when rate-limited (about six
# minutes in all), up to about 92 s each when Hardcover times out, about 150 s for a work
# with several Author credits (ten to fifteen minutes in all, or more).
# Hardcover's limit is counted by the minute, so a rate limit has several fresh
# minutes to clear in. The sixth run (retry count 5) is the last: if Hardcover still does
# not answer, it is answered 200 with `gave_up` and this reason, which stops the queue and
# leaves a line an operator can search for. Answering 503 there instead would bring a
# seventh delivery, given up above without knowing why. The edition is as it was; if it
# was `empty`, the next dry run of the operator sweep plans it.
#
# 503 and not another status: it is the truth, and it is what the deep pass answers for a
# run to be repeated. google-cloud-tasks 2.26 documents (HttpRequest) that the queue backs
# off harder after a 429 or 503 from its target than after other errors. NOT measured here:
# how much harder, and so by how much a deep pass or style scout waiting on the same queue
# is dispatched later while fills are answering 503. When the cause is a rate limit, a
# queue that slows down is the wanted effect.
EDITION_FILL_OUTAGE_REASON = "hardcover_unavailable"


@router.post("/internal/complete-edition/{work_id}")
def complete_edition(
    work_id: UUID,
    format: str = Query(..., max_length=50),  # noqa: B008
    authorization: str | None = Header(None),  # noqa: B008
    x_cloudtasks_taskretrycount: str | None = Header(None),  # noqa: B008
    user_id: UUID | None = Query(None),  # noqa: B008
):
    """Format-completion pass target (history-format-edit spec; since GH #304 also queued
    for an edition a Start reading or a logged read created). Same OIDC gate as
    /internal/enrich. 'empty' and 'done' → 200 (final — no retry economics here, what the
    reader did is already saved). 'source_unavailable' → 503: Hardcover did not answer,
    nothing was stored, and the queue delivers the task again; on the last run allowed it
    is 200 'gave_up' with the reason instead (EDITION_FILL_OUTAGE_REASON above).
    'missing' → 404: the work, its author or the edition is
    not there, and a retry would not change that. The 404 does NOT stop the queue: Cloud
    Tasks retries every response outside 200-299 (its HttpRequest documentation; not
    observed on this queue), until this endpoint gives the task up (below).
    Each redelivery of a 'missing' is one short read and no scout call.

    A task past EDITION_FILL_GIVE_UP_AFTER_RETRIES redeliveries (Cloud Tasks' retry-count
    header) is not run: 'gave_up' → 200, which stops the queue, and the completion line
    carries that status. The count is read before the budget, so a given-up task is never
    deferred as a new one.

    'empty' INCLUDES the case where Hardcover answered that it has no such book and every
    other scout failed: ScoutManager.enrich swallows each scout's
    exception internally and returns {} when nobody contributed (the GH #98 guard), so a
    transient outage of the other scouts resolves to 'empty' → 200, NOT to a retry. That is
    deliberate, and it loses the fill: the pass is queued for the edition again only by a
    history format edit onto it. A later read or Start reading in that format finds the
    edition and queues nothing, and the only sweep of editions is the operator's
    (etl/edition_fill_sweep.py; enrichment/edition_fill.py).
    A 500 → normal Cloud Tasks retry only fires for a failure OUTSIDE the scout manager
    (persist/DB error) propagating uncaught, never for the scouts merely finding nothing."""
    _require_queue_caller(authorization)
    try:
        retry_count = int(x_cloudtasks_taskretrycount) if x_cloudtasks_taskretrycount is not None else 0
    except ValueError:
        retry_count = 0
    if retry_count > EDITION_FILL_GIVE_UP_AFTER_RETRIES:
        # No reader in either line.
        logger.warning("edition fill gave up after %d redeliveries: work_id=%s format=%s", retry_count, work_id, format)
        search_log.log_edition_completion(work_id=work_id, fmt=format, status="gave_up")
        return {"work_id": str(work_id), "format": format, "status": "gave_up"}
    allowed, why = budgets.enrichment_allowed(user_id)
    if not allowed:
        when = budgets.next_utc_day_start_with_jitter()
        try:
            requeued = enqueue_edition_completion(
                str(work_id), format, user_id=str(user_id) if user_id is not None else None, schedule_time=when
            )
        # The "requeue sweep" the warning below names is, for this pass, the operator's
        # etl/edition_fill_sweep.py: until someone runs it, a deferral that cannot be queued
        # loses the fill (enrichment/edition_fill.py).
        except Exception:  # noqa: BLE001 - deferral is best-effort
            logger.exception("deferral re-enqueue failed for work %s format %s", work_id, format)
            requeued = False
        if not requeued:
            logger.warning(
                "over budget and could not defer completion of work %s format %s (%s) — dropping to the requeue sweep",
                work_id,
                format,
                why,
            )
            return {"work_id": str(work_id), "format": format, "status": "deferred_enqueue_failed"}
        logger.info(
            "deferred edition completion of work %s format %s to %s (%s)", work_id, format, when.isoformat(), why
        )
        return {"work_id": str(work_id), "format": format, "status": "deferred", "until": when.isoformat()}
    # Pre-#100 tasks carry no user_id — run un-attributed exactly as before.
    ctx = as_user(user_id) if user_id is not None else contextlib.nullcontext()
    with ctx:
        result = two_phase.complete_edition(work_id, format)
    # The one place a fill's result is visible afterwards (the response body is not logged):
    # the edition sweep's runbook verifies against this line. No reader in it. Written
    # directly, not with logger.info: the app configures no logging, so INFO is dropped.
    base = {"work_id": str(work_id), "format": format}
    if result == two_phase.SOURCE_UNAVAILABLE:
        last_run = retry_count >= EDITION_FILL_GIVE_UP_AFTER_RETRIES
        answer = {**base, "status": "gave_up" if last_run else result, "reason": EDITION_FILL_OUTAGE_REASON}
        search_log.log_edition_completion(
            work_id=work_id, fmt=format, status=answer["status"], reason=EDITION_FILL_OUTAGE_REASON
        )
        if not last_run:
            raise HTTPException(status_code=503, detail=answer)
        # No reader in either line.
        logger.warning(
            "edition fill gave up after %d redeliveries (%s): work_id=%s format=%s",
            retry_count,
            EDITION_FILL_OUTAGE_REASON,
            work_id,
            format,
        )
        return answer
    search_log.log_edition_completion(work_id=work_id, fmt=format, status=result)
    if result == "missing":
        raise HTTPException(status_code=404, detail="work or edition not found")
    return {**base, "status": result}


@router.post("/internal/import-row/{row_id}")
def import_row(row_id: UUID, authorization: str | None = Header(None)):  # noqa: B008
    _require_queue_caller(authorization)
    from agentic_librarian.imports import worker

    try:
        result = worker.process_import_row(row_id)
    except LookupError as e:
        # The row is gone, and a retry would not bring it back. The 404 does NOT stop the
        # queue, though: Cloud Tasks retries every response outside 200-299 (its HttpRequest
        # documentation; not observed on this queue). infra/08-cloud-tasks.sh sets no
        # --max-attempts for the import queue, so the service's own limit applies. Each
        # redelivery ends here again after one short read.
        raise HTTPException(status_code=404, detail="import row not found") from e
    return {"row_id": str(row_id), "result": result}


# A style-scout request answers 200 for every outcome it can see, so the queue only
# redelivers one that crashed or outran the request timeout. Two redeliveries are allowed
# (each skips what the last one finished); after that it gives up, and the re-scout tool
# finds whatever is still unscouted. Without the bound a subject whose calls always hang
# would be paid for on every one of the queue's twelve attempts.
STYLE_SCOUT_GIVE_UP_AFTER_RETRIES = 2


@router.post("/internal/style-scout/{work_id}")
def style_scout(
    work_id: UUID,
    authorization: str | None = Header(None),  # noqa: B008
    x_cloudtasks_taskretrycount: str | None = Header(None),  # noqa: B008
    user_id: UUID | None = Query(None),  # noqa: B008
    round_number: int = Query(1, alias="round", ge=1),  # noqa: B008
):
    """Evidence style scout for a work's unscouted subjects (GH #72; enrichment/style_scout.py).
    Same OIDC gate as /internal/enrich. Always 200 once past the gate: a failed scout is
    noted on the subject's scout record, never retried by the queue."""
    _require_queue_caller(authorization)
    from agentic_librarian.enrichment import style_scout as style_enrichment
    from agentic_librarian.enrichment.tasks import enqueue_style_scout
    from agentic_librarian.style_vocab import settings as style_settings

    base = {"work_id": str(work_id), "round": round_number}
    if not style_settings.writes_tags():
        # The mode was switched to off while this task was queued.
        return {**base, "status": "mode_off"}
    try:
        retry_count = int(x_cloudtasks_taskretrycount) if x_cloudtasks_taskretrycount is not None else 0
    except ValueError:
        retry_count = 0
    if retry_count > STYLE_SCOUT_GIVE_UP_AFTER_RETRIES:
        logger.warning("style scout gave up after %d redeliveries: work_id=%s", retry_count, work_id)
        return {**base, "status": "gave_up"}

    user = str(user_id) if user_id is not None else None
    allowed, why = budgets.enrichment_allowed(user_id)
    if not allowed:
        when = budgets.next_utc_day_start_with_jitter()
        try:
            deferred = enqueue_style_scout(str(work_id), user_id=user, round_number=round_number, schedule_time=when)
        except Exception:  # noqa: BLE001 - deferral is best-effort; the re-scout tool is the backstop
            logger.exception("style scout deferral failed for work %s", work_id)
            deferred = False
        logger.info("style scout for work %s over budget (%s); deferred=%s", work_id, why, deferred)
        return {**base, "status": "deferred" if deferred else "skipped_over_budget"}

    ctx = as_user(user_id) if user_id is not None else contextlib.nullcontext()
    with ctx:
        summary = style_enrichment.run_for_work(work_id, db_manager=two_phase.db_manager)
    requeued = False
    if summary.remaining and not summary.outage and round_number < style_enrichment.MAX_ROUNDS:
        try:
            requeued = enqueue_style_scout(str(work_id), user_id=user, round_number=round_number + 1)
        except Exception:  # noqa: BLE001 - what is left stays unscouted for the re-scout tool
            logger.exception("style scout re-enqueue failed for work %s", work_id)
    return {**base, "status": "done", "requeued": requeued, **summary.to_dict()}


# A series-order task comes back when a source or the scout failed, when it found a claim that
# may be its own dead run's, or when it crashed or outran the request. Five redeliveries, for
# the edition fill's reasons above; and at the queue's 10 s minimum backoff they span 310 s, so
# the last one comes after the lease of a claim left by the first (order.CLAIM_LEASE_SECONDS;
# pinned in test_new_series_order.py). Each run of an outage costs one Hardcover request, or
# one request and a failed model call.
SERIES_ORDER_GIVE_UP_AFTER_RETRIES = 5


@router.post("/internal/series-order/{series_id}")
def series_order(
    series_id: UUID,
    authorization: str | None = Header(None),  # noqa: B008
    x_cloudtasks_taskretrycount: str | None = Header(None),  # noqa: B008
    user_id: UUID | None = Query(None),  # noqa: B008
):
    """Whether a new series' order matters (GH #300; enrichment/new_series_order.py). Same OIDC
    gate as /internal/enrich. 200 for everything a redelivery would not change; 503 for what it
    could, until the last run allowed, which answers 200 `gave_up` with the reason. A series
    given up stays "order matters" with no answer, and the order report asks about it."""
    _require_queue_caller(authorization)
    from agentic_librarian.enrichment import new_series_order, tasks

    base = {"series_id": str(series_id)}
    try:
        retry_count = int(x_cloudtasks_taskretrycount) if x_cloudtasks_taskretrycount is not None else 0
    except ValueError:
        retry_count = 0
    if retry_count > SERIES_ORDER_GIVE_UP_AFTER_RETRIES:
        logger.warning("series order gave up after %d redeliveries: series_id=%s", retry_count, series_id)
        search_log.log_series_order(series_id=series_id, status="gave_up")
        return {**base, "status": "gave_up"}

    # Before the budget: the books of one new series each queue a task, and those with nothing
    # left to ask must not each be put off to tomorrow.
    nothing_to_ask = new_series_order.settled(series_id, db_manager=two_phase.db_manager)
    if nothing_to_ask is not None:
        return {**base, "status": nothing_to_ask}
    allowed, why = budgets.enrichment_allowed(user_id)
    if not allowed:
        when = budgets.next_utc_day_start_with_jitter()
        try:
            deferred = tasks.enqueue_series_order(
                str(series_id), user_id=str(user_id) if user_id is not None else None, schedule_time=when
            )
        except Exception:  # noqa: BLE001 - deferral is best-effort; the order report is the backstop
            logger.exception("series order deferral failed for series %s", series_id)
            deferred = False
        if not deferred:
            logger.warning("over budget and could not defer the order of series %s (%s)", series_id, why)
            return {**base, "status": "deferred_enqueue_failed"}
        return {**base, "status": "deferred", "until": when.isoformat()}

    ctx = as_user(user_id) if user_id is not None else contextlib.nullcontext()
    with ctx:
        outcome = new_series_order.decide(series_id, db_manager=two_phase.db_manager, redelivered=retry_count > 0)
    status, reason = outcome.status, outcome.reason
    last_run = retry_count >= SERIES_ORDER_GIVE_UP_AFTER_RETRIES
    if outcome.retry and last_run:
        status, reason = "gave_up", outcome.status
        logger.warning("series order gave up after %d redeliveries (%s): series_id=%s", retry_count, reason, series_id)
    search_log.log_series_order(series_id=series_id, status=status, reason=reason)
    answer = {**base, "status": status, **({"reason": reason} if reason is not None else {})}
    if outcome.retry and not last_run:
        raise HTTPException(status_code=503, detail=answer)
    return answer
