#!/usr/bin/env bash
# GH #114: Cloud Monitoring for the prod service - one email notification channel, an HTTPS
# uptime check on https://shelfwright.app/health, the log-based metrics in
# infra/monitoring/log-metrics/*.yaml (GH #193) and the alert policies in
# infra/monitoring/policies/*.json (ADR-067; runbook docs/runbooks/monitoring-alerts.md,
# which also cites the Google doc each metric type and flag was taken from).
#
# IDEMPOTENT (like 08, unlike the Lift 0 one-shots): every resource is looked up first and
# then created or updated in place, so re-running after editing a policy file converges
# prod to the repo instead of duplicating. Lookup keys:
#   - channel:     type=email + labels.email_address == $ALERT_EMAIL
#   - uptime:      displayName == $UPTIME_DISPLAY_NAME
#   - log metric:  name == the file's basename (names are unique per project)
#   - policy:      userLabels.policy_key == the file's basename (also set inside the file)
#
# Usage:
#   ALERT_EMAIL=you@example.com infra/10-monitoring.sh --dry-run   # read-only: plan + rendered policies
#   ALERT_EMAIL=you@example.com infra/10-monitoring.sh             # apply
#   infra/10-monitoring.sh --render-only                           # offline: no gcloud at all
# ALERT_EMAIL is prompted for when unset on a terminal. It is never written to the repo
# (the repo is public); it lives only in the notification channel.
set -euo pipefail
# Without this, `set -e` is switched off inside $(...) and a failed lookup would be ignored.
shopt -s inherit_errexit

usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

MODE="apply"
for arg in "$@"; do
  case "${arg}" in
    --dry-run) MODE="dry-run" ;;
    --render-only) MODE="render" ;;
    -h | --help) usage; exit 0 ;;
    *) echo "unknown argument: ${arg} (try --help)" >&2; exit 2 ;;
  esac
done

HERE="$(cd "$(dirname "$0")" && pwd)"
# Only a real apply may touch the operator's gcloud config; the other modes pass --project
# explicitly (every call below does) so they change nothing, locally or in GCP.
if [ "${MODE}" != "apply" ]; then export INFRA_OFFLINE=1; fi
# shellcheck source-path=SCRIPTDIR source=00-config.sh
source "${HERE}/00-config.sh"

POLICY_DIR="${HERE}/monitoring/policies"
METRIC_DIR="${HERE}/monitoring/log-metrics"
UPTIME_DISPLAY_NAME="shelfwright-health"
UPTIME_HOST="${UPTIME_HOST:-shelfwright.app}"
UPTIME_PATH="/health"
CHANNEL_DISPLAY_NAME="Shelfwright ops email"
MANAGED_BY="infra-10-monitoring"

# Uptime check sizing (flags: gcloud monitoring uptime create reference). The observed cold
# start is ~17 s, so the 30 s timeout lets a scale-from-zero probe pass; a 5-minute period
# from the default (all six) regions is 6 x 12 x 730 = ~52,560 executions/month against the
# 1,000,000 free. The alert needs 2+ regions failing for 10 minutes, so no single slow
# probe can page.
UPTIME_PERIOD_MIN="5"
UPTIME_TIMEOUT_SEC="30"

# Run a mutating command, or print it when not applying.
run() {
  if [ "${MODE}" = "apply" ]; then
    "$@"
  else
    printf 'WOULD RUN:'
    printf ' %q' "$@"
    printf '\n'
  fi
}

# Replace the ${NAME} tokens a policy template may contain. Values are resource names /
# ids (no '|' or '&'), so plain sed substitution is safe.
render() {
  local src="$1" dst="$2"
  sed \
    -e "s|\${NOTIFICATION_CHANNEL}|${NOTIFICATION_CHANNEL}|g" \
    -e "s|\${UPTIME_CHECK_ID}|${UPTIME_CHECK_ID}|g" \
    -e "s|\${SERVICE}|${SERVICE}|g" \
    "${src}" >"${dst}"
  # shellcheck disable=SC2016  # a literal ${ is exactly what is being searched for
  if grep -q '\${' "${dst}"; then
    echo "unrendered placeholder left in ${dst}:" >&2
    # shellcheck disable=SC2016
    grep -n '\${' "${dst}" >&2
    return 1
  fi
}

