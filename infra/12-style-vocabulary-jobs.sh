#!/usr/bin/env bash
# Style vocabulary as Cloud Run jobs (GH #72, ADR-085): the discriminator decides proposed
# style tags daily, and the weekly digest emails the owner what it decided.
#
# Creates:
#   - two job service accounts, each with only what its job reads:
#       style-vocab-job   (the discriminator): Cloud SQL client; the database URL, search key
#                         and Gemini key secrets. No bucket: it reads and writes the database only.
#       style-digest-job  (the digest): Cloud SQL client; the database URL and the SMTP password
#                         secrets. No search key: it makes no model call.
#     (infra/11's style-rescout-job also holds object admin on the reports bucket and no SMTP
#     secret, so it is not reused.)
#   - two Cloud Run jobs on the image the service runs now: style-vocab-discriminator (a daily
#     cap of grounded calls) and style-vocab-digest;
#   - a scheduler service account that may run those two jobs and nothing else, and two Cloud
#     Scheduler triggers, both PAUSED: daily 03:00 and Mondays 08:00, America/Los_Angeles.
#   - one grant to the deployer on each job SA (act as it), so deploy.yml moves both jobs to
#     each new image.
#
# The digest's mail settings (recipient, sender, SMTP host, port, login, app URL) are READ FROM
# THE LIVE SERVICE at run time (`gcloud run services describe`), never written in this file; the
# script refuses if the service has none (mail not enabled) or does not mount the SMTP secret.
#
# One-shot like 00-11 (fails loud on ALREADY_EXISTS); resource-level bindings are retried while
# a new service account propagates. Needs infra/11 to have enabled Cloud Scheduler. Run it when
# no deploy is in flight.
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

# The discriminator's cap per run: 3 grounded calls at most per proposal (two retries when the
# search does not fire), so 50 calls try at least 16 proposals. Grounding on Gemini 3+ is
# billed per search query, 5,000 a month free across the account, shared with enrichment and
# the re-scout (ADR-089; runbook §3, §9).
DISCRIMINATOR_GROUNDED_CALLS="${STYLE_DISCRIMINATOR_GROUNDED_CALLS:-50}"
# 50 grounded calls, ~25-50 proposals at well under a minute each (research ~30 s, decide
# ~10 s, two embeddings; not measured): under an hour. Two hours of margin.
DISCRIMINATOR_TASK_TIMEOUT="7200s"
DIGEST_TASK_TIMEOUT="600s"

SCHEDULE_TIME_ZONE="America/Los_Angeles"
DISCRIMINATOR_SCHEDULE="0 3 * * *"   # daily 03:00, after the re-scout's 00:30 start
DIGEST_SCHEDULE="0 8 * * 1"          # Mondays 08:00

MODULE="agentic_librarian.etl.style_vocabulary"
DISCRIMINATOR_ARGS="-u,-m,${MODULE},run,--max-grounded-calls,${DISCRIMINATOR_GROUNDED_CALLS}"
DIGEST_ARGS="-u,-m,${MODULE},digest"
# The mail settings the digest job copies from the service (access/mailer.py reads them).
MAIL_ENV_NAMES=(ACCESS_REQUEST_NOTIFY_TO ACCESS_REQUEST_MAIL_FROM SMTP_HOST SMTP_PORT SMTP_USERNAME APP_BASE_URL)

_retry() {
  local n=0
  until "$@"; do
    n=$((n + 1))
    if [ "$n" -ge 12 ]; then echo "giving up after $n attempts: $*" >&2; return 1; fi
    echo "retry $n/12 (waiting on propagation): $*"
    sleep 5
  done
}

# A trigger is created enabled and paused right after: refuse in the minutes before a fire time.
now_pt="$(TZ="${SCHEDULE_TIME_ZONE}" date +%u%H%M)"   # day of week (1 = Monday), hour, minute
if [ "${now_pt:1}" -ge 245 ] && [ "${now_pt:1}" -le 300 ]; then
  echo "Refusing: within 15 minutes of the daily 03:00 Pacific trigger. Run again after 03:01." >&2; exit 1
fi
if [ "${now_pt:0:1}" = "1" ] && [ "${now_pt:1}" -ge 745 ] && [ "${now_pt:1}" -le 800 ]; then
  echo "Refusing: within 15 minutes of the weekly Monday 08:00 Pacific trigger. Run again after 08:01." >&2; exit 1
fi

