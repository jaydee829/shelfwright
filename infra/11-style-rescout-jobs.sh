#!/usr/bin/env bash
# Style re-scout as Cloud Run jobs (GH #72, ADR-081): the operator tool
# (agentic_librarian.etl.style_rescout) runs in Google Cloud instead of on the owner's PC,
# with its reports in a Cloud Storage bucket of its own.
#
# Creates:
#   - the reports bucket (uniform access, public access prevented);
#   - the job service account: Cloud SQL client, read access to exactly three secrets, object
#     admin on the reports bucket only;
#   - two Cloud Run jobs on the image the service runs now: style-rescout-apply (applies the
#     approved report at a fixed path, a daily grounded-call cap) and style-thin-sweep (the
#     runbook's §7 sweep);
#   - a scheduler service account that may run those two jobs and nothing else, and two
#     Cloud Scheduler triggers, both PAUSED. Nothing runs until the owner resumes one.
#   - one grant to the deployer: act as the job SA, so deploy.yml can move the jobs to each
#     new image (it already holds roles/run.admin, which covers updating jobs).
# Prints, but does not run, the commands to upload a report, approve it and run a job once.
#
# One-shot like 00-07 (fails loud on ALREADY_EXISTS), except that resource-level bindings
# are retried while a new service account propagates (as 08 does). Run it when no deploy is
# in flight: a deploy that lists the jobs before they exist skips them, and they stay on this
# script's image until the next deploy (or `gcloud run jobs update <job> --image=...`).
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

# The apply job's daily grounded-call cap. It was sized for 2.5 Flash's 1,500 free grounded
# prompts a day; on Gemini 3+ grounding is billed per search query, 5,000 a month free across
# the account, shared with production enrichment (ADR-089; runbook §3/§6).
DAILY_GROUNDED_CALLS="${STYLE_DAILY_GROUNDED_CALLS:-1200}"
# Worst case per entity is 8 calls of which 3 grounded (pipeline.WORST_CASE_*): 8 calls per
# grounded call keeps the grounded cap, not the call cap, the one that binds.
DAILY_MAX_CALLS=$((DAILY_GROUNDED_CALLS * 8))

# Task timeout for the apply job: 20 hours. At the tool's defaults (concurrency 2, one subject
# started per second at most) the floor is ~1,300 s for ~1,300 grounded calls; the real bound
# is model latency. Assuming 60 s per entity (research call plus up to five ungrounded calls;
# not measured), ~1,200 entities / 2 at a time x 60 s = 36,000 s = 10 h, plus up to ~35 min
# re-checking the report's already-done entities (one per second) and outage pauses. 20 h
# leaves ~2x margin and still ends by 20:30 Pacific for a 00:30 start, so one run never spends
# into the next quota day. A run cut off by the timeout loses only its in-flight entities'
# calls; the next run of the same report continues.
APPLY_TASK_TIMEOUT="72000s"
# The sweep: at most 200 entities and 300 grounded calls (runbook §7), ~1.7 h at 60 s each.
SWEEP_TASK_TIMEOUT="14400s"

# Pacific time: the 2.5 Flash daily allowance it was sized for reset at midnight Pacific.
SCHEDULE_TIME_ZONE="America/Los_Angeles"
APPLY_SCHEDULE="30 0 * * *"   # daily 00:30, after the reset
SWEEP_SCHEDULE="30 1 * * 1"   # Mondays 01:30; resumed only after the catalog batches finish

MODULE="agentic_librarian.etl.style_rescout"
SWEEP_REPORT="${STYLE_REPORTS_BUCKET}/style-rescout/sweep/sweep-{stamp}.json"
# The job's fixed arguments (Cloud Run passes them to `python`). --require-report-sha256: the
# apply refuses unless STYLE_RESCOUT_EXPECT_REPORT_SHA256 holds the approved report's SHA-256,
# so a wiped or never-set pin cannot apply whatever sits at the fixed path.
APPLY_ARGS="-u,-m,${MODULE},--apply,--report,${STYLE_APPROVED_REPORT},--require-report-sha256,--max-calls,${DAILY_MAX_CALLS},--max-grounded-calls,${DAILY_GROUNDED_CALLS},--concurrency,2"
SWEEP_ARGS="-u,-m,${MODULE},--sweep,--limit,200,--report,${SWEEP_REPORT},--max-calls,1600,--max-grounded-calls,300,--concurrency,2"
# A placeholder that is not a SHA-256: the apply job refuses until the owner approves a report.
UNAPPROVED_PIN="unapproved"