shopt -s nullglob
POLICY_FILES=("${POLICY_DIR}"/*.json)
METRIC_FILES=("${METRIC_DIR}"/*.yaml)
shopt -u nullglob
if [ "${#POLICY_FILES[@]}" -eq 0 ]; then
  echo "no policy files in ${POLICY_DIR}" >&2
  exit 1
fi

if [ "${MODE}" = "render" ]; then
  # Offline: show exactly what would be sent, with the two ids only GCP can supply left as
  # readable stand-ins. Log metrics carry no placeholders and are sent as they are.
  for f in "${METRIC_FILES[@]}"; do
    echo "### log metric $(basename "${f}" .yaml)"
    cat "${f}"
  done
  NOTIFICATION_CHANNEL="projects/${PROJECT_ID}/notificationChannels/CHANNEL_ID"
  UPTIME_CHECK_ID="UPTIME_CHECK_ID"
  TMP_DIR="$(mktemp -d)"
  trap 'rm -rf "${TMP_DIR}"' EXIT
  for f in "${POLICY_FILES[@]}"; do
    key="$(basename "${f}" .json)"
    render "${f}" "${TMP_DIR}/${key}.json"
    echo "### ${key}"
    cat "${TMP_DIR}/${key}.json"
  done
  exit 0
fi

if [ -z "${ALERT_EMAIL:-}" ] && [ -t 0 ]; then
  read -rp 'Email address that should receive alerts: ' ALERT_EMAIL
fi
: "${ALERT_EMAIL:?set ALERT_EMAIL (the address alerts are sent to; it is not stored in the repo)}"
case "${ALERT_EMAIL}" in
  *[[:space:],]* | *@*@* | @* | *@) echo "ALERT_EMAIL does not look like one email address" >&2; exit 2 ;;
  *@*.*) ;;
  *) echo "ALERT_EMAIL does not look like one email address" >&2; exit 2 ;;
esac

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

# 0) Monitoring API (normally on already; enabling is idempotent).
run gcloud services enable monitoring.googleapis.com --project="${PROJECT_ID}"

# Plan the policies BEFORE creating anything: which file updates which existing policy.
# Two policies with one key means an earlier run or a console copy left a duplicate; guessing
# which to update is not safe, so stop while nothing has been changed yet.
EXISTING_POLICIES="$(gcloud monitoring policies list --project="${PROJECT_ID}" \
  --format='value(name,userLabels.policy_key)')"
declare -A POLICY_TARGET=()
for f in "${POLICY_FILES[@]}"; do
  key="$(basename "${f}" .json)"
  matches="$(awk -F'\t' -v key="${key}" '$2 == key { print $1 }' <<<"${EXISTING_POLICIES}")"
  count="$(grep -c . <<<"${matches}" || true)"
  if [ "${count}" -gt 1 ]; then
    echo "refusing: ${count} existing policies carry policy_key=${key}; delete the extras first:" >&2
    echo "${matches}" >&2
    exit 1
  fi
  POLICY_TARGET["${key}"]="${matches}"
done

# Log metrics are planned the same way, from one list call: a failed `describe` cannot tell
# "not found" from "could not ask", and reading it as "not found" would try to create.
EXISTING_METRICS="$(gcloud logging metrics list --project="${PROJECT_ID}" --format='value(name)')"

# 1) Notification channel. `channels` has only a beta reference page today, hence `beta`.
# A failing `gcloud ... list` (expired login, API disabled) must abort the script: reading
# "could not list" as "nothing exists" would create duplicates. Hence `|| return 1` here and
# inherit_errexit above.
find_channel() {
  local rows
  rows="$(gcloud beta monitoring channels list --project="${PROJECT_ID}" \
    --format='value(name,type,labels.email_address)')" || return 1
  awk -F'\t' -v email="${ALERT_EMAIL}" '$2 == "email" && $3 == email { print $1 }' <<<"${rows}" | head -n 1
}
NOTIFICATION_CHANNEL="$(find_channel)"
if [ -n "${NOTIFICATION_CHANNEL}" ]; then
  echo "notification channel exists: ${NOTIFICATION_CHANNEL}"
else
  run gcloud beta monitoring channels create --project="${PROJECT_ID}" \
    --display-name="${CHANNEL_DISPLAY_NAME}" \
    --description="Shelfwright prod alerts (infra/10-monitoring.sh)" \
    --type=email \
    --channel-labels="email_address=${ALERT_EMAIL}" \
    --user-labels="managed_by=${MANAGED_BY}"
  if [ "${MODE}" = "apply" ]; then
    NOTIFICATION_CHANNEL="$(find_channel)"
    : "${NOTIFICATION_CHANNEL:?channel was created but cannot be found by its email label}"
  else
    NOTIFICATION_CHANNEL="projects/${PROJECT_ID}/notificationChannels/CREATED_ON_APPLY"
  fi
fi

# 2) Uptime check. `update` has no --protocol/--resource-* flags, so host and protocol are
#    fixed at creation: to move the check to another host, delete it and re-run.
find_uptime() {
  local rows
  rows="$(gcloud monitoring uptime list-configs --project="${PROJECT_ID}" \
    --format='value(name,displayName)')" || return 1
  awk -F'\t' -v name="${UPTIME_DISPLAY_NAME}" '$2 == name { print $1 }' <<<"${rows}" | head -n 1
}
UPTIME_NAME="$(find_uptime)"
if [ -n "${UPTIME_NAME}" ]; then
  echo "uptime check exists: ${UPTIME_NAME}"
  run gcloud monitoring uptime update "${UPTIME_NAME##*/}" --project="${PROJECT_ID}" \
    --path="${UPTIME_PATH}" \
    --period="${UPTIME_PERIOD_MIN}" \
    --timeout="${UPTIME_TIMEOUT_SEC}" \
    --validate-ssl=true
