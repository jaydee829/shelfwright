#!/usr/bin/env bash
# Lift 2 Stage 4: provision the Cloud Tasks queue + the OIDC invoker SA, and grant the
# runtime SA the rights to enqueue tasks that call the internal enrich route as the invoker.
# IDEMPOTENT + retry-safe (unlike the Lift 0 one-shot scripts): a brand-new SA propagates
# asynchronously, so resource-level bindings can transiently 400 "does not exist" — re-running
# must be safe. Source-relative so it runs from anywhere.
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

# Retry a command to ride out IAM / new-SA propagation (a describe-poll isn't enough — the
# resource-level run.invoker binding lags longer than the SA becoming describable).
_retry() {
  local n=0
  until "$@"; do
    n=$((n + 1))
    if [ "$n" -ge 12 ]; then echo "giving up after $n attempts: $*" >&2; return 1; fi
    echo "retry $n/12 (waiting on propagation): $*"
    sleep 5
  done
}

# 0) Enable the Cloud Tasks API — Stage 4 is the first lift to use it, so Lift 0's
#    01-project.sh enable-list predates it. (Idempotent; ~30s to propagate.)
gcloud services enable cloudtasks.googleapis.com

# 1) The queue the fast /books pass enqueues onto. Rates are pinned to the ADR-051 OOM
#    remediation (deep scouts ≈ ½GiB each; 4 concurrent fits the 2Gi service): defaults
#    (1000 concurrent / 500 per sec) caused the 2026-06-23 OOM storm. The update branch
#    converges a pre-existing queue (created with defaults or hand-tuned) to the same state.
#    --max-attempts=12 (final-review Important, defense in depth): the default is 100 attempts
#    with backoff maxing out around an hour between tries — an unbounded 503 loop on a
#    genuinely poison book would cost ~100 PAID deep-LLM passes before anyone notices. The
#    internal enrich endpoint (api/internal.py) already gives up loudly at 8 retries via the
#    X-CloudTasks-TaskRetryCount header and returns 200, so Cloud Tasks normally never even
#    reaches attempt 12 — this queue-level cap is a backstop in case that in-app logic is ever
#    bypassed or misconfigured, not the primary mechanism.
#    --min-backoff=10s (GH #304): Cloud Tasks' default is 0.1 s, doubling, so six failed
#    deliveries pass in about three seconds, inside one database restart. The edition fill's
#    endpoint gives a task up after five redeliveries (api/internal.py); with 10 s those take
#    about five minutes. It applies to every task on this queue (deep enrichment and the
#    style scout too): their redeliveries also wait at least 10 s.
ENRICH_QUEUE_FLAGS=(--max-concurrent-dispatches=4 --max-dispatches-per-second=5 --max-attempts=12 --min-backoff=10s)
if gcloud tasks queues describe "${TASKS_QUEUE_NAME}" --location="${REGION}" >/dev/null 2>&1; then
  gcloud tasks queues update "${TASKS_QUEUE_NAME}" --location="${REGION}" "${ENRICH_QUEUE_FLAGS[@]}"
else
  gcloud tasks queues create "${TASKS_QUEUE_NAME}" --location="${REGION}" "${ENRICH_QUEUE_FLAGS[@]}"
fi

# 1b) The queue the bulk-import per-row worker enqueues onto — SEPARATE from the enrich queue
#     so a large import burst can't starve interactive deep-enrich (Spec 2026-06-18 D7). The
#     conservative dispatch rate is the quota-safety lever: it caps the parallel shallow-scout
#     burst under the Books/Hardcover + Gemini limits (raise it once comfortable on paid tier).
#     Reuses the SAME invoker SA + runtime-SA enqueuer/impersonation grants created below
#     (project-level enqueuer + the invoker's run.invoker are queue-independent), so it needs
#     no extra IAM. Idempotent: create only if absent.
IMPORT_TASKS_QUEUE_NAME="librarian-import"
IMPORT_TASKS_QUEUE_PATH="projects/${PROJECT_ID}/locations/${REGION}/queues/${IMPORT_TASKS_QUEUE_NAME}"
gcloud tasks queues describe "${IMPORT_TASKS_QUEUE_NAME}" --location="${REGION}" >/dev/null 2>&1 \
  || gcloud tasks queues create "${IMPORT_TASKS_QUEUE_NAME}" --location="${REGION}" \
       --max-dispatches-per-second=2 --max-concurrent-dispatches=5

# 2) The service account whose OIDC token authorizes calls to the internal enrich route.
gcloud iam service-accounts describe "${ENRICH_INVOKER_SA}" >/dev/null 2>&1 \
  || gcloud iam service-accounts create "${ENRICH_INVOKER_SA_NAME}" \
       --display-name="Cloud Tasks → internal enrich invoker"

# 3) That invoker SA may invoke the Cloud Run service (the now-open IAM gate still gates the
#    internal route via this OIDC identity, verified in-app). Retried: the binding can 400
#    "does not exist" while a freshly-created SA propagates. add-iam-policy-binding is idempotent.
_retry gcloud run services add-iam-policy-binding "${SERVICE}" \
  --region="${REGION}" \
  --member="serviceAccount:${ENRICH_INVOKER_SA}" \
  --role="roles/run.invoker"

# 4) The runtime SA (which runs /books) may enqueue tasks…
gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/cloudtasks.enqueuer"

# 5) …and may mint OIDC tokens AS the invoker SA when creating those tasks (also retried).
_retry gcloud iam service-accounts add-iam-policy-binding "${ENRICH_INVOKER_SA}" \
  --member="serviceAccount:${RUNTIME_SA}" \
  --role="roles/iam.serviceAccountUser"

# Look up the live service URL (the service already exists from Lift 0/1).
RUN_BASE_URL="$(gcloud run services describe "${SERVICE}" --region="${REGION}" --format='value(status.url)' 2>/dev/null || true)"

echo "Cloud Tasks provisioned."
echo "  Set these GitHub repo Variables for deploy.yml:"
echo "    GCP_CLOUD_TASKS_QUEUE  = ${TASKS_QUEUE_PATH}"
echo "    GCP_IMPORT_TASKS_QUEUE = ${IMPORT_TASKS_QUEUE_PATH}"
echo "    GCP_ENRICH_INVOKER_SA  = ${ENRICH_INVOKER_SA}"
echo "    GCP_RUN_BASE_URL      = ${RUN_BASE_URL:-<gcloud run services describe ${SERVICE} --region=${REGION} --format='value(status.url)'>}"