_retry() {
  local n=0
  until "$@"; do
    n=$((n + 1))
    if [ "$n" -ge 12 ]; then echo "giving up after $n attempts: $*" >&2; return 1; fi
    echo "retry $n/12 (waiting on propagation): $*"
    sleep 5
  done
}

# A trigger is created enabled and paused right after. Refuse to run in the few minutes
# before a fire time, so neither can fire in between.
now_pt="$(TZ="${SCHEDULE_TIME_ZONE}" date +%u%H%M)"   # day of week (1 = Monday), hour, minute
case "${now_pt:1}" in
  0015|0016|0017|0018|0019|0020|0021|0022|0023|0024|0025|0026|0027|0028|0029|0030)
    echo "Refusing: within 15 minutes of the daily 00:30 Pacific trigger. Run again after 00:31." >&2; exit 1 ;;
esac
if [ "${now_pt:0:1}" = "1" ] && [ "${now_pt:1}" -ge 115 ] && [ "${now_pt:1}" -le 130 ]; then
  echo "Refusing: within 15 minutes of the weekly Monday 01:30 Pacific trigger. Run again after 01:31." >&2; exit 1
fi

# 0) Cloud Scheduler is not enabled in this project yet; enabling takes a while to propagate,
#    so the trigger creation below is retried. (Run, Cloud SQL Admin, Secret Manager and
#    Cloud Storage are already on: the service uses them.)
gcloud services enable cloudscheduler.googleapis.com

IMAGE="$(gcloud run services describe "${SERVICE}" --region="${REGION}" \
  --format='value(spec.template.spec.containers[0].image)')"
: "${IMAGE:?could not read the image ${SERVICE} runs}"
CONNECTION_NAME="$(gcloud sql instances describe "${SQL_INSTANCE}" --format='value(connectionName)')"
: "${CONNECTION_NAME:?could not read the Cloud SQL connection name}"
echo "Jobs will run ${IMAGE} with Cloud SQL ${CONNECTION_NAME}"

# 1) The reports bucket.
gcloud storage buckets create "${STYLE_REPORTS_BUCKET}" \
  --location="${REGION}" \
  --uniform-bucket-level-access \
  --public-access-prevention

# 2) The two service accounts.
gcloud iam service-accounts create "${STYLE_JOB_SA_NAME}" --display-name="Style re-scout Cloud Run jobs"
gcloud iam service-accounts create "${STYLE_SCHEDULER_SA_NAME}" --display-name="Style re-scout scheduler"
for sa in "${STYLE_JOB_SA}" "${STYLE_SCHEDULER_SA}"; do
  for i in $(seq 1 12); do
    if gcloud iam service-accounts describe "${sa}" >/dev/null 2>&1; then break; fi
    echo "Waiting for ${sa} to propagate (${i}/12)..."
    sleep 5
  done
done

# 3) The job SA: Cloud SQL client, the database URL, the search key and the Gemini key (no
#    other secret), and the reports bucket only.
_retry gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${STYLE_JOB_SA}" --role="roles/cloudsql.client" --condition=None
for secret in "${SECRET_NAME}" "${SECRET_GOOGLE_SEARCH}" "${SECRET_GEMINI}"; do
  _retry gcloud secrets add-iam-policy-binding "${secret}" \
    --member="serviceAccount:${STYLE_JOB_SA}" --role="roles/secretmanager.secretAccessor"
done
_retry gcloud storage buckets add-iam-policy-binding "${STYLE_REPORTS_BUCKET}" \
  --member="serviceAccount:${STYLE_JOB_SA}" --role="roles/storage.objectAdmin"

# 4) The deployer may act as the job SA: updating a job's image needs it (deploy.yml).
_retry gcloud iam service-accounts add-iam-policy-binding "${STYLE_JOB_SA}" \
  --member="serviceAccount:${DEPLOYER_SA}" --role="roles/iam.serviceAccountUser"

# 5) The jobs. --max-retries 0: a retry would start the day's budget again. One task, 1 vCPU,
#    1 GiB (no model runs in the container: it waits on API calls). PYTHONUNBUFFERED (and -u)
#    so each entity's progress line reaches Cloud Logging as it lands.
COMMON_JOB_FLAGS=(
  --region="${REGION}"
  --image="${IMAGE}"
  --service-account="${STYLE_JOB_SA}"
  --set-cloudsql-instances="${CONNECTION_NAME}"
  --set-secrets="DATABASE_URL=${SECRET_NAME}:latest,GOOGLE_SEARCH_API_KEY=${SECRET_GOOGLE_SEARCH}:latest,GEMINI_API_KEY=${SECRET_GEMINI}:latest"
  --tasks=1
  --parallelism=1
  --max-retries=0
  --cpu=1
  --memory=1Gi
  --command=python
)
_retry gcloud run jobs create "${STYLE_APPLY_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --task-timeout="${APPLY_TASK_TIMEOUT}" \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},AGENT_BACKEND=adk,PYTHONUNBUFFERED=1,STYLE_RESCOUT_EXPECT_REPORT_SHA256=${UNAPPROVED_PIN}" \
  --args="${APPLY_ARGS}"
