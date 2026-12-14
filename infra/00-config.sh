#!/usr/bin/env bash
# Shared configuration for all Lift 0 provisioning scripts. Source me: `source 00-config.sh`
set -euo pipefail

# These scripts are ONE-SHOT, not idempotent: re-running a partially-completed step
# fails on ALREADY_EXISTS by design (fail-loud beats silent-skip). To recover, delete
# the offending resource or skip past the completed commands.

export PROJECT_ID="${PROJECT_ID:-agentic-librarian-prod}"
export REGION="${REGION:-us-central1}"
export SQL_INSTANCE="librarian-sql"
export DB_NAME="agentic_librarian"
export DB_USER="librarian"
export SECRET_NAME="librarian-db-url"
export AR_REPO="librarian"
export BUCKET="gs://${PROJECT_ID}-backups"
export RUNTIME_SA_NAME="librarian-api-runtime"
export DEPLOYER_SA_NAME="github-deployer"
export RUNTIME_SA="${RUNTIME_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export DEPLOYER_SA="${DEPLOYER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export SERVICE="librarian-api"
export GITHUB_REPO="jaydee829/shelfwright"
export DUMP_FILE="agentic_librarian_FINAL_20260605_014912.sql.gz"

# --- Lift 2 Stage 4: async enrichment (Cloud Tasks) + deep-scout key secrets ---
export TASKS_QUEUE_NAME="librarian-enrich"
export TASKS_QUEUE_PATH="projects/${PROJECT_ID}/locations/${REGION}/queues/${TASKS_QUEUE_NAME}"
export ENRICH_INVOKER_SA_NAME="librarian-enrich-invoker"
export ENRICH_INVOKER_SA="${ENRICH_INVOKER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export SECRET_GOOGLE_SEARCH="librarian-google-search-key"
export SECRET_GOOGLE_BOOKS="librarian-google-books-key"
export SECRET_HARDCOVER="librarian-hardcover-key"
# GH #193 (ADR-089): Gemini needs its own key; GOOGLE_SEARCH_API_KEY keeps Custom Search only.
export SECRET_GEMINI="librarian-gemini-key"

# --- Style re-scout as Cloud Run jobs (GH #72, ADR-081; infra/11-style-rescout-jobs.sh) ---
# A bucket of its own: the backups bucket holds database dumps and stays out of the job's reach.
export STYLE_REPORTS_BUCKET="gs://${PROJECT_ID}-style-reports"
export STYLE_JOB_SA_NAME="style-rescout-job"
export STYLE_JOB_SA="${STYLE_JOB_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export STYLE_SCHEDULER_SA_NAME="style-rescout-scheduler"
export STYLE_SCHEDULER_SA="${STYLE_SCHEDULER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export STYLE_APPLY_JOB="style-rescout-apply"
export STYLE_SWEEP_JOB="style-thin-sweep"
export STYLE_APPLY_SCHEDULE_NAME="style-rescout-apply-daily"
export STYLE_SWEEP_SCHEDULE_NAME="style-thin-sweep-weekly"
# The fixed object the apply job reads; the owner copies an approved report here.
export STYLE_APPROVED_REPORT="${STYLE_REPORTS_BUCKET}/style-rescout/approved/catalog.json"

# --- Style vocabulary: the discriminator and the weekly digest (GH #72, ADR-085; infra/12) ---
export SECRET_SMTP_PASSWORD="librarian-smtp-password"
export STYLE_VOCAB_JOB_SA_NAME="style-vocab-job"
export STYLE_VOCAB_JOB_SA="${STYLE_VOCAB_JOB_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export STYLE_DIGEST_JOB_SA_NAME="style-digest-job"
export STYLE_DIGEST_JOB_SA="${STYLE_DIGEST_JOB_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export STYLE_VOCAB_SCHEDULER_SA_NAME="style-vocab-scheduler"
export STYLE_VOCAB_SCHEDULER_SA="${STYLE_VOCAB_SCHEDULER_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
export STYLE_DISCRIMINATOR_JOB="style-vocab-discriminator"
export STYLE_DIGEST_JOB="style-vocab-digest"
export STYLE_DISCRIMINATOR_SCHEDULE_NAME="style-vocab-discriminator-daily"
export STYLE_DIGEST_SCHEDULE_NAME="style-vocab-digest-weekly"

# --- Tropes: the trope discriminator and its weekly digest (GH #204, ADR-088; infra/13) ---
# The jobs run as infra/12's service accounts, which hold exactly the grants they need.
export TROPE_DISCRIMINATOR_JOB="trope-vocab-discriminator"
export TROPE_DIGEST_JOB="trope-vocab-digest"
export TROPE_DISCRIMINATOR_SCHEDULE_NAME="trope-vocab-discriminator-daily"
export TROPE_DIGEST_SCHEDULE_NAME="trope-vocab-digest-weekly"

# Re-assert the target project in every script — prevents a fresh shell from silently
# operating on whatever project the global gcloud config last pointed at.
# (config set does not validate existence, so this is safe before 01 creates it.)
# INFRA_OFFLINE=1 skips it for print/dry-run modes that must not touch gcloud state
# (10-monitoring.sh --dry-run / --render-only); such callers pass --project themselves.
if [ "${INFRA_OFFLINE:-}" != "1" ]; then
  gcloud config set project "${PROJECT_ID}" --quiet
fi