# `gcloud topic escaping`: ^;^ makes ';' the env list's delimiter, so a value may hold a comma.
command -v jq >/dev/null || { echo "Refusing: jq is needed to read the service's settings (sudo apt-get install jq)." >&2; exit 1; }
SERVICE_JSON="$(gcloud run services describe "${SERVICE}" --region="${REGION}" --format=json)"
IMAGE="$(jq -r '.spec.template.spec.containers[0].image // empty' <<<"${SERVICE_JSON}")"
: "${IMAGE:?could not read the image ${SERVICE} runs}"
CONNECTION_NAME="$(gcloud sql instances describe "${SQL_INSTANCE}" --format='value(connectionName)')"
: "${CONNECTION_NAME:?could not read the Cloud SQL connection name}"

service_env() {
  jq -r --arg name "$1" '.spec.template.spec.containers[0].env[]? | select(.name == $name) | .value // empty' \
    <<<"${SERVICE_JSON}"
}
MAIL_ENV=""
for name in "${MAIL_ENV_NAMES[@]}"; do
  value="$(service_env "${name}")"
  if [ -z "${value}" ]; then
    echo "Refusing: ${SERVICE} has no ${name}; the digest needs the service's mail settings (request-access rollout)." >&2
    exit 1
  fi
  case "${value}" in *";"*) echo "Refusing: ${name} holds a ';', the env list's delimiter here." >&2; exit 1 ;; esac
  MAIL_ENV="${MAIL_ENV};${name}=${value}"
done
smtp_secret="$(jq -r '.spec.template.spec.containers[0].env[]? | select(.name == "SMTP_PASSWORD") | .valueFrom.secretKeyRef.name // empty' <<<"${SERVICE_JSON}")"
if [ "${smtp_secret}" != "${SECRET_SMTP_PASSWORD}" ]; then
  echo "Refusing: ${SERVICE} does not mount ${SECRET_SMTP_PASSWORD} as SMTP_PASSWORD (mail is off there)." >&2
  exit 1
fi
echo "Jobs will run ${IMAGE} with Cloud SQL ${CONNECTION_NAME}; the digest uses the service's mail settings."

# 1) The three service accounts.
gcloud iam service-accounts create "${STYLE_VOCAB_JOB_SA_NAME}" --display-name="Style vocabulary discriminator job"
gcloud iam service-accounts create "${STYLE_DIGEST_JOB_SA_NAME}" --display-name="Style vocabulary digest job"
gcloud iam service-accounts create "${STYLE_VOCAB_SCHEDULER_SA_NAME}" --display-name="Style vocabulary scheduler"
for sa in "${STYLE_VOCAB_JOB_SA}" "${STYLE_DIGEST_JOB_SA}" "${STYLE_VOCAB_SCHEDULER_SA}"; do
  for i in $(seq 1 12); do
    if gcloud iam service-accounts describe "${sa}" >/dev/null 2>&1; then break; fi
    echo "Waiting for ${sa} to propagate (${i}/12)..."
    sleep 5
  done
done

# 2) Grants, each named.
#    discriminator: Cloud SQL client; secrets: database URL, search key, Gemini key.
_retry gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${STYLE_VOCAB_JOB_SA}" --role="roles/cloudsql.client" --condition=None
_retry gcloud secrets add-iam-policy-binding "${SECRET_NAME}" \
  --member="serviceAccount:${STYLE_VOCAB_JOB_SA}" --role="roles/secretmanager.secretAccessor"
_retry gcloud secrets add-iam-policy-binding "${SECRET_GOOGLE_SEARCH}" \
  --member="serviceAccount:${STYLE_VOCAB_JOB_SA}" --role="roles/secretmanager.secretAccessor"
_retry gcloud secrets add-iam-policy-binding "${SECRET_GEMINI}" \
  --member="serviceAccount:${STYLE_VOCAB_JOB_SA}" --role="roles/secretmanager.secretAccessor"
#    digest: Cloud SQL client; secrets: database URL, SMTP password.
_retry gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${STYLE_DIGEST_JOB_SA}" --role="roles/cloudsql.client" --condition=None
_retry gcloud secrets add-iam-policy-binding "${SECRET_NAME}" \
  --member="serviceAccount:${STYLE_DIGEST_JOB_SA}" --role="roles/secretmanager.secretAccessor"
_retry gcloud secrets add-iam-policy-binding "${SECRET_SMTP_PASSWORD}" \
  --member="serviceAccount:${STYLE_DIGEST_JOB_SA}" --role="roles/secretmanager.secretAccessor"
