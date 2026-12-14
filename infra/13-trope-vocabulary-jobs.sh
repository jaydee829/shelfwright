#!/usr/bin/env bash
# Tropes as Cloud Run jobs (GH #204, ADR-088): the trope discriminator decides proposed tropes
# daily, and the weekly trope digest emails the owner what it decided.
#
# Creates:
#   - two Cloud Run jobs on the image the service runs now: trope-vocab-discriminator (a daily
#     cap of grounded calls) and trope-vocab-digest;
#   - two Cloud Scheduler triggers, both PAUSED: daily 03:30 and Mondays 08:15,
#     America/Los_Angeles (after the style jobs' 03:00 and 08:00);
#   - one grant per job: infra/12's scheduler service account may run (and cancel) it.
#
# Creates NO service account and no other grant. The jobs run as infra/12's accounts, which
# hold exactly what they need: style-vocab-job (Cloud SQL client; the database URL, search key
# and Gemini key secrets) for the discriminator, style-digest-job (Cloud SQL client; the database URL and
# SMTP password secrets) for the digest. infra/12 also let the deployer act as both, so
# deploy.yml moves these jobs to each new image too. Run infra/12 first; this script refuses
# when its accounts do not exist.
#
# The digest's mail settings (recipient, sender, SMTP host, port, login, app URL) are READ FROM
# THE LIVE SERVICE at run time, never written in this file; the script refuses if the service
# has none (mail not enabled) or does not mount the SMTP secret.
#
# One-shot like 00-12 (fails loud on ALREADY_EXISTS). Run it when no deploy is in flight.
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

# The discriminator's cap per run: 3 grounded calls at most per proposal (two retries when the
# search does not fire), so 50 calls try at least 16 proposals; the structural screens cost
# nothing. Grounding on Gemini 3+ is billed per search query, 5,000 a month free across the
# account, shared with the style discriminator (50), the style re-scout and enrichment
# (ADR-088, ADR-089, runbook).
DISCRIMINATOR_GROUNDED_CALLS="${TROPE_DISCRIMINATOR_GROUNDED_CALLS:-50}"
DISCRIMINATOR_TASK_TIMEOUT="7200s"
DIGEST_TASK_TIMEOUT="600s"

SCHEDULE_TIME_ZONE="America/Los_Angeles"
DISCRIMINATOR_SCHEDULE="30 3 * * *"   # daily 03:30, after the style discriminator's 03:00
DIGEST_SCHEDULE="15 8 * * 1"          # Mondays 08:15, after the style digest's 08:00

MODULE="agentic_librarian.etl.trope_vocabulary"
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
if [ "${now_pt:1}" -ge 315 ] && [ "${now_pt:1}" -le 330 ]; then
  echo "Refusing: within 15 minutes of the daily 03:30 Pacific trigger. Run again after 03:31." >&2; exit 1
fi
if [ "${now_pt:0:1}" = "1" ] && [ "${now_pt:1}" -ge 800 ] && [ "${now_pt:1}" -le 815 ]; then
  echo "Refusing: within 15 minutes of the weekly Monday 08:15 Pacific trigger. Run again after 08:16." >&2; exit 1
fi

for sa in "${STYLE_VOCAB_JOB_SA}" "${STYLE_DIGEST_JOB_SA}" "${STYLE_VOCAB_SCHEDULER_SA}"; do
  if ! gcloud iam service-accounts describe "${sa}" >/dev/null 2>&1; then
    echo "Refusing: ${sa} does not exist. Run infra/12-style-vocabulary-jobs.sh first." >&2; exit 1
  fi
done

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

# 1) The jobs. --max-retries 0: a retried discriminator would spend a second cap, a retried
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
_retry gcloud run jobs create "${TROPE_DISCRIMINATOR_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --service-account="${STYLE_VOCAB_JOB_SA}" \
  --set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GOOGLE_SEARCH_API_KEY=${SECRET_GOOGLE_SEARCH}:latest,GEMINI_API_KEY=${SECRET_GEMINI}:latest" \
  --task-timeout="${DISCRIMINATOR_TASK_TIMEOUT}" \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},AGENT_BACKEND=adk,PYTHONUNBUFFERED=1" \
  --args="${DISCRIMINATOR_ARGS}"
_retry gcloud run jobs create "${TROPE_DIGEST_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --service-account="${STYLE_DIGEST_JOB_SA}" \
  --set-secrets="DATABASE_URL=${SECRET_NAME}:latest,SMTP_PASSWORD=${SECRET_SMTP_PASSWORD}:latest" \
  --task-timeout="${DIGEST_TASK_TIMEOUT}" \
  --set-env-vars="^;^GOOGLE_CLOUD_PROJECT=${PROJECT_ID};PYTHONUNBUFFERED=1${MAIL_ENV}" \
  --args="${DIGEST_ARGS}"

# 2) The scheduler SA may run (and cancel) these two jobs: roles/run.jobsExecutor, per job.
for job in "${TROPE_DISCRIMINATOR_JOB}" "${TROPE_DIGEST_JOB}"; do
  _retry gcloud run jobs add-iam-policy-binding "${job}" --region="${REGION}" \
    --member="serviceAccount:${STYLE_VOCAB_SCHEDULER_SA}" --role="roles/run.jobsExecutor"
done

# 3) The triggers, PAUSED. --max-retry-attempts=0: a lost answer must not start a second run.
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
create_trigger "${TROPE_DISCRIMINATOR_SCHEDULE_NAME}" "${DISCRIMINATOR_SCHEDULE}" "${TROPE_DISCRIMINATOR_JOB}"
create_trigger "${TROPE_DIGEST_SCHEDULE_NAME}" "${DIGEST_SCHEDULE}" "${TROPE_DIGEST_JOB}"
gcloud scheduler jobs list --location="${REGION}" --format='table(name.basename(),schedule,timeZone,state)'

cat <<EOF

Trope jobs created. Both triggers are PAUSED; nothing runs until you resume one.
None of the commands below were run. Each needs the owner's approval.

# What the discriminator would screen and try (no model call):
gcloud run jobs execute ${TROPE_DISCRIMINATOR_JOB} --region=${REGION} --wait --args=-u,-m,${MODULE},run,--dry-run
# A read-only trial on 20 existing tropes (paid: up to 60 grounded calls; writes nothing):
gcloud run jobs execute ${TROPE_DISCRIMINATOR_JOB} --region=${REGION} --wait --args=-u,-m,${MODULE},trial,--existing,20
# The digest, printed and not sent:
gcloud run jobs execute ${TROPE_DIGEST_JOB} --region=${REGION} --wait --args=-u,-m,${MODULE},digest,--dry-run

# Run each once by hand, then turn on the schedules:
gcloud run jobs execute ${TROPE_DISCRIMINATOR_JOB} --region=${REGION}
gcloud scheduler jobs resume ${TROPE_DISCRIMINATOR_SCHEDULE_NAME} --location=${REGION}
gcloud scheduler jobs resume ${TROPE_DIGEST_SCHEDULE_NAME} --location=${REGION}
EOF