else
  run gcloud monitoring uptime create "${UPTIME_DISPLAY_NAME}" --project="${PROJECT_ID}" \
    --resource-type=uptime-url \
    --resource-labels="host=${UPTIME_HOST},project_id=${PROJECT_ID}" \
    --protocol=https \
    --port=443 \
    --path="${UPTIME_PATH}" \
    --request-method=get \
    --status-classes=2xx \
    --period="${UPTIME_PERIOD_MIN}" \
    --timeout="${UPTIME_TIMEOUT_SEC}" \
    --validate-ssl=true \
    --user-labels="managed_by=${MANAGED_BY}"
  if [ "${MODE}" = "apply" ]; then
    UPTIME_NAME="$(find_uptime)"
    : "${UPTIME_NAME:?uptime check was created but cannot be found by its display name}"
  else
    UPTIME_NAME="projects/${PROJECT_ID}/uptimeCheckConfigs/CREATED_ON_APPLY"
  fi
fi
# The metric label check_id is the last segment of the check's resource name.
UPTIME_CHECK_ID="${UPTIME_NAME##*/}"

# 3) Log-based metrics, before the policies: a PromQL condition is rejected at create time
#    when the metric it names does not exist yet. `update --config-from-file` changes only the
#    top-level fields the file sets, and every file sets all of them.
metrics_created=0
metrics_updated=0
for f in "${METRIC_FILES[@]}"; do
  metric="$(basename "${f}" .yaml)"
  if [ "${MODE}" != "apply" ]; then
    echo "### log metric ${metric}"
    cat "${f}"
  fi
  if grep -qxF "${metric}" <<<"${EXISTING_METRICS}"; then
    run gcloud logging metrics update "${metric}" --project="${PROJECT_ID}" --config-from-file="${f}"
    metrics_updated=$((metrics_updated + 1))
  else
    run gcloud logging metrics create "${metric}" --project="${PROJECT_ID}" --config-from-file="${f}"
    metrics_created=$((metrics_created + 1))
  fi
done

# 4) Alert policies: create, or replace in place (`update --policy-from-file` without
#    --fields replaces the whole policy, so the file stays the single source of truth).
created=0
updated=0
for f in "${POLICY_FILES[@]}"; do
  key="$(basename "${f}" .json)"
  rendered="${TMP_DIR}/${key}.json"
  render "${f}" "${rendered}"
  if [ "${MODE}" != "apply" ]; then
    echo "### ${key} (rendered)"
    cat "${rendered}"
  fi
  if [ -n "${POLICY_TARGET[${key}]:-}" ]; then
    run gcloud monitoring policies update "${POLICY_TARGET[${key}]}" --project="${PROJECT_ID}" \
      --policy-from-file="${rendered}"
    updated=$((updated + 1))
  else
    run gcloud monitoring policies create --project="${PROJECT_ID}" --policy-from-file="${rendered}"
    created=$((created + 1))
  fi
done

if [ "${MODE}" = "apply" ]; then
  echo "Monitoring applied: ${created} policies created, ${updated} updated;" \
    "${metrics_created} log metrics created, ${metrics_updated} updated."
  echo "  channel: ${NOTIFICATION_CHANNEL}"
  echo "  uptime:  ${UPTIME_NAME}"
  echo "Next: docs/runbooks/monitoring-alerts.md section 3 (verify, then send yourself a test alert)."
else
  echo "DRY RUN: nothing was changed. Would create ${created} and update ${updated} policies;" \
    "create ${metrics_created} and update ${metrics_updated} log metrics."
fi