#    deployer: act as each job SA (deploy.yml updates the jobs' image; it holds roles/run.admin).
_retry gcloud iam service-accounts add-iam-policy-binding "${STYLE_VOCAB_JOB_SA}" \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/iam.serviceAccountUser"
_retry gcloud iam service-accounts add-iam-policy-binding "${STYLE_DIGEST_JOB_SA}" \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/iam.serviceAccountUser"

# 3) The jobs. --max-retries 0: a retried discriminator would spend a second cap, a retried
#    digest could send twice. One task, 1 vCPU, 1 GiB; PYTHONUNBUFFERED (and -u) so each
#    proposal's line reaches Cloud Logging as it lands.
COMMON_JOB_FLAGS=(
  --region="${REGION}"
  --image="${IMAGE}"
  --set-cloudsql-instances="${CONNECTION_NAME}"
  --tasks=1
  --parallelism=1
  --max-retries=0
  --cpu=1
  --memory=1Gi
  --command=python
)
_retry gcloud run jobs create "${STYLE_DISCRIMINATOR_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --service-account="${STYLE_VOCAB_JOB_SA}" \
  --set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GOOGLE_SEARCH_API_KEY=${SECRET_GOOGLE_SEARCH}:latest,GEMINI_API_KEY=${SECRET_GEMINI}:latest" \
  --task-timeout="${DISCRIMINATOR_TASK_TIMEOUT}" \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},AGENT_BACKEND=adk,PYTHONUNBUFFERED=1" \
  --args="${DISCRIMINATOR_ARGS}"
_retry gcloud run jobs create "${STYLE_DIGEST_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --service-account="${STYLE_DIGEST_JOB_SA}" \
  --set-secrets="DATABASE_URL=${SECRET_NAME}:latest,SMTP_PASSWORD=${SECRET_SMTP_PASSWORD}:latest" \
  --task-timeout="${DIGEST_TASK_TIMEOUT}" \
  --set-env-vars="^;^GOOGLE_CLOUD_PROJECT=${PROJECT_ID};PYTHONUNBUFFERED=1${MAIL_ENV}" \
  --args="${DIGEST_ARGS}"

# 4) The scheduler SA may run (and cancel) these two jobs: roles/run.jobsExecutor, per job.
for job in "${STYLE_DISCRIMINATOR_JOB}" "${STYLE_DIGEST_JOB}"; do
  _retry gcloud run jobs add-iam-policy-binding "${job}" --region="${REGION}" \
    --member="serviceAccount:${STYLE_VOCAB_SCHEDULER_SA}" --role="roles/run.jobsExecutor"
done

# 5) The triggers, PAUSED. --max-retry-attempts=0: a lost answer must not start a second run.
create_trigger() {
  local name="$1" schedule="$2" job="$3"
  _retry gcloud scheduler jobs create http "${name}" \
    --location="${REGION}" \
    --schedule="${schedule}" \
    --time-zone="${SCHEDULE_TIME_ZONE}" \
    --uri="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${job}:run" \
    --http-method=POST \
    --oauth-service-account-email="${STYLE_VOCAB_SCHEDULER_SA}" \
    --max-retry-attempts=0
  gcloud scheduler jobs pause "${name}" --location="${REGION}"
}
create_trigger "${STYLE_DISCRIMINATOR_SCHEDULE_NAME}" "${DISCRIMINATOR_SCHEDULE}" "${STYLE_DISCRIMINATOR_JOB}"
create_trigger "${STYLE_DIGEST_SCHEDULE_NAME}" "${DIGEST_SCHEDULE}" "${STYLE_DIGEST_JOB}"
gcloud scheduler jobs list --location="${REGION}" --format='table(name.basename(),schedule,timeZone,state)'

cat <<EOF

Style vocabulary jobs created. Both triggers are PAUSED; nothing runs until you resume one.
None of the commands below were run. Each needs the owner's approval.

# What the discriminator would try (no model call):
gcloud run jobs execute ${STYLE_DISCRIMINATOR_JOB} --region=${REGION} --wait --args=-u,-m,${MODULE},run,--dry-run
# The digest, printed and not sent:
gcloud run jobs execute ${STYLE_DIGEST_JOB} --region=${REGION} --wait --args=-u,-m,${MODULE},digest,--dry-run

# Run each once by hand, then turn on the schedules:
gcloud run jobs execute ${STYLE_DISCRIMINATOR_JOB} --region=${REGION}
gcloud scheduler jobs resume ${STYLE_DISCRIMINATOR_SCHEDULE_NAME} --location=${REGION}
gcloud scheduler jobs resume ${STYLE_DIGEST_SCHEDULE_NAME} --location=${REGION}
EOF
