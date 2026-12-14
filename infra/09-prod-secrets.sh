#!/usr/bin/env bash
# Lift 2 Stage 4: create the deep-scout key secrets from the operator's environment
# (never hardcoded), add the first version, and grant the runtime SA read access.
# Export the source vars before running, e.g.:
#   export GOOGLE_BOOKS_API_KEY=... HARDCOVER_API_KEY=... GEMINI_API_KEY=...
# GEMINI_API_KEY (GH #193, ADR-089) is a Gemini-only key. The Custom Search key this script
# used to create is gone with Custom Search (ADR-090).
# One-shot (fails loud on ALREADY_EXISTS). On a project that already has some of these
# secrets, run create_secret's three commands by hand for the missing ones only.
set -euo pipefail
source "$(dirname "$0")/00-config.sh"

: "${GOOGLE_BOOKS_API_KEY:?export GOOGLE_BOOKS_API_KEY before running}"
: "${HARDCOVER_API_KEY:?export HARDCOVER_API_KEY before running}"
: "${GEMINI_API_KEY:?export GEMINI_API_KEY before running}"

create_secret () {
  local name="$1" value="$2"
  gcloud secrets create "${name}" --replication-policy="automatic"
  printf '%s' "${value}" | gcloud secrets versions add "${name}" --data-file=-
  gcloud secrets add-iam-policy-binding "${name}" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="roles/secretmanager.secretAccessor"
}

create_secret "${SECRET_GOOGLE_BOOKS}"  "${GOOGLE_BOOKS_API_KEY}"
create_secret "${SECRET_HARDCOVER}"     "${HARDCOVER_API_KEY}"
create_secret "${SECRET_GEMINI}"        "${GEMINI_API_KEY}"

echo "Prod key secrets created and granted to ${RUNTIME_SA}."