_retry gcloud run jobs create "${STYLE_SWEEP_JOB}" "${COMMON_JOB_FLAGS[@]}" \
  --task-timeout="${SWEEP_TASK_TIMEOUT}" \
  --set-env-vars="GOOGLE_CLOUD_PROJECT=${PROJECT_ID},AGENT_BACKEND=adk,PYTHONUNBUFFERED=1" \
  --args="${SWEEP_ARGS}"

# 6) The scheduler SA may run (and cancel) these two jobs: roles/run.jobsExecutor, bound on
#    each job, not the project. It cannot run them with overrides, read secrets or data.
for job in "${STYLE_APPLY_JOB}" "${STYLE_SWEEP_JOB}"; do
  _retry gcloud run jobs add-iam-policy-binding "${job}" --region="${REGION}" \
    --member="serviceAccount:${STYLE_SCHEDULER_SA}" --role="roles/run.jobsExecutor"
done

# 7) The triggers, PAUSED. The Cloud Run Admin API `jobs/<job>:run` endpoint with an OAuth
#    token (docs: run/docs/execute/jobs-on-schedule). --max-retry-attempts=0: a lost answer
#    must not start a second execution (it would refuse on the apply lock, but say so loudly).
create_trigger() {
  local name="$1" schedule="$2" job="$3"
  _retry gcloud scheduler jobs create http "${name}" \
    --location="${REGION}" \
    --schedule="${schedule}" \
    --time-zone="${SCHEDULE_TIME_ZONE}" \
    --uri="https://run.googleapis.com/v2/projects/${PROJECT_ID}/locations/${REGION}/jobs/${job}:run" \
    --http-method=POST \
    --oauth-service-account-email="${STYLE_SCHEDULER_SA}" \
    --max-retry-attempts=0
  gcloud scheduler jobs pause "${name}" --location="${REGION}"
}
create_trigger "${STYLE_APPLY_SCHEDULE_NAME}" "${APPLY_SCHEDULE}" "${STYLE_APPLY_JOB}"
create_trigger "${STYLE_SWEEP_SCHEDULE_NAME}" "${SWEEP_SCHEDULE}" "${STYLE_SWEEP_JOB}"
gcloud scheduler jobs list --location="${REGION}" --format='table(name.basename(),schedule,timeZone,state)'

PLANS="${STYLE_REPORTS_BUCKET}/style-rescout/plans"
cat <<EOF

Style re-scout jobs created. Both triggers are PAUSED; nothing runs until you resume one.
None of the commands below were run. Each paid run needs the owner's approval.

# Upload an existing local report (e.g. the catalog report planned through the proxy):
gcloud storage cp data/reports/style-rescout/<report>.json ${PLANS}/<report>.json

# Or plan in Google Cloud (no proxy; free, no model call): a one-off execution with other args
gcloud run jobs execute ${STYLE_APPLY_JOB} --region=${REGION} --wait \\
  --args=-u,-m,${MODULE},--dry-run,--report,${PLANS}/catalog-{stamp}.json

# Approve a report: copy it to the job's fixed path and pin its SHA-256 (the dry run prints it;
# or: gcloud storage cat <uri> | sha256sum)
gcloud storage cp ${PLANS}/<report>.json ${STYLE_APPROVED_REPORT}
gcloud run jobs update ${STYLE_APPLY_JOB} --region=${REGION} \\
  --update-env-vars=STYLE_RESCOUT_EXPECT_REPORT_SHA256=<sha256>
# ...plus, for a report planned through the proxy, its "database" value (runbook):
#   --update-env-vars=STYLE_RESCOUT_ACCEPT_REPORT_DATABASE=<the report's database>

# Execute the apply job once by hand (the daily cap applies):
gcloud run jobs execute ${STYLE_APPLY_JOB} --region=${REGION}

# Turn on the daily batch (00:30 Pacific), and later the weekly sweep:
gcloud scheduler jobs resume ${STYLE_APPLY_SCHEDULE_NAME} --location=${REGION}
gcloud scheduler jobs resume ${STYLE_SWEEP_SCHEDULE_NAME} --location=${REGION}
EOF
